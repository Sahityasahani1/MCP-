#!/usr/bin/env python3
"""Online backup and restore tooling for the AMRA Docker stack.

Backs up the SQLite session database from the running backend container using
SQLite's online backup API (WAL-safe), plus processed_data/ and data/raw/, into
a timestamped zip archive with a manifest and integrity verification.

Usage:
  python scripts/amra_backup.py backup [--keep 7] [--skip-data]
  python scripts/amra_backup.py list
  python scripts/amra_backup.py verify backups/amra_backup_YYYYMMDD_HHMMSS.zip
  python scripts/amra_backup.py restore backups/amra_backup_YYYYMMDD_HHMMSS.zip --yes

The archive intentionally excludes .env.production and other secret files;
store those separately in a secrets manager or encrypted vault.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKUP_PREFIX = "amra_backup_"
DB_ARCHIVE_NAME = "amra_users.db"
MANIFEST_NAME = "manifest.json"
DB_TABLES = ("users", "sessions", "messages", "dataset_artifacts", "pipeline_jobs")
DATA_PREFIXES = ("processed_data/", "data/raw/")


class BackupError(RuntimeError):
    """Raised for actionable backup/restore failures."""


@dataclass
class ComposeContext:
    root: Path
    compose: List[str]
    env_file: Optional[Path]
    skip_data: bool = False


def _run(
    cmd: Sequence[str],
    *,
    cwd: Optional[Path] = None,
    capture: bool = False,
    check: bool = True,
) -> subprocess.CompletedProcess:
    try:
        res = subprocess.run(
            list(cmd),
            cwd=str(cwd) if cwd else None,
            capture_output=capture,
            text=True,
        )
    except FileNotFoundError as exc:
        raise BackupError(f"Executable not found: {cmd[0]}") from exc
    if check and res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip() if capture else ""
        raise BackupError(f"Command failed ({res.returncode}): {' '.join(cmd)}\n{detail}".strip())
    return res


def resolve_compose(
    project_root: Path,
    env_file: Optional[str] = None,
    compose_files: Optional[Sequence[str]] = None,
) -> Tuple[List[str], Optional[Path]]:
    root = project_root.resolve()
    env_path: Optional[Path] = None
    if env_file:
        candidate = Path(env_file)
        env_path = candidate if candidate.is_absolute() else root / candidate
        if not env_path.exists():
            raise BackupError(f"Environment file not found: {env_path}")
    elif (root / ".env.production").exists():
        env_path = root / ".env.production"
    elif (root / ".env").exists():
        env_path = root / ".env"

    files: List[Path] = []
    if compose_files:
        for raw in compose_files:
            candidate = Path(raw)
            path = candidate if candidate.is_absolute() else root / candidate
            if not path.exists():
                raise BackupError(f"Compose file not found: {path}")
            files.append(path)
    else:
        files.append(root / "docker-compose.yml")
        if env_path and env_path.name == ".env.production" and (root / "docker-compose.prod.yml").exists():
            files.append(root / "docker-compose.prod.yml")

    cmd = ["docker", "compose"]
    if env_path:
        cmd += ["--env-file", str(env_path)]
    for path in files:
        cmd += ["-f", str(path)]
    return cmd, env_path


def _inspect_sqlite(db_path: Path) -> Dict[str, int]:
    """Runs integrity_check and table counts; raises BackupError if invalid."""
    if not db_path.exists():
        raise BackupError(f"SQLite database not found: {db_path}")
    conn = sqlite3.connect(str(db_path))
    try:
        try:
            checks = [row[0] for row in conn.execute("PRAGMA integrity_check").fetchall()]
            if checks != ["ok"]:
                raise BackupError(f"SQLite integrity_check failed for {db_path}: {checks[:5]}")
            tables = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            missing = [t for t in DB_TABLES if t not in tables]
            if missing:
                raise BackupError(f"SQLite database is missing expected tables: {missing}")
            return {t: int(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]) for t in DB_TABLES}
        except sqlite3.DatabaseError as exc:
            raise BackupError(f"SQLite integrity_check failed for {db_path}: {exc}") from exc
    finally:
        conn.close()


def _backend_container(ctx: ComposeContext, *, include_stopped: bool = False) -> str:
    flag = "-aq" if include_stopped else "-q"
    res = _run(ctx.compose + ["ps", flag, "backend"], cwd=ctx.root, capture=True, check=False)
    ids = [line.strip() for line in (res.stdout or "").splitlines() if line.strip()]
    if not ids:
        state = "created" if include_stopped else "running"
        raise BackupError(
            f"backend container is not {state}. Start the stack first, e.g. "
            "docker compose --env-file .env.production -f docker-compose.yml "
            "-f docker-compose.prod.yml up -d"
        )
    return ids[0]


def _inspect_container(cid: str, template: str) -> str:
    res = _run(["docker", "inspect", "--format", template, cid], capture=True)
    return (res.stdout or "").strip()


def _session_volume_and_image(cid: str) -> Tuple[str, str]:
    mounts = _inspect_container(
        cid,
        "{{range .Mounts}}{{.Type}}|{{.Destination}}|{{.Name}}|{{.Source}}{{println}}{{end}}",
    )
    volume = None
    for line in mounts.splitlines():
        parts = line.split("|", 3)
        if len(parts) < 3:
            continue
        mtype, dest, name = parts[0], parts[1], parts[2]
        if dest == "/app/data/sessions" and mtype == "volume" and name:
            volume = name
            break
    if not volume:
        raise BackupError("Could not resolve named Docker volume mounted at /app/data/sessions.")
    image = _inspect_container(cid, "{{.Config.Image}}")
    if not image:
        raise BackupError("Could not resolve backend container image.")
    return volume, image


def _online_db_backup(container_id: str, dest_db: Path) -> None:
    tmp_remote = "/tmp/amra_users_backup.db"
    code = (
        "import os, sqlite3\n"
        "src = '/app/data/sessions/amra_users.db'\n"
        f"dst = {tmp_remote!r}\n"
        "for suffix in ('', '-wal', '-shm'):\n"
        "    p = dst + suffix\n"
        "    if os.path.exists(p):\n"
        "        os.remove(p)\n"
        "src_conn = sqlite3.connect(src, timeout=30)\n"
        "dst_conn = sqlite3.connect(dst)\n"
        "try:\n"
        "    src_conn.backup(dst_conn)\n"
        "    dst_conn.commit()\n"
        "    result = dst_conn.execute('PRAGMA integrity_check').fetchone()[0]\n"
        "finally:\n"
        "    dst_conn.close()\n"
        "    src_conn.close()\n"
        "print(result)\n"
        "raise SystemExit(0 if result == 'ok' else 1)\n"
    )
    try:
        res = _run(
            ["docker", "exec", container_id, "python", "-c", code],
            capture=True,
        )
        if (res.stdout or "").strip().splitlines()[-1:] != ["ok"]:
            raise BackupError(f"Unexpected online backup result: {res.stdout!r}")
        _run(["docker", "cp", f"{container_id}:{tmp_remote}", str(dest_db)], capture=True)
    finally:
        _run(["docker", "exec", container_id, "rm", "-f", tmp_remote], capture=True, check=False)


def _safe_zip_members(zf: zipfile.ZipFile, base: Path) -> List[zipfile.ZipInfo]:
    members: List[zipfile.ZipInfo] = []
    base_resolved = base.resolve()
    for info in zf.infolist():
        if info.is_dir():
            continue
        target = (base / info.filename).resolve()
        if target != base_resolved and base_resolved not in target.parents:
            raise BackupError(f"Unsafe archive member path: {info.filename}")
        members.append(info)
    return members


def verify_archive(archive_path: Path) -> Dict[str, Any]:
    """Validates archive structure and embedded SQLite database integrity."""
    archive_path = Path(archive_path)
    if not archive_path.exists():
        raise BackupError(f"Backup archive not found: {archive_path}")
    if not zipfile.is_zipfile(archive_path):
        raise BackupError(f"Not a valid zip archive: {archive_path}")
    with zipfile.ZipFile(archive_path) as zf:
        names = set(zf.namelist())
        if DB_ARCHIVE_NAME not in names:
            raise BackupError(f"Archive is missing {DB_ARCHIVE_NAME}")
        manifest: Dict[str, Any] = {}
        if MANIFEST_NAME in names:
            try:
                manifest = json.loads(zf.read(MANIFEST_NAME).decode("utf-8"))
            except Exception as exc:
                raise BackupError(f"Invalid manifest.json in archive: {exc}") from exc
        with tempfile.TemporaryDirectory(prefix="amra_verify_") as td:
            db_path = Path(td) / DB_ARCHIVE_NAME
            with zf.open(DB_ARCHIVE_NAME) as src, open(db_path, "wb") as dst:
                shutil.copyfileobj(src, dst)
            counts = _inspect_sqlite(db_path)
    return {
        "archive": str(archive_path),
        "size_bytes": archive_path.stat().st_size,
        "db_counts": counts,
        "manifest": manifest,
    }


def _prune_backups(backup_dir: Path, keep: int) -> List[Path]:
    if keep <= 0:
        return []
    archives = sorted(backup_dir.glob(f"{BACKUP_PREFIX}*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
    removed: List[Path] = []
    for old in archives[keep:]:
        old.unlink(missing_ok=True)
        removed.append(old)
    return removed


def create_backup(ctx: ComposeContext, backup_dir: Path, keep: int = 7) -> Path:
    backup_dir = backup_dir.resolve()
    backup_dir.mkdir(parents=True, exist_ok=True)
    cid = _backend_container(ctx)
    timestamp = datetime.now(timezone.utc)
    archive_name = f"{BACKUP_PREFIX}{timestamp.strftime('%Y%m%d_%H%M%S')}.zip"
    archive_path = backup_dir / archive_name
    tmp_archive = backup_dir / f".{archive_name}.tmp"

    with tempfile.TemporaryDirectory(prefix="amra_backup_") as td:
        tmp_dir = Path(td)
        db_path = tmp_dir / DB_ARCHIVE_NAME
        _online_db_backup(cid, db_path)
        counts = _inspect_sqlite(db_path)
        manifest: Dict[str, Any] = {
            "format_version": 1,
            "created_at": timestamp.isoformat(),
            "db_archive": DB_ARCHIVE_NAME,
            "db_counts": counts,
            "includes": [],
        }
        try:
            with zipfile.ZipFile(tmp_archive, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.write(db_path, DB_ARCHIVE_NAME)
                if not ctx.skip_data:
                    for root in (ctx.root / "processed_data", ctx.root / "data" / "raw"):
                        if not root.exists():
                            continue
                        manifest["includes"].append(root.relative_to(ctx.root).as_posix())
                        for file_path in sorted(root.rglob("*")):
                            if file_path.is_file():
                                zf.write(file_path, file_path.relative_to(ctx.root).as_posix())
                zf.writestr(MANIFEST_NAME, json.dumps(manifest, indent=2, sort_keys=True))
            tmp_archive.replace(archive_path)
        finally:
            tmp_archive.unlink(missing_ok=True)

    _prune_backups(backup_dir, keep)
    verify_archive(archive_path)
    return archive_path


def _copy_tree_from_extracted(src_root: Path, dest_root: Path) -> None:
    if not src_root.exists():
        return
    for src in sorted(src_root.rglob("*")):
        if not src.is_file():
            continue
        rel = src.relative_to(src_root)
        dst = dest_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def restore_backup(ctx: ComposeContext, archive_path: Path, assume_yes: bool = False) -> Dict[str, Any]:
    info = verify_archive(archive_path)
    if not assume_yes:
        answer = input(
            f"Restore {archive_path.name} over the running production stack? "
            "backend and pipeline-worker will be stopped. [y/N]: "
        ).strip().lower()
        if answer not in ("y", "yes"):
            raise BackupError("Restore aborted by user.")

    cid = _backend_container(ctx, include_stopped=True)
    volume, image = _session_volume_and_image(cid)

    _run(ctx.compose + ["stop", "backend", "pipeline-worker"], cwd=ctx.root)

    with tempfile.TemporaryDirectory(prefix="amra_restore_") as td:
        tmp_dir = Path(td)
        with zipfile.ZipFile(archive_path) as zf:
            for member in _safe_zip_members(zf, tmp_dir):
                if member.filename == MANIFEST_NAME:
                    continue
                zf.extract(member, tmp_dir)
        db_path = tmp_dir / DB_ARCHIVE_NAME
        _inspect_sqlite(db_path)

        container_name = f"amra_restore_{uuid.uuid4().hex[:8]}"
        _run(
            [
                "docker",
                "run",
                "--rm",
                "--name",
                container_name,
                "--entrypoint",
                "sh",
                "-v",
                f"{volume}:/dest",
                "-v",
                f"{tmp_dir}:/src:ro",
                image,
                "-c",
                "rm -f /dest/amra_users.db /dest/amra_users.db-wal /dest/amra_users.db-shm "
                "&& cp /src/amra_users.db /dest/amra_users.db && chmod 644 /dest/amra_users.db",
            ],
            capture=True,
        )

        if not ctx.skip_data:
            for rel in ("processed_data", "data/raw"):
                _copy_tree_from_extracted(tmp_dir / rel, ctx.root / rel)

    _run(ctx.compose + ["up", "-d"], cwd=ctx.root)
    return info


def list_backups(backup_dir: Path) -> List[Dict[str, Any]]:
    backup_dir = backup_dir.resolve()
    if not backup_dir.exists():
        return []
    rows: List[Dict[str, Any]] = []
    for archive in sorted(backup_dir.glob(f"{BACKUP_PREFIX}*.zip"), reverse=True):
        stat = archive.stat()
        rows.append(
            {
                "archive": archive.name,
                "size_bytes": stat.st_size,
                "modified": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
            }
        )
    return rows


def _add_common(parser: argparse.ArgumentParser, *, needs_compose: bool = True) -> None:
    parser.add_argument("--project-root", default=str(REPO_ROOT), help="AMRA repository root")
    parser.add_argument("--backup-dir", default=None, help="Backup directory (default: <repo>/backups)")
    if needs_compose:
        parser.add_argument("--env-file", default=None, help="Compose env file (default: .env.production if present)")
        parser.add_argument(
            "--compose-file",
            action="append",
            default=None,
            help="Compose file override (repeatable; default: docker-compose.yml [+ prod overlay])",
        )


def _ctx_from_args(args: argparse.Namespace, *, skip_data: bool = False) -> ComposeContext:
    root = Path(args.project_root).resolve()
    compose_cmd, env_file = resolve_compose(root, getattr(args, "env_file", None), getattr(args, "compose_file", None))
    return ComposeContext(root=root, compose=compose_cmd, env_file=env_file, skip_data=skip_data)


def _backup_dir_from_args(args: argparse.Namespace) -> Path:
    if args.backup_dir:
        p = Path(args.backup_dir)
        return p if p.is_absolute() else Path(args.project_root).resolve() / p
    return Path(args.project_root).resolve() / "backups"


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="AMRA production backup/restore tool")
    sub = parser.add_subparsers(dest="command", required=True)

    p_backup = sub.add_parser("backup", help="Create an online backup archive")
    _add_common(p_backup)
    p_backup.add_argument("--keep", type=int, default=7, help="Number of archives to retain (default: 7)")
    p_backup.add_argument("--skip-data", action="store_true", help="Back up only the SQLite database")

    p_list = sub.add_parser("list", help="List available backup archives")
    _add_common(p_list, needs_compose=False)

    p_verify = sub.add_parser("verify", help="Verify archive structure and SQLite integrity")
    _add_common(p_verify, needs_compose=False)
    p_verify.add_argument("archive", help="Backup .zip archive path")

    p_restore = sub.add_parser("restore", help="Restore a backup into the Docker stack")
    _add_common(p_restore)
    p_restore.add_argument("archive", help="Backup .zip archive path")
    p_restore.add_argument("--yes", action="store_true", help="Skip interactive confirmation")
    p_restore.add_argument("--skip-data", action="store_true", help="Restore only the SQLite database")

    args = parser.parse_args(argv)
    try:
        if args.command == "backup":
            ctx = _ctx_from_args(args)
            archive = create_backup(ctx, _backup_dir_from_args(args), keep=args.keep)
            info = verify_archive(archive)
            print(f"Backup created: {archive}")
            print(f"  size_bytes: {info['size_bytes']}")
            print(f"  db_counts: {info['db_counts']}")
            return 0
        if args.command == "list":
            backup_dir = _backup_dir_from_args(args)
            rows = list_backups(backup_dir)
            if not rows:
                print(f"No backups in {backup_dir}")
            for row in rows:
                print(f"{row['archive']}  {row['size_bytes']} bytes  {row['modified']}")
            return 0
        if args.command == "verify":
            info = verify_archive(Path(args.archive))
            print(f"Backup verified: {info['archive']}")
            print(f"  db_counts: {info['db_counts']}")
            print(f"  manifest: {info['manifest']}")
            return 0
        if args.command == "restore":
            archive = Path(args.archive)
            if not archive.exists():
                candidate = Path(args.project_root).resolve() / archive
                if candidate.exists():
                    archive = candidate
            ctx = _ctx_from_args(args, skip_data=args.skip_data)
            info = restore_backup(ctx, archive, assume_yes=args.yes)
            print(f"Restore complete from {archive}")
            print(f"  db_counts: {info['db_counts']}")
            return 0
    except BackupError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

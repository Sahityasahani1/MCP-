"""Offline unit tests for the AMRA production backup/restore helper."""

import importlib.util
import json
import sqlite3
import sys
import zipfile
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = PROJECT_ROOT / "scripts" / "amra_backup.py"

spec = importlib.util.spec_from_file_location("amra_backup", SCRIPT_PATH)
assert spec and spec.loader
amra_backup = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = amra_backup
spec.loader.exec_module(amra_backup)


def _make_sqlite(path: Path, *, valid: bool = True) -> None:
    conn = sqlite3.connect(str(path))
    try:
        if valid:
            conn.execute("CREATE TABLE users (id TEXT PRIMARY KEY)")
            conn.execute("CREATE TABLE sessions (session_id TEXT PRIMARY KEY)")
            conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY)")
            conn.execute("CREATE TABLE dataset_artifacts (artifact_id TEXT PRIMARY KEY)")
            conn.execute("CREATE TABLE pipeline_jobs (job_id TEXT PRIMARY KEY)")
            conn.execute("INSERT INTO users (id) VALUES ('usr_1')")
            conn.commit()
    finally:
        conn.close()
    if not valid:
        path.write_bytes(b"not a sqlite database" * 20)


def _make_archive(tmp_path: Path, *, valid_db: bool = True, with_manifest: bool = True) -> Path:
    db_path = tmp_path / "src_users.db"
    _make_sqlite(db_path, valid=valid_db)
    archive = tmp_path / "amra_backup_test.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(db_path, "amra_users.db")
        if with_manifest:
            zf.writestr(
                "manifest.json",
                json.dumps({"format_version": 1, "created_at": "2026-12-30T00:00:00+00:00", "db_counts": {"users": 1}}),
            )
    return archive


def test_verify_valid_archive(tmp_path):
    archive = _make_archive(tmp_path)
    info = amra_backup.verify_archive(archive)
    assert info["db_counts"]["users"] == 1
    assert info["db_counts"]["sessions"] == 0
    assert info["manifest"]["format_version"] == 1


def test_verify_archive_without_manifest_still_checks_db(tmp_path):
    archive = _make_archive(tmp_path, with_manifest=False)
    info = amra_backup.verify_archive(archive)
    assert info["db_counts"]["users"] == 1
    assert info["manifest"] == {}


def test_verify_rejects_corrupt_sqlite(tmp_path):
    archive = _make_archive(tmp_path, valid_db=False)
    with pytest.raises(amra_backup.BackupError, match="integrity_check|not a database|malformed"):
        amra_backup.verify_archive(archive)


def test_verify_rejects_missing_db_or_invalid_zip(tmp_path):
    bad_zip = tmp_path / "empty.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("README.txt", "no db here")
    with pytest.raises(amra_backup.BackupError, match="missing amra_users.db"):
        amra_backup.verify_archive(bad_zip)

    not_zip = tmp_path / "not.zip"
    not_zip.write_text("plain text", encoding="utf-8")
    with pytest.raises(amra_backup.BackupError, match="Not a valid zip archive"):
        amra_backup.verify_archive(not_zip)


def test_safe_zip_members_blocks_path_traversal(tmp_path):
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as zf:
        zf.writestr("../escape.txt", "bad")
    with zipfile.ZipFile(evil) as zf:
        with pytest.raises(amra_backup.BackupError, match="Unsafe archive member"):
            amra_backup._safe_zip_members(zf, tmp_path / "extract")


def test_resolve_compose_prefers_prod_overlay(tmp_path):
    (tmp_path / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    (tmp_path / "docker-compose.prod.yml").write_text("services: {}\n", encoding="utf-8")
    (tmp_path / ".env.production").write_text("ENVIRONMENT=production\n", encoding="utf-8")
    cmd, env_file = amra_backup.resolve_compose(tmp_path)
    assert env_file and env_file.name == ".env.production"
    assert str(tmp_path / "docker-compose.prod.yml") in cmd
    assert str(tmp_path / "docker-compose.yml") in cmd


def test_backup_schedule_artifacts_and_ci_coverage():
    ps1 = (PROJECT_ROOT / "scripts" / "amra_backup_schedule.ps1").read_text(encoding="utf-8")
    for action in ("install", "uninstall", "status", "run"):
        assert action in ps1
    assert "Register-ScheduledTask" in ps1
    assert "scripts\\amra_backup.py" in ps1
    assert "backups\\scheduled_backup.log" in ps1

    cron = (PROJECT_ROOT / "scripts" / "amra_backup_cron.example").read_text(encoding="utf-8")
    assert "scripts/amra_backup.py backup --keep 7" in cron

    ci = (PROJECT_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "pytest tests/test_backup_tool.py" in ci

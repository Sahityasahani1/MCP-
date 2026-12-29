"""Data Management & File Download Router (Tenant-Isolated & Hardened Security)."""

import re
import secrets
import pandas as pd
from fastapi import APIRouter, HTTPException, UploadFile, File, Depends, Response, Security, Query, status
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer, APIKeyHeader
from pathlib import Path
from typing import Dict, Any, Optional

from ..config import settings
from ..auth import get_current_user, bearer_scheme, api_key_header
from ..cache import app_cache, apply_edge_cache_headers
from ..db.database import amra_db
from ..storage import storage_manager
from ..queue import state_store

router = APIRouter(prefix="/api/data", tags=["Data Artifacts"])

# Strict security regex: alphanumerics, dashes, underscores, and single dot for supported extensions
SAFE_FILENAME_REGEX = re.compile(r"^[a-zA-Z0-9_\-]+\.(csv|parquet)$")
SUPPORTED_UPLOAD_EXTS = (".csv", ".parquet", ".xlsx", ".jsonl", ".json")


@router.get("/processed")
async def list_processed_files(
    response: Response,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Returns cleaned CSV and Parquet files owned by the current authenticated user."""
    user_id = current_user.get("id", "usr_default_dev")
    is_admin = current_user.get("role") == "admin"

    cache_key = f"data:processed_file_list:{user_id}"
    cached, hit, age = app_cache.get(cache_key)
    if hit and cached:
        apply_edge_cache_headers(response, ttl_seconds=10, is_hit=True, age_seconds=age)
        return cached

    seen_names = set()
    files = []

    # 1. User-owned artifacts from DB
    for art in amra_db.list_user_artifacts(user_id=user_id, limit=100):
        fname = art["filename"]
        if fname in seen_names:
            continue
        seen_names.add(fname)
        files.append({
            "filename": fname,
            "format": art["format"],
            "size_bytes": art["size_bytes"],
            "modified_at": art["created_at"],
            "owner_id": user_id,
        })

    # 2. Tenant local processed_data/{user_id}/ directory
    tenant_dir = storage_manager.get_user_processed_dir(user_id)
    for f in tenant_dir.iterdir():
        if f.suffix in (".csv", ".parquet") and f.name not in seen_names:
            seen_names.add(f.name)
            files.append({
                "filename": f.name,
                "format": f.suffix[1:].upper(),
                "size_bytes": f.stat().st_size,
                "modified_at": f.stat().st_mtime,
                "owner_id": user_id,
            })

    # 3. Root legacy processed_data/ only visible to system admin
    if is_admin:
        processed_dir = settings.DATA_PROCESSED_DIR.resolve()
        if processed_dir.exists():
            for f in processed_dir.iterdir():
                if f.is_file() and f.suffix in (".csv", ".parquet") and f.name not in seen_names:
                    seen_names.add(f.name)
                    files.append({
                        "filename": f.name,
                        "format": f.suffix[1:].upper(),
                        "size_bytes": f.stat().st_size,
                        "modified_at": f.stat().st_mtime,
                        "owner_id": "system",
                    })

    payload = {"files": files}
    app_cache.set(cache_key, payload, ttl=10)
    apply_edge_cache_headers(response, ttl_seconds=10, is_hit=False)
    return payload


@router.post("/download-ticket/{filename}")
async def issue_download_ticket(
    filename: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mints a single-use 60-second download ticket bound to user_id & filename (keeps JWTs out of URLs)."""
    if not SAFE_FILENAME_REGEX.match(filename) or ".." in filename or "/" in filename or "\\" in filename:
        raise HTTPException(status_code=400, detail="Invalid filename format or disallowed extension.")

    user_id = current_user.get("id", "usr_default_dev")
    role = current_user.get("role", "user")
    is_admin = role == "admin"

    artifact = amra_db.get_user_artifact_by_filename(user_id=user_id, filename=filename)
    file_path = storage_manager.resolve_download_path(filename=filename, user_id=user_id, is_admin=is_admin)
    if not file_path and artifact:
        candidate = (settings.DATA_PROCESSED_DIR.resolve() / filename).resolve()
        if settings.DATA_PROCESSED_DIR.resolve() in candidate.parents and candidate.exists():
            file_path = candidate

    if not artifact and (not file_path or not file_path.exists()):
        raise HTTPException(status_code=404, detail="File not found or access denied.")

    ticket = state_store.create_download_ticket(user_id=user_id, role=role, filename=filename, ttl_seconds=60)
    return {
        "ticket": ticket,
        "expires_in_seconds": 60,
        "download_url": f"/api/data/download/{filename}?ticket={ticket}",
    }


@router.get("/download/{filename}")
async def download_file(
    filename: str,
    ticket: Optional[str] = Query(None, description="Single-use 60s download ticket"),
    bearer_creds: Optional[HTTPAuthorizationCredentials] = Security(bearer_scheme),
    header_key: Optional[str] = Security(api_key_header),
    query_key: Optional[str] = Query(None, alias="api_key"),
):
    """Safely downloads a cleaned dataset file using a single-use ticket or Bearer auth."""
    # 1. Regex validation against path traversal characters, directory separators, and disallowed extensions
    if not SAFE_FILENAME_REGEX.match(filename) or ".." in filename or "/" in filename or "\\" in filename:
        raise HTTPException(status_code=400, detail="Invalid filename format or disallowed extension.")

    if ticket:
        ticket_info = state_store.pop_download_ticket(ticket)
        if not ticket_info or ticket_info.get("filename") != filename:
            raise HTTPException(status_code=401, detail="Invalid or expired download ticket.")
        user_id = ticket_info["user_id"]
        is_admin = ticket_info.get("role") == "admin"
    else:
        current_user = await get_current_user(bearer_creds=bearer_creds, header_key=header_key, query_key=query_key)
        user_id = current_user.get("id", "usr_default_dev")
        is_admin = current_user.get("role") == "admin"

    # 2. Check R2 object storage first if user owns an artifact
    artifact = amra_db.get_user_artifact_by_filename(user_id=user_id, filename=filename)
    if artifact and storage_manager.r2_enabled:
        presigned = storage_manager.generate_presigned_url(artifact["storage_key"], expires_in=300)
        if presigned:
            return RedirectResponse(url=presigned)

    # 3. Check local tenant-scoped disk (and root processed_data for admins or registered owner)
    file_path = storage_manager.resolve_download_path(filename=filename, user_id=user_id, is_admin=is_admin)
    if not file_path and artifact:
        candidate = (settings.DATA_PROCESSED_DIR.resolve() / filename).resolve()
        if settings.DATA_PROCESSED_DIR.resolve() in candidate.parents and candidate.exists():
            file_path = candidate

    if not file_path or not file_path.exists():
        raise HTTPException(status_code=404, detail="File not found or access denied.")

    media_type = "text/csv" if filename.endswith(".csv") else "application/octet-stream"
    return FileResponse(path=file_path, filename=filename, media_type=media_type)


@router.delete("/processed/{filename}")
async def delete_processed_file(
    filename: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Deletes a processed dataset artifact owned by the current authenticated user."""
    if not SAFE_FILENAME_REGEX.match(filename) or ".." in filename or "/" in filename or "\\" in filename:
        raise HTTPException(status_code=400, detail="Invalid filename format.")

    user_id = current_user.get("id", "usr_default_dev")
    is_admin = current_user.get("role") == "admin"

    file_path = storage_manager.resolve_download_path(filename=filename, user_id=user_id, is_admin=is_admin)
    deleted_db = amra_db.delete_user_artifact(user_id=user_id, filename=filename)

    if file_path and file_path.exists():
        file_path.unlink(missing_ok=True)
        deleted_disk = True
    else:
        deleted_disk = False

    if not deleted_db and not deleted_disk:
        raise HTTPException(status_code=404, detail="Artifact not found or access denied.")

    app_cache.delete(f"data:processed_file_list:{user_id}")
    return {"status": "deleted", "filename": filename}


@router.post("/upload")
async def upload_csv_dataset(
    file: UploadFile = File(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Safely uploads a tabular dataset (.csv, .parquet, .xlsx, .jsonl) scoped to the authenticated user."""
    user_id = current_user.get("id", "usr_default_dev")

    allowed, _ = state_store.check_rate_limit("upload", user_id, settings.RATE_LIMIT_UPLOAD_RPH, 3600)
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Hourly upload rate limit exceeded. Please wait before uploading more datasets.",
        )

    orig_name = (file.filename or "").strip()
    lower_name = orig_name.lower()
    matched_ext = next((ext for ext in SUPPORTED_UPLOAD_EXTS if lower_name.endswith(ext)), None)
    if not matched_ext:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type. Supported formats: {', '.join(SUPPORTED_UPLOAD_EXTS)}",
        )

    raw_stem = orig_name[: -len(matched_ext)]
    clean_stem = re.sub(r"[^a-zA-Z0-9_\-]", "_", raw_stem)[:50] or "dataset"
    clean_name = f"{clean_stem}{matched_ext}"

    raw_dir = storage_manager.get_user_raw_dir(user_id)
    target_path = (raw_dir / clean_name).resolve()

    if raw_dir not in target_path.parents and raw_dir != target_path.parent:
        raise HTTPException(status_code=403, detail="Directory traversal attempt detected.")

    if target_path.exists():
        clean_stem = f"{clean_stem}_{secrets.token_hex(3)}"
        clean_name = f"{clean_stem}{matched_ext}"
        target_path = (raw_dir / clean_name).resolve()

    max_mb = max(1, int(settings.MAX_DATASET_DOWNLOAD_MB))
    max_bytes = max_mb * 1024 * 1024
    chunk_size = 1024 * 1024
    total_bytes = 0

    try:
        with open(target_path, "wb") as f:
            while chunk := await file.read(chunk_size):
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    f.close()
                    target_path.unlink(missing_ok=True)
                    raise HTTPException(status_code=400, detail=f"File exceeds {max_mb} MB ceiling limit.")
                f.write(chunk)
    except HTTPException:
        raise
    except Exception as exc:
        target_path.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=f"Failed to write file: {str(exc)}")

    # Parse preview safely across tabular formats
    try:
        if matched_ext == ".csv":
            df = pd.read_csv(target_path, nrows=10)
        elif matched_ext == ".parquet":
            df = pd.read_parquet(target_path).head(10)
        elif matched_ext == ".xlsx":
            df = pd.read_excel(target_path, nrows=10)
        else:
            df = pd.read_json(target_path, lines=(matched_ext == ".jsonl")).head(10)

        num_cols = len(df.columns)
        headers = [str(c) for c in list(df.columns[:25])]
        preview_rows = df.head(5).fillna("").to_dict(orient="records")
    except Exception as exc:
        target_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"Failed to parse tabular file: {str(exc)}")

    # Register upload artifact and optional R2 backup
    storage_key = f"raw/{user_id}/{clean_name}"
    storage_manager.upload_to_r2(target_path, storage_key)
    amra_db.register_artifact(
        user_id=user_id,
        filename=clean_name,
        fmt=matched_ext[1:],
        storage_key=storage_key,
        size_bytes=total_bytes,
        dataset_id=f"local/{clean_stem}",
    )

    return {
        "status": "success",
        "filename": clean_name,
        "dataset_id": f"local/{clean_stem}",
        "size_bytes": total_bytes,
        "columns_count": num_cols,
        "sample_headers": headers,
        "preview": preview_rows,
        "message": f"Dataset {clean_name} uploaded successfully and ready for autonomous cleaning.",
    }

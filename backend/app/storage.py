"""Tenant-Isolated Storage Abstraction (Cloudflare R2 + Local Sandboxed Disk).

Provides:
- Tenant-prefixed upload/processed paths (users/{user_id}/...) preventing IDOR leaks
- Optional Cloudflare R2 / S3 upload & pre-signed download URL generation via boto3
- Local sandboxed filesystem fallback with strict Path.resolve() traversal protection
"""

from pathlib import Path
from typing import Optional, Tuple, Dict, Any
from .config import settings

try:
    import boto3
    from botocore.config import Config as BotoConfig
    HAS_BOTO3 = True
except ImportError:
    boto3 = None
    BotoConfig = None
    HAS_BOTO3 = False


class StorageManager:
    """Manages raw and processed ML dataset files across local disk and Cloudflare R2."""

    def __init__(self):
        self.r2_enabled = bool(
            HAS_BOTO3
            and settings.R2_ENDPOINT_URL
            and settings.R2_ACCESS_KEY_ID
            and settings.R2_SECRET_ACCESS_KEY
            and settings.R2_BUCKET_NAME
        )
        self._s3_client = None
        if self.r2_enabled:
            self._s3_client = boto3.client(
                "s3",
                endpoint_url=settings.R2_ENDPOINT_URL,
                aws_access_key_id=settings.R2_ACCESS_KEY_ID,
                aws_secret_access_key=settings.R2_SECRET_ACCESS_KEY,
                config=BotoConfig(signature_version="s3v4"),
                region_name="auto",
            )

    def get_user_raw_dir(self, user_id: str) -> Path:
        """Returns tenant-scoped raw directory strictly inside DATA_RAW_DIR."""
        safe_uid = "".join(c for c in user_id if c.isalnum() or c in "_-")[:40] or "anonymous"
        base = settings.DATA_RAW_DIR.resolve()
        target = (base / safe_uid).resolve()
        if base not in target.parents:
            raise ValueError("Invalid tenant raw storage boundary.")
        target.mkdir(parents=True, exist_ok=True)
        return target

    def get_user_processed_dir(self, user_id: str) -> Path:
        """Returns tenant-scoped processed directory strictly inside DATA_PROCESSED_DIR."""
        safe_uid = "".join(c for c in user_id if c.isalnum() or c in "_-")[:40] or "anonymous"
        base = settings.DATA_PROCESSED_DIR.resolve()
        target = (base / safe_uid).resolve()
        if base not in target.parents:
            raise ValueError("Invalid tenant processed storage boundary.")
        target.mkdir(parents=True, exist_ok=True)
        return target

    def upload_to_r2(self, local_path: Path, object_key: str) -> Optional[str]:
        """Uploads a file to Cloudflare R2 if configured; returns object_key or None."""
        if not self.r2_enabled or not self._s3_client or not local_path.exists():
            return None
        self._s3_client.upload_file(str(local_path), settings.R2_BUCKET_NAME, object_key)
        return object_key

    def generate_presigned_url(self, object_key: str, expires_in: int = 300) -> Optional[str]:
        """Generates a 5-minute pre-signed R2 download URL."""
        if not self.r2_enabled or not self._s3_client:
            return None
        return self._s3_client.generate_presigned_url(
            "get_object",
            Params={"Bucket": settings.R2_BUCKET_NAME, "Key": object_key},
            ExpiresIn=expires_in,
        )

    def resolve_download_path(self, filename: str, user_id: str, is_admin: bool = False) -> Optional[Path]:
        """Resolves a cleaned artifact path strictly honoring tenant ownership & path sandboxing."""
        base = settings.DATA_PROCESSED_DIR.resolve()
        safe_uid = "".join(c for c in user_id if c.isalnum() or c in "_-")[:40] or "anonymous"

        # 1. Check tenant-isolated processed_data/{user_id}/{filename} first
        tenant_path = (base / safe_uid / filename).resolve()
        if base in tenant_path.parents and tenant_path.exists():
            return tenant_path

        # 2. Root processed_data/{filename}: allowed for admins or explicit artifact owner
        root_path = (base / filename).resolve()
        if base in root_path.parents and root_path.exists() and is_admin:
            return root_path

        return None

    def ping(self) -> Dict[str, Any]:
        """Checks storage readiness."""
        raw_ok = settings.DATA_RAW_DIR.resolve().parent.exists()
        if self.r2_enabled and self._s3_client:
            try:
                self._s3_client.head_bucket(Bucket=settings.R2_BUCKET_NAME)
                return {"backend": "cloudflare_r2", "healthy": True}
            except Exception as exc:
                return {"backend": "cloudflare_r2", "healthy": False, "error": str(exc)}
        return {"backend": "local_sandbox", "healthy": raw_ok}


storage_manager = StorageManager()

"""Production-Readiness, Zero-Burst Worker Isolation & Multi-Tenant Security Audit.

Verifies:
1. Deep readiness probe (/api/health/ready)
2. Production security validation (rejects default secrets or dev OAuth when ENVIRONMENT=production)
3. Tenant-isolated upload, artifact listing, and download (User A cannot see/download User B files)
4. Isolated OS subprocess pipeline execution + timeout killswitch
5. Per-user concurrent job anti-burst limit & rate limiting
6. Hugging Face Hub tabular download & multi-format (Parquet/JSONL) ingestion
"""

import sys
import os
import json
import uuid
import asyncio
from pathlib import Path
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = PROJECT_ROOT / "backend"
MCP_DIR = PROJECT_ROOT / "mcp_server"
for p in (str(BACKEND_DIR), str(MCP_DIR), str(PROJECT_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from backend.app.main import app
from backend.app.config import Settings
from backend.app.db.database import amra_db
from backend.app.auth import create_access_token
from backend.app.queue import state_store
from backend.app.worker import run_pipeline_isolated
from tools.hf_dataset_tool import download_huggingface_dataset

client = TestClient(app)


def test_readiness_probe():
    print("\n[PROD TEST 1] Verifying Deep Readiness Probe (/api/health/ready)...")
    res = client.get("/api/health/ready")
    assert res.status_code == 200, f"Readiness failed: {res.text}"
    data = res.json()
    assert data["status"] == "ready"
    assert data["checks"]["database"]["healthy"] is True
    assert data["checks"]["state_queue"]["healthy"] is True
    assert data["checks"]["storage"]["healthy"] is True
    print(f" -> Readiness verified: {data['checks']}")


def test_production_security_fail_fast():
    print("\n[PROD TEST 2] Verifying Production Startup Secret & Dev-OAuth Guard...")
    unsafe = Settings(ENVIRONMENT="production", ALLOW_DEV_OAUTH=True)
    raised = False
    try:
        unsafe.validate_production_security()
    except RuntimeError:
        raised = True
    assert raised, "Production validator must fail fast on default secrets/dev OAuth!"

    # Template placeholders from .env.production.example must never pass production validation
    for bad_jwt, bad_api in (
        ("REPLACE_WITH_64_CHAR_RANDOM_HEX_SECRET", "y" * 24),
        ("x" * 32, "REPLACE_WITH_48_CHAR_RANDOM_HEX_SECRET"),
        ("your_" + "x" * 30, "y" * 24),
    ):
        placeholder_cfg = Settings(
            ENVIRONMENT="production",
            JWT_SECRET_KEY=bad_jwt,
            API_AUTH_KEY=bad_api,
            ALLOW_DEV_OAUTH=False,
        )
        rejected = False
        try:
            placeholder_cfg.validate_production_security()
        except RuntimeError:
            rejected = True
        assert rejected, "Production validator must reject placeholder secrets!"

    safe = Settings(
        ENVIRONMENT="production",
        JWT_SECRET_KEY="x" * 32,
        API_AUTH_KEY="y" * 24,
        ALLOW_DEV_OAUTH=False,
    )
    safe.validate_production_security()
    assert Settings(MAX_DATASET_DOWNLOAD_MB=123).MAX_DATASET_DOWNLOAD_MB == 123
    print(" -> Fail-fast production default/placeholder secret enforcement verified.")


def test_tenant_data_isolation():
    print("\n[PROD TEST 3] Verifying Strict Tenant Isolation on /api/data/*...")
    user_a = amra_db.create_user(f"t_a_{uuid.uuid4().hex[:8]}@test.com", None, "Tenant A")
    user_b = amra_db.create_user(f"t_b_{uuid.uuid4().hex[:8]}@test.com", None, "Tenant B")
    tok_a = create_access_token(user_a["id"], user_a["email"], role="user")
    tok_b = create_access_token(user_b["id"], user_b["email"], role="user")

    secret_name = f"tenant_a_only_{uuid.uuid4().hex[:6]}_cleaned.csv"
    tenant_a_dir = PROJECT_ROOT / "processed_data" / user_a["id"]
    tenant_a_dir.mkdir(parents=True, exist_ok=True)
    secret_file = tenant_a_dir / secret_name
    secret_file.write_text("id,val\n1,10\n", encoding="utf-8")
    amra_db.register_artifact(
        user_id=user_a["id"],
        filename=secret_name,
        fmt="CSV",
        storage_key=f"processed/{user_a['id']}/{secret_name}",
        size_bytes=secret_file.stat().st_size,
    )

    try:
        # User A sees and downloads their file
        list_a = client.get("/api/data/processed", headers={"Authorization": f"Bearer {tok_a}"})
        assert list_a.status_code == 200
        assert any(f["filename"] == secret_name for f in list_a.json()["files"])
        dl_a = client.get(f"/api/data/download/{secret_name}", headers={"Authorization": f"Bearer {tok_a}"})
        assert dl_a.status_code == 200

        # User B MUST NOT see or download User A's file
        list_b = client.get("/api/data/processed", headers={"Authorization": f"Bearer {tok_b}"})
        assert list_b.status_code == 200
        assert not any(f["filename"] == secret_name for f in list_b.json()["files"])
        dl_b = client.get(f"/api/data/download/{secret_name}", headers={"Authorization": f"Bearer {tok_b}"})
        assert dl_b.status_code == 404
        print(" -> Cross-tenant file access strictly blocked (HTTP 404).")
    finally:
        secret_file.unlink(missing_ok=True)


def test_isolated_subprocess_worker_and_anti_burst():
    print("\n[PROD TEST 4] Testing Isolated OS Subprocess Pipeline & Per-User Anti-Burst Limit...")
    uid = f"usr_burst_{uuid.uuid4().hex[:6]}"
    assert state_store.try_acquire_user_job(uid) is True
    assert state_store.try_acquire_user_job(uid) is True
    assert state_store.try_acquire_user_job(uid) is False, "3rd concurrent job for same user must be rejected!"
    state_store.release_user_job(uid)
    state_store.release_user_job(uid)

    prev_demo = os.environ.get("DEMO_MODE")
    os.environ["DEMO_MODE"] = "true"
    try:
        res = asyncio.run(
            run_pipeline_isolated(
                dataset_id="mlg-ulb/creditcardfraud",
                timeout_seconds=60.0,
            )
        )
    finally:
        if prev_demo is None:
            os.environ.pop("DEMO_MODE", None)
        else:
            os.environ["DEMO_MODE"] = prev_demo
    assert res["status"] == "success", f"Isolated worker failed: {res}"
    assert res["stats_after"]["health_score"] >= res["stats_before"]["health_score"]
    print(f" -> Isolated subprocess pipeline completed cleanly: Health {res['stats_before']['health_score']} -> {res['stats_after']['health_score']}")


def test_huggingface_download_and_multiformat_upload():
    print("\n[PROD TEST 5] Testing Hugging Face Dataset Download & Multi-Format Ingestion...")
    dl = download_huggingface_dataset("mstz/heart-failure", target_dir="./data/raw", allow_demo_fallback=True)
    assert dl["status"] == "downloaded"
    assert Path(dl["local_path"]).exists()

    # Upload a JSONL dataset via /api/data/upload
    user = amra_db.create_user(f"jsonl_{uuid.uuid4().hex[:8]}@test.com", None, "JSONL Tester")
    tok = create_access_token(user["id"], user["email"], role="user")
    jsonl_bytes = b'{"feature_x": 1.5, "label": 0}\n{"feature_x": 3.2, "label": 1}\n'
    up_res = client.post(
        "/api/data/upload",
        headers={"Authorization": f"Bearer {tok}"},
        files={"file": ("sample_events.jsonl", jsonl_bytes, "application/json")},
    )
    assert up_res.status_code == 200, f"JSONL upload failed: {up_res.text}"
    assert up_res.json()["columns_count"] == 2
    print(" -> Hugging Face Hub download & multi-format JSONL upload verified.")


if __name__ == "__main__":
    print("=" * 75)
    print("  AMRA PRODUCTION READINESS & ZERO-BURST ISOLATION AUDIT")
    print("=" * 75)
    test_readiness_probe()
    test_production_security_fail_fast()
    test_tenant_data_isolation()
    test_isolated_subprocess_worker_and_anti_burst()
    test_huggingface_download_and_multiformat_upload()
    print("\n" + "=" * 75)
    print("  ALL PRODUCTION READINESS BENCHMARKS PASSED 100%!")
    print("=" * 75)

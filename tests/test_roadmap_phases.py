"""Comprehensive Audit for Roadmap Phases 1-4 (RBAC, Tickets, ML Intelligence, PDF Q&A & BYOK).

Verifies:
1. Phase 1 RBAC: standard users receive HTTP 403 on DNS write & Cache purge endpoints (admin succeeds)
2. Phase 1 Security: single-use download tickets + tenant DELETE /api/data/processed/{filename}
3. Phase 2 ML Intelligence: continuous Regression target (LGBMRegressor R2/RMSE/MAE) + categorical OrdinalEncoder + target leakage warnings
4. Phase 3 Agent Intelligence: PDF SSRF allowlist rejection + token-by-token LLM streaming chunks
5. Phase 4 User Workspace: Fernet BYOK credential encryption/storage API
"""

import sys
import json
import uuid
import asyncio
from pathlib import Path
import pandas as pd
import numpy as np
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = PROJECT_ROOT / "backend"
MCP_DIR = PROJECT_ROOT / "mcp_server"
for p in (str(BACKEND_DIR), str(MCP_DIR), str(PROJECT_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from backend.app.main import app
from backend.app.config import settings
from backend.app.db.database import amra_db
from backend.app.auth import create_access_token, decrypt_secret
from backend.app.agent.orchestrator import AgentOrchestrator
from pipeline.clean_data import clean_tabular_dataset
from tools.pdf_reader_tool import validate_academic_pdf_url

client = TestClient(app)
ADMIN_HEADERS = {"Authorization": f"Bearer {settings.API_AUTH_KEY}"}


def test_01_admin_rbac_enforced():
    print("\n[ROADMAP TEST 1] Verifying Admin RBAC on Infrastructure Mutations...")
    std_user = amra_db.create_user(f"rbac_{uuid.uuid4().hex[:8]}@test.com", None, "Standard Researcher")
    std_tok = create_access_token(std_user["id"], std_user["email"], role="user")
    std_headers = {"Authorization": f"Bearer {std_tok}"}

    # Standard user MUST be blocked from cache purge and DNS mutations
    r_purge = client.post("/api/cache/purge", headers=std_headers)
    assert r_purge.status_code == 403, f"Expected 403 for non-admin cache purge, got {r_purge.status_code}"

    r_dns = client.post(
        "/api/dns/records",
        headers=std_headers,
        json={"name": "evil.amra.ai", "type": "A", "content": "1.2.3.4"},
    )
    assert r_dns.status_code == 403, f"Expected 403 for non-admin DNS create, got {r_dns.status_code}"

    # Admin key still works
    r_admin = client.post("/api/cache/purge", headers=ADMIN_HEADERS, json={"prefix": "nonexistent_prefix:"})
    assert r_admin.status_code == 200
    print(" -> Non-admin HTTP 403 enforcement & Admin pass verified.")


def test_02_download_ticket_and_delete():
    print("\n[ROADMAP TEST 2] Testing Single-Use Download Tickets & Artifact Deletion...")
    user = amra_db.create_user(f"tkt_{uuid.uuid4().hex[:8]}@test.com", None, "Ticket User")
    tok = create_access_token(user["id"], user["email"], role="user")
    hdrs = {"Authorization": f"Bearer {tok}"}

    fname = f"ticket_test_{uuid.uuid4().hex[:6]}_cleaned.csv"
    t_dir = PROJECT_ROOT / "processed_data" / user["id"]
    t_dir.mkdir(parents=True, exist_ok=True)
    fpath = t_dir / fname
    fpath.write_text("col1,col2\n1,2\n", encoding="utf-8")
    amra_db.register_artifact(user["id"], fname, "CSV", f"processed/{user['id']}/{fname}", size_bytes=fpath.stat().st_size)

    try:
        # 1. Mint ticket
        t_res = client.post(f"/api/data/download-ticket/{fname}", headers=hdrs)
        assert t_res.status_code == 200, t_res.text
        dl_url = t_res.json()["download_url"]
        assert "api_key=" not in dl_url and "ticket=" in dl_url

        # 2. First download with ticket succeeds (no Bearer header needed)
        dl_1 = client.get(dl_url)
        assert dl_1.status_code == 200
        assert b"col1,col2" in dl_1.content

        # 3. Ticket replay MUST fail (single-use)
        dl_2 = client.get(dl_url)
        assert dl_2.status_code == 401

        # 4. Delete artifact cleanly
        del_res = client.delete(f"/api/data/processed/{fname}", headers=hdrs)
        assert del_res.status_code == 200
        assert not fpath.exists()
        print(" -> Single-use download ticket, replay block & tenant artifact delete verified.")
    finally:
        fpath.unlink(missing_ok=True)


def test_03_regression_categorical_and_leakage():
    print("\n[ROADMAP TEST 3] Testing Regression AutoML, Categorical Encoding & Leakage Detection...")
    scratch = PROJECT_ROOT / "data" / "test_scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    reg_csv = scratch / f"housing_reg_{uuid.uuid4().hex[:6]}.csv"
    np.random.seed(7)
    n = 120
    sq_ft = np.random.uniform(800, 3500, size=n)
    neighborhood = np.random.choice(["North", "South", "East", "West"], size=n)
    price = sq_ft * 150.0 + np.random.normal(0, 5000, size=n)
    leaky_col = price * 1.0001  # Intentional near-perfect correlation >= 0.98
    pd.DataFrame({
        "neighborhood": neighborhood,
        "sq_ft": sq_ft,
        "const_flag": [1] * n,
        "leaky_proxy": leaky_col,
        "price": price,
    }).to_csv(reg_csv, index=False)

    try:
        res = clean_tabular_dataset(reg_csv, output_dir=scratch, dataset_name="reg_audit")
        bench = res["baseline_benchmark"]
        assert bench["status"] == "success", bench
        assert bench["task_type"] == "regression", f"Expected regression, got {bench}"
        assert "rmse" in bench["metrics"] and "r2" in bench["metrics"]
        assert "neighborhood" in bench["categorical_features_encoded"]
        assert "const_flag" in bench["constant_columns"]
        assert any(w["feature"] == "leaky_proxy" for w in bench["leakage_warnings"])
        print(f" -> Regression metrics verified: R2={bench['metrics']['r2']}, leakage & constant columns flagged.")
    finally:
        reg_csv.unlink(missing_ok=True)
        for p in scratch.glob("reg_audit*"):
            p.unlink(missing_ok=True)


def test_04_pdf_ssrf_and_streaming_chunks():
    print("\n[ROADMAP TEST 4] Testing PDF SSRF Domain Allowlist & Incremental Streaming...")
    for bad_url in ("http://127.0.0.1:8000/secret.pdf", "https://169.254.169.254/latest/meta-data", "ftp://arxiv.org/pdf/123.pdf"):
        blocked = False
        try:
            validate_academic_pdf_url(bad_url)
        except ValueError:
            blocked = True
        assert blocked, f"SSRF guard failed to block {bad_url}"

    assert validate_academic_pdf_url("https://arxiv.org/pdf/2008.08692.pdf")

    async def collect():
        deltas = []
        async for ch in AgentOrchestrator.stream_chat_turn(
            message="Survey transformer models",
            session_id=f"stream_tok_{uuid.uuid4().hex[:6]}",
            provider_override="mock",
        ):
            if ch.startswith("data: "):
                ev = json.loads(ch[6:].strip())
                if ev.get("type") == "text_delta":
                    deltas.append(ev["content"])
        return deltas

    text_deltas = asyncio.run(collect())
    assert len(text_deltas) >= 2, f"Expected multi-chunk incremental token streaming, got {len(text_deltas)} chunk(s)"
    print(f" -> SSRF allowlist & multi-chunk SSE streaming ({len(text_deltas)} deltas) verified.")


def test_05_byok_encrypted_credentials():
    print("\n[ROADMAP TEST 5] Testing Encrypted BYOK Credentials API...")
    user = amra_db.create_user(f"byok_{uuid.uuid4().hex[:8]}@test.com", None, "BYOK User")
    tok = create_access_token(user["id"], user["email"], role="user")
    hdrs = {"Authorization": f"Bearer {tok}"}

    secret_val = "AIzaSyTestSecretKey998877"
    save_res = client.put("/api/auth/credentials", headers=hdrs, json={"provider": "gemini", "api_key": secret_val})
    assert save_res.status_code == 200, save_res.text

    # Listing returns status metadata only — NEVER plaintext key
    list_res = client.get("/api/auth/credentials", headers=hdrs)
    assert list_res.status_code == 200
    assert secret_val not in list_res.text
    assert any(c["provider"] == "gemini" and c["configured"] is True for c in list_res.json()["credentials"])

    # Stored ciphertext decrypts cleanly on server
    enc_stored = amra_db.get_user_credential(user["id"], "gemini")
    assert enc_stored and enc_stored != secret_val
    assert decrypt_secret(enc_stored) == secret_val

    del_res = client.delete("/api/auth/credentials/gemini", headers=hdrs)
    assert del_res.status_code == 200
    print(" -> Fernet-encrypted BYOK credential lifecycle verified.")


if __name__ == "__main__":
    print("=" * 75)
    print("  AMRA ROADMAP PHASES 1-4 VERIFICATION AUDIT")
    print("=" * 75)
    test_01_admin_rbac_enforced()
    test_02_download_ticket_and_delete()
    test_03_regression_categorical_and_leakage()
    test_04_pdf_ssrf_and_streaming_chunks()
    test_05_byok_encrypted_credentials()
    print("\n" + "=" * 75)
    print("  ALL ROADMAP PHASES 1-4 TESTS PASSED 100%!")
    print("=" * 75)

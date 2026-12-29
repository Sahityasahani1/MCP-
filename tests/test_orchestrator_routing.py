"""Routing unit tests for [P1.4] classify_query_intent."""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = PROJECT_ROOT / "backend"
MCP_DIR = PROJECT_ROOT / "mcp_server"
for p in (str(BACKEND_DIR), str(MCP_DIR), str(PROJECT_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.agent.orchestrator import classify_query_intent


def test_topical_explain_queries_never_skipped_as_meta():
    r1 = classify_query_intent("Explain GNN fraud detection papers")
    assert r1["is_meta"] is False
    assert r1["route"] == "papers"
    assert r1["is_academic"] is True
    assert r1["is_dataset"] is False

    r2 = classify_query_intent("Explain the architecture of Vision Transformers in cs.CV")
    assert r2["is_meta"] is False
    assert r2["route"] == "papers"


def test_explicit_amra_meta_queries_route_to_meta():
    for q in (
        "How does AMRA work?",
        "Explain AMRA architecture and data preparation flow",
        "Who are you and what can you do?",
        "Hello!",
    ):
        r = classify_query_intent(q)
        assert r["is_meta"] is True, f"Expected meta for {q}"
        assert r["route"] == "meta"


def test_dataset_only_both_local_and_pdf_routes():
    r_ds = classify_query_intent("Find regression dataset for California housing prices")
    assert r_ds["route"] == "datasets"
    assert r_ds["is_dataset"] is True and r_ds["is_academic"] is False

    r_both = classify_query_intent("Find high-citation papers on GNN for fraud and sourced datasets")
    assert r_both["route"] == "both"
    assert r_both["is_academic"] is True and r_both["is_dataset"] is True

    r_local = classify_query_intent("Clean local/my_uploaded_file")
    assert r_local["route"] == "local"
    assert r_local["local_dataset_id"] == "local/my_uploaded_file"

    r_pdf = classify_query_intent("Summarize methodology in https://arxiv.org/pdf/2008.08692.pdf")
    assert r_pdf["route"] == "pdf"
    assert r_pdf["pdf_urls"] == ["https://arxiv.org/pdf/2008.08692.pdf"]

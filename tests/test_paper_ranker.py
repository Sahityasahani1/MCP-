"""Tests for [P3.3] dedupe/RRF fusion and [P3.4] multi-signal paper ranking."""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = PROJECT_ROOT / "mcp_server"
if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

from conftest import load_discovery_fixture
from tools.openalex_tool import _parse_openalex_work
from tools.paper_ranker import fuse_and_dedupe_papers, rank_papers
from tools.query_planner import build_deterministic_query_plan


def test_cross_source_dedupe_and_rrf_merges_provenance():
    oa_raw = load_discovery_fixture("openalex_works.json")["results"]
    oa_items = [_parse_openalex_work(w, i) for i, w in enumerate(oa_raw)]
    arxiv_items = [
        {
            "id": "2008.08692v2",
            "title": "Enhancing Graph Neural Network-based Fraud Detectors against Camouflaged Fraudsters",
            "pdf_url": "https://arxiv.org/pdf/2008.08692.pdf",
            "summary": "CARE-GNN camouflaged fraud detectors with label-aware similarity.",
            "published": "2020-08-19",
            "source": "arXiv",
            "categories": ["cs.LG"],
            "has_oa_pdf": True,
        },
        {
            "id": "2411.05815v1",
            "title": "Graph Neural Networks for Financial Fraud Detection: A Comprehensive Benchmark",
            "pdf_url": "https://arxiv.org/pdf/2411.05815.pdf",
            "summary": "Heterogeneous GNN focal loss credit card fraud benchmark.",
            "published": "2024-11-11",
            "source": "arXiv",
            "categories": ["cs.CE", "cs.LG"],
            "has_oa_pdf": True,
        },
    ]

    fused = fuse_and_dedupe_papers([oa_items, arxiv_items])
    care_matches = [p for p in fused if "camouflaged fraudsters" in p["title"].lower()]
    assert len(care_matches) == 1
    assert set(care_matches[0]["provenance"]) == {"OpenAlex", "arXiv"}
    assert care_matches[0]["citation_count"] == 728


def test_relevant_recent_paper_outranks_old_citation_giant_and_llm_rerank_fallback(monkeypatch):
    oa_raw = load_discovery_fixture("openalex_works.json")["results"]
    oa_items = [_parse_openalex_work(w, i) for i, w in enumerate(oa_raw)]
    plan = build_deterministic_query_plan("Graph neural networks for credit card financial fraud detection benchmark")

    ranked = rank_papers(plan, [oa_items], top_k=5)
    top_ids = [p["id"] for p in ranked]
    # W4404740001 (2024, 94 cites, exact topic) MUST rank ahead of W2963403333 (2017 Kipf GCN, 28,400 cites)
    assert top_ids.index("W4404740001") < top_ids.index("W2963403333")
    assert all(0.0 <= p["relevance_score"] <= 1.0 and len(p["ranking_reasons"]) >= 3 for p in ranked)

    # LLM rerank enabled with failing callable -> deterministic order intact
    monkeypatch.setenv("ENABLE_LLM_RERANK", "true")

    def broken_rerank(q, batch):
        raise RuntimeError("Reranker timeout")

    ranked_fb = rank_papers(plan, [oa_items], top_k=5, llm_reranker=broken_rerank, use_cache=False)
    assert [p["id"] for p in ranked_fb] == top_ids

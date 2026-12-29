"""Offline BM25 PDF chunk ranking, citations & optional embeddings tests [P4.3]."""

import io
import socket
import sys
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = PROJECT_ROOT / "mcp_server"
if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

from conftest import load_discovery_fixture
import tools.pdf_reader_tool as pdf_mod


class _MockHTTPResp:
    def __init__(self, body: bytes):
        self.status = 200
        self.headers = {"Content-Type": "application/pdf"}
        self._stream = io.BytesIO(body)

    def read(self, n: int = -1):
        return self._stream.read(n)

    def close(self):
        pass


def test_bm25_ranks_matching_section_with_page_citations_and_handles_no_match(isolated_query_cache):
    public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("128.84.21.199", 443))]
    tabular_pdf = load_discovery_fixture("sample_paper_tabular.pdf")

    with patch("socket.getaddrinfo", return_value=public_dns), \
         patch.object(pdf_mod, "_open_single_hop_no_redirect", return_value=_MockHTTPResp(tabular_pdf)), \
         patch.object(pdf_mod, "global_cache", isolated_query_cache):
        res = pdf_mod.extract_paper_insights(
            "https://arxiv.org/pdf/2207.08815.pdf",
            focus_query="lightgbm xgboost irregular target functions",
        )
        assert res["status"] == "success"
        assert res["cited_excerpts"]
        assert res["cited_excerpts"][0]["score"] > 0.0
        assert res["cited_excerpts"][0]["page"] >= 1
        assert res["excerpts"][0].startswith(f"[p.{res['cited_excerpts'][0]['page']} |")

        # Completely unmatched query returns no_match instead of random irrelevant passages
        no_match = pdf_mod.extract_paper_insights(
            "https://arxiv.org/pdf/2207.08815.pdf",
            focus_query="sumerian cuneiform obsidian",
        )
        assert no_match["status"] == "no_match"
        assert no_match["excerpts"] == []
        assert no_match["cited_excerpts"] == []


def test_chunk_page_sections_bounds_chunk_lengths():
    long_text = " ".join(f"Sentence number {idx} explains tree induction over heterogeneous tabular columns." for idx in range(40))
    blocks = [{"page": 2, "section": "Methodology", "text": long_text}]
    chunks = pdf_mod.chunk_page_sections(blocks, target_min=300, target_max=600)
    assert len(chunks) >= 2
    assert all(25 <= len(c["text"]) <= 600 for c in chunks)
    assert all(c["page"] == 2 and c["section"] == "Methodology" for c in chunks)


def test_structured_paper_insight_and_comparison_deterministic_and_cached_llm(isolated_query_cache, monkeypatch):
    from tools import paper_insights as pi_mod

    public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("128.84.21.199", 443))]
    gnn_pdf = load_discovery_fixture("sample_paper_gnn.pdf")
    tabular_pdf = load_discovery_fixture("sample_paper_tabular.pdf")

    def fake_open(url, timeout=10.0):
        return _MockHTTPResp(tabular_pdf if "2207" in url else gnn_pdf)

    llm_calls = []

    def fake_llm(query, chunks):
        llm_calls.append(len(chunks))
        assert len(chunks) <= 8
        return {"problem": "LLM-synthesized fraud camouflage comparison", "method": "CARE-GNN + RL sampling"}

    with patch("socket.getaddrinfo", return_value=public_dns), \
         patch.object(pdf_mod, "_open_single_hop_no_redirect", side_effect=fake_open), \
         patch.object(pdf_mod, "global_cache", isolated_query_cache), \
         patch.object(pi_mod, "global_cache", isolated_query_cache):
        items = [
            {"id": "2008.08692", "title": "CARE-GNN Fraud", "pdf_url": "https://arxiv.org/pdf/2008.08692.pdf"},
            {"id": "2207.08815", "title": "Tabular GBDT vs NN", "pdf_url": "https://arxiv.org/pdf/2207.08815.pdf"},
        ]
        monkeypatch.setenv("ENABLE_LLM_PAPER_INSIGHTS", "false")
        comp = pi_mod.compare_papers_insights(items, focus_query="methodology focal loss lightgbm")
        assert len(comp) == 2
        assert comp[0]["status"] == "success"
        assert comp[0]["excerpts"]
        assert comp[0]["method"] or comp[0]["problem"]
        assert llm_calls == []

        # With ENABLE_LLM_PAPER_INSIGHTS=true, second identical call hits cache
        monkeypatch.setenv("ENABLE_LLM_PAPER_INSIGHTS", "true")
        ins1 = pi_mod.extract_structured_paper_insight(
            "https://arxiv.org/pdf/2008.08692.pdf",
            focus_query="similarity focal loss",
            llm_summarizer=fake_llm,
        )
        ins2 = pi_mod.extract_structured_paper_insight(
            "https://arxiv.org/pdf/2008.08692.pdf",
            focus_query="similarity focal loss",
            llm_summarizer=fake_llm,
        )
        assert ins1["problem"] == "LLM-synthesized fraud camouflage comparison"
        assert ins2["problem"] == "LLM-synthesized fraud camouflage comparison"
        assert len(llm_calls) == 1


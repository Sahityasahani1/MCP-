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

"""Fixture tests for [P2.2] arXiv connector candidate caps, malformed Atom recovery, and categories."""

import sys
import urllib.parse
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = PROJECT_ROOT / "mcp_server"
if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

from conftest import load_discovery_fixture
import tools.arxiv_tool as arxiv_mod


class _FakeReqResp:
    def __init__(self, status_code: int, text: str):
        self.status_code = status_code
        self.text = text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def test_arxiv_candidate_cap_and_category_filter(isolated_query_cache, monkeypatch):
    monkeypatch.setenv("ARXIV_MIN_INTERVAL_SECONDS", "0")
    arxiv_mod.arxiv_rate_limiter.reset()
    atom_xml = load_discovery_fixture("arxiv_atom.xml")
    captured = {}

    def fake_get(url, timeout=10):
        captured["url"] = url
        return _FakeReqResp(200, atom_xml)

    with patch.object(arxiv_mod, "global_cache", isolated_query_cache), \
         patch.object(arxiv_mod, "_search_via_arxiv_package", side_effect=RuntimeError("Force HTTP fixture")), \
         patch("requests.get", side_effect=fake_get):
        env = arxiv_mod.search_academic_papers_envelope(
            "vision transformer",
            max_results=25,
            sort_by="lastUpdatedDate",
            categories=["cs.CV"],
            use_cache=True,
        )

    assert env.sources[0].status == "ok"
    assert len(env.items) == 8
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(captured["url"]).query)
    assert qs["max_results"][0] == "25"
    assert qs["sortBy"][0] == "lastUpdatedDate"
    assert "cat:cs.CV" in qs["search_query"][0]
    assert all(p["pdf_url"].startswith("https://arxiv.org/pdf/") and p["pdf_url"].endswith(".pdf") for p in env.items)


def test_arxiv_malformed_atom_xml_returns_clean_error_envelope(isolated_query_cache, monkeypatch):
    monkeypatch.setenv("ARXIV_MIN_INTERVAL_SECONDS", "0")
    monkeypatch.setenv("SEARCH_RETRY_ATTEMPTS", "1")
    arxiv_mod.arxiv_rate_limiter.reset()

    with patch.object(arxiv_mod, "global_cache", isolated_query_cache), \
         patch.object(arxiv_mod, "_search_via_arxiv_package", side_effect=RuntimeError("Force HTTP fixture")), \
         patch("requests.get", return_value=_FakeReqResp(200, "<feed><broken")):
        env = arxiv_mod.search_academic_papers_envelope("transformer", use_cache=True)

    assert env.items == []
    assert env.sources[0].status == "error"
    assert env.degraded is True
    assert "Malformed Atom XML" in env.sources[0].message

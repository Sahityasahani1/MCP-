"""Tests for [P1.6] structured arXiv query builder, rate limiter, and retry/backoff."""

import sys
import urllib.parse
from pathlib import Path
from unittest.mock import patch
import requests

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = PROJECT_ROOT / "mcp_server"
if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

from conftest import load_discovery_fixture
import tools.arxiv_tool as arxiv_mod


def test_structured_boolean_query_builder():
    q = arxiv_mod.build_arxiv_search_query("gnn fraud")
    assert '(all:gnn OR all:"graph neural network")' in q
    assert '(all:fraud OR all:"fraud detection")' in q
    assert " AND " in q

    # Concept groups + category filters
    qc = arxiv_mod.build_arxiv_search_query(
        "",
        concepts=[
            {"term": "vision transformer", "synonyms": ["vit"]},
            {"term": "image classification", "synonyms": []},
        ],
        categories=["cs.CV", "cs.LG"],
    )
    assert '(all:"vision transformer" OR all:vit) AND all:"image classification"' in qc
    assert "(cat:cs.CV OR cat:cs.LG)" in qc


def test_http_fallback_uses_same_query_builder_and_retries_on_429(isolated_query_cache, monkeypatch):
    monkeypatch.setenv("ARXIV_MIN_INTERVAL_SECONDS", "0")
    monkeypatch.setenv("SEARCH_RETRY_ATTEMPTS", "3")
    arxiv_mod.arxiv_rate_limiter.reset()

    atom_xml = load_discovery_fixture("arxiv_atom.xml")
    seen_urls = []
    attempts = {"count": 0}

    class _Resp:
        def __init__(self, status_code, text=""):
            self.status_code = status_code
            self.text = text

        def raise_for_status(self):
            if self.status_code >= 400:
                raise requests.HTTPError(f"HTTP {self.status_code}")

    def fake_get(url, timeout=10):
        seen_urls.append(url)
        attempts["count"] += 1
        if attempts["count"] == 1:
            return _Resp(429, "Rate limit exceeded")
        return _Resp(200, atom_xml)

    with patch.object(arxiv_mod, "global_cache", isolated_query_cache), \
         patch.object(arxiv_mod, "_search_via_arxiv_package", side_effect=RuntimeError("Force HTTP path")), \
         patch("requests.get", side_effect=fake_get), \
         patch("time.sleep", return_value=None):
        env = arxiv_mod.search_academic_papers_envelope("gnn fraud", max_results=5, use_cache=True)

    assert attempts["count"] == 2
    parsed_qs = urllib.parse.parse_qs(urllib.parse.urlparse(seen_urls[0]).query)
    assert '(all:gnn OR all:"graph neural network")' in parsed_qs["search_query"][0]
    assert env.sources[0].status == "ok"
    assert len(env.items) > 0
    assert all(p["pdf_url"].startswith("https://arxiv.org/pdf/") for p in env.items)

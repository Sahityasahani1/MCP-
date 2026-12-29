"""Fixture tests for [P2.1] OpenAlex connector filters, retries, select fields, and OA PDF parsing."""

import io
import json
import sys
import urllib.error
import urllib.parse
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = PROJECT_ROOT / "mcp_server"
if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

from conftest import load_discovery_fixture
import tools.openalex_tool as oa_mod


class _Resp:
    def __init__(self, payload_dict: dict):
        self._bytes = json.dumps(payload_dict).encode("utf-8")

    def read(self):
        return self._bytes

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_openalex_params_filters_retries_and_oa_pdf_flag(isolated_query_cache, monkeypatch):
    monkeypatch.setenv("SEARCH_RETRY_ATTEMPTS", "3")
    monkeypatch.delenv("DEMO_MODE", raising=False)
    oa_works = load_discovery_fixture("openalex_works.json")
    seen_urls = []
    calls = {"n": 0}

    def fake_urlopen(req, timeout=10):
        seen_urls.append(req.full_url)
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, None)
        return _Resp(oa_works)

    with patch.object(oa_mod, "global_cache", isolated_query_cache), \
         patch("urllib.request.urlopen", side_effect=fake_urlopen), \
         patch("time.sleep", return_value=None):
        env = oa_mod.search_openalex_papers_envelope(
            "tabular regression",
            max_results=25,
            date_from="2020-01-01",
            topic_id="T10510",
            use_cache=True,
        )

    assert calls["n"] == 2
    assert env.sources[0].status == "ok"
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(seen_urls[0]).query)
    assert "relevance_score" in qs["select"][0]
    assert "type:article" in qs["filter"][0]
    assert "from_publication_date:2020-01-01" in qs["filter"][0]
    assert "primary_topic.id:T10510" in qs["filter"][0]
    assert qs["per-page"][0] == "25"

    # Paywalled IEEE work (W3210009991) MUST NOT place HTML landing page into pdf_url
    paywalled = next(p for p in env.items if p["id"] == "W3210009991")
    assert paywalled["has_oa_pdf"] is False
    assert paywalled["oa_pdf_available"] is False
    assert paywalled["pdf_url"] == ""
    assert "ieeexplore.ieee.org" in paywalled["landing_url"]

    # Verified OA work keeps canonical PDF URL
    oa_item = next(p for p in env.items if p["id"] == "W3118944111")
    assert oa_item["has_oa_pdf"] is True
    assert oa_item["pdf_url"] == "https://arxiv.org/pdf/2008.08692.pdf"
    assert oa_item["upstream_relevance"] > 0.0


def test_openalex_empty_payload_returns_zero_results(isolated_query_cache):
    oa_empty = load_discovery_fixture("openalex_empty.json")
    with patch.object(oa_mod, "global_cache", isolated_query_cache), \
         patch("urllib.request.urlopen", return_value=_Resp(oa_empty)):
        env = oa_mod.search_openalex_papers_envelope("quantum error correction", use_cache=True)
    assert env.items == []
    assert env.sources[0].status == "zero_results"
    assert env.degraded is False

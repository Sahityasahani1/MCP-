"""Fixture tests for [P2.3] Hugging Face Hub connector filters, metadata, and error envelopes."""

import json
import sys
import urllib.parse
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = PROJECT_ROOT / "mcp_server"
if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

from conftest import load_discovery_fixture
import tools.hf_dataset_tool as hf_mod


class _Resp:
    def __init__(self, payload):
        self._bytes = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._bytes

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_hf_filters_metadata_and_variants(isolated_query_cache, monkeypatch):
    monkeypatch.delenv("DEMO_MODE", raising=False)
    monkeypatch.setenv("HF_TOKEN", "hf_test_secret_token")
    hf_items = load_discovery_fixture("hf_datasets.json")
    seen_urls = []
    seen_auth = []

    def fake_urlopen(req, timeout=10):
        seen_urls.append(req.full_url)
        seen_auth.append(req.headers.get("Authorization"))
        return _Resp(hf_items)

    with patch.object(hf_mod, "global_cache", isolated_query_cache), \
         patch("urllib.request.urlopen", side_effect=fake_urlopen):
        env = hf_mod.find_huggingface_datasets_envelope(
            "fraud detection",
            max_results=20,
            modality="tabular",
            file_format="parquet",
            task_category="tabular-classification",
            query_variants=["financial fraud"],
            use_cache=True,
        )

    assert env.sources[0].status == "ok"
    assert len(env.items) == len(hf_items)
    assert seen_auth[0] == "Bearer hf_test_secret_token"

    qs = urllib.parse.parse_qs(urllib.parse.urlparse(seen_urls[0]).query)
    assert qs["sort"][0] == "downloads"
    assert qs["limit"][0] == "20"
    assert "modality:tabular" in qs["filter"]
    assert "format:parquet" in qs["filter"]
    assert "task_categories:tabular-classification" in qs["filter"]

    sample = env.items[0]
    assert sample["license"] == "mit"
    assert "PARQUET" in sample["formats"]
    assert "tabular-classification" in sample["task_types"]
    assert sample["last_modified"].startswith("2025-")
    assert sample["gated"] is False
    assert 0.5 <= sample["quality_proxy"] <= 1.0


def test_hf_empty_returns_zero_results(isolated_query_cache, monkeypatch):
    monkeypatch.delenv("DEMO_MODE", raising=False)
    with patch.object(hf_mod, "global_cache", isolated_query_cache), \
         patch("urllib.request.urlopen", return_value=_Resp([])):
        env = hf_mod.find_huggingface_datasets_envelope("quantum error correction", use_cache=True)
    assert env.items == []
    assert env.sources[0].status == "zero_results"

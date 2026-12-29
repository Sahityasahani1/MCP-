"""Tests verifying [P1.1] elimination of silent off-topic catalogs & synthetic data."""

import io
import json
import sys
from pathlib import Path
from unittest.mock import patch
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = PROJECT_ROOT / "mcp_server"
if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

from conftest import load_discovery_fixture
import tools.openalex_tool as oa_mod
import tools.kaggle_tool as kag_mod
import tools.hf_dataset_tool as hf_mod


class _FakeURLOpenResp:
    def __init__(self, payload: bytes):
        self._buf = payload

    def read(self):
        return self._buf

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_openalex_empty_or_error_never_returns_benchmark_catalog(isolated_query_cache, monkeypatch):
    monkeypatch.delenv("DEMO_MODE", raising=False)
    empty_bytes = json.dumps(load_discovery_fixture("openalex_empty.json")).encode("utf-8")

    with patch.object(oa_mod, "global_cache", isolated_query_cache):
        # 1. Mock empty API payload -> zero_results, NOT GNN fraud catalog
        with patch("urllib.request.urlopen", return_value=_FakeURLOpenResp(empty_bytes)):
            env_empty = oa_mod.search_openalex_papers_envelope("quantum error correction", use_cache=True)
        assert env_empty.items == []
        assert env_empty.sources[0].status == "zero_results"
        assert env_empty.degraded is False

        # 2. Mock upstream exception -> error status, empty list, NOT cached in live namespace
        with patch("urllib.request.urlopen", side_effect=RuntimeError("HTTP 429 rate limit")):
            env_err = oa_mod.search_openalex_papers_envelope("quantum computing", use_cache=True)
        assert env_err.items == []
        assert env_err.sources[0].status == "error"
        assert env_err.degraded is True
        assert isolated_query_cache.get("openalex_search", {"query": "quantum computing", "max_results": 5, "sort_by": "relevance"}, namespace="live") is None


def test_kaggle_no_credentials_never_returns_catalog_or_synthetic_csv(tmp_path, isolated_query_cache, monkeypatch):
    monkeypatch.delenv("DEMO_MODE", raising=False)
    monkeypatch.setattr(kag_mod, "_has_kaggle_credentials", lambda: False)

    with patch.object(kag_mod, "global_cache", isolated_query_cache):
        env = kag_mod.find_kaggle_datasets_envelope("fraud detection", use_cache=True)
        assert env.items == []
        assert env.sources[0].status == "skipped"

        with pytest.raises(RuntimeError, match="credentials are not configured"):
            kag_mod.download_kaggle_dataset("mlg-ulb/creditcardfraud", target_dir=str(tmp_path))
        assert not (tmp_path / "mlg-ulb_creditcardfraud" / "dataset.csv").exists()


def test_hf_error_or_empty_never_synthesizes_csv_by_default(tmp_path, isolated_query_cache, monkeypatch):
    monkeypatch.delenv("DEMO_MODE", raising=False)

    with patch.object(hf_mod, "global_cache", isolated_query_cache):
        with patch("urllib.request.urlopen", return_value=_FakeURLOpenResp(b"[]")):
            env_empty = hf_mod.find_huggingface_datasets_envelope("quantum error correction", use_cache=True)
        assert env_empty.items == []
        assert env_empty.sources[0].status == "zero_results"

        with patch("urllib.request.urlopen", side_effect=RuntimeError("HF API 503")):
            env_err = hf_mod.find_huggingface_datasets_envelope("fraud detection", use_cache=True)
        assert env_err.items == []
        assert env_err.sources[0].status == "error"
        assert env_err.degraded is True

        with patch("urllib.request.urlopen", side_effect=RuntimeError("Parquet endpoint down")):
            with pytest.raises(RuntimeError, match="download unavailable"):
                hf_mod.download_huggingface_dataset("mstz/heart-failure", target_dir=str(tmp_path))
        assert not (tmp_path / "mstz_heart-failure" / "dataset.csv").exists()


def test_explicit_demo_mode_marks_fallback_and_uses_fallback_cache_only(tmp_path, isolated_query_cache, monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setattr(kag_mod, "_has_kaggle_credentials", lambda: False)

    with patch.object(oa_mod, "global_cache", isolated_query_cache), \
         patch.object(kag_mod, "global_cache", isolated_query_cache):
        with patch("urllib.request.urlopen", side_effect=RuntimeError("Offline")):
            oa_env = oa_mod.search_openalex_papers_envelope("graph neural network fraud", use_cache=True)
        assert len(oa_env.items) > 0
        assert oa_env.degraded is True
        assert all(p.get("is_fallback") is True for p in oa_env.items)
        # Must NOT leak into live cache
        assert isolated_query_cache.get(
            "openalex_search",
            {"query": "graph neural network fraud", "max_results": 5, "sort_by": "relevance"},
            namespace="live",
        ) is None

        kag_env = kag_mod.find_kaggle_datasets_envelope("fraud", use_cache=True)
        assert len(kag_env.items) > 0
        assert all(d.get("is_mock_demo") and d.get("is_fallback") for d in kag_env.items)
        assert isolated_query_cache.get(
            "kaggle_search",
            {"query": "fraud", "max_results": 5, "min_usability_score": 0.7, "max_size_mb": 250},
            namespace="live",
        ) is None

        dl = kag_mod.download_kaggle_dataset("mlg-ulb/creditcardfraud", target_dir=str(tmp_path))
        assert dl["is_synthetic"] is True
        assert dl["is_mock_generated"] is True

"""Tests verifying [P1.2] cache namespace isolation, query normalization, and TTLs."""

import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = PROJECT_ROOT / "mcp_server"
if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

from tools.cache import QueryCache, normalize_query_text


def test_query_normalization_equivalence(tmp_path):
    cache = QueryCache(db_path=tmp_path / "norm.db")
    try:
        assert normalize_query_text("  FRAUD   Detection!!  ") == "fraud detection"
        k1 = cache.generate_key("arxiv_search", {"query": "  GNN  Fraud!! ", "max_results": 5})
        k2 = cache.generate_key("arxiv_search", {"max_results": 5, "query": "gnn fraud"})
        assert k1 == k2

        cache.set("arxiv_search", {"query": "  GNN Fraud!! ", "max_results": 5}, [{"id": "1"}])
        hit = cache.get("arxiv_search", {"max_results": 5, "query": "gnn fraud"})
        assert hit == [{"id": "1"}]
    finally:
        cache.close()


def test_fallback_never_poisons_live_cache(tmp_path):
    cache = QueryCache(db_path=tmp_path / "ns.db")
    try:
        params = {"query": "credit fraud", "max_results": 5}
        # Writing fallback/degraded MUST stay inside fallback namespace only
        cache.set_for_status("openalex_search", params, [{"id": "DEMO_1", "is_fallback": True}], source_status="degraded")

        # Live cache lookup MUST remain a clean miss
        assert cache.get("openalex_search", params, namespace="live") is None

        # Fallback lookup succeeds with explicit metadata
        val, meta = cache.get_with_meta("openalex_search", params, namespace="fallback")
        assert val == [{"id": "DEMO_1", "is_fallback": True}]
        assert meta["namespace"] == "fallback"
        assert meta["source_status"] == "degraded"
    finally:
        cache.close()


def test_error_never_cached_and_zero_result_uses_short_ttl(tmp_path, monkeypatch):
    monkeypatch.setenv("ERROR_CACHE_TTL", "0")
    monkeypatch.setenv("ZERO_RESULT_CACHE_TTL", "60")
    cache = QueryCache(db_path=tmp_path / "ttl.db")
    try:
        params = {"query": "quantum error correction"}
        stored_err = cache.set_for_status("openalex_search", params, [], source_status="error")
        assert stored_err is False
        assert cache.get("openalex_search", params, namespace="error") is None

        stored_zero = cache.set_for_status("openalex_search", params, [], source_status="zero_results")
        assert stored_zero is True
        z_val, z_meta = cache.get_with_meta("openalex_search", params, namespace="zero_result")
        assert z_val == []
        assert z_meta["source_status"] == "zero_results"
        assert z_meta["expires_at"] - z_meta["created_at"] <= 61.0
        assert cache.get("openalex_search", params, namespace="live") is None
    finally:
        cache.close()


def test_cache_invalidation_and_expiration(tmp_path):
    cache = QueryCache(db_path=tmp_path / "inv.db")
    try:
        cache.set("arxiv_search", {"query": "vit"}, [{"id": "1"}], ttl_seconds=60, namespace="live")
        cache.set("arxiv_search", {"query": "gnn"}, [{"id": "2"}], ttl_seconds=1, namespace="live")
        deleted = cache.invalidate(tool_name="arxiv_search", params={"query": "vit"}, namespace="live")
        assert deleted == 1
        assert cache.get("arxiv_search", {"query": "vit"}, namespace="live") is None
        assert cache.get("arxiv_search", {"query": "gnn"}, namespace="live") == [{"id": "2"}]
        time.sleep(1.1)
        assert cache.get("arxiv_search", {"query": "gnn"}, namespace="live") is None
    finally:
        cache.close()

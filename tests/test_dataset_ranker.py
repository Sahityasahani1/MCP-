"""Unit tests for [P3.5] dataset fusion, anti-substring matching, and multi-factor ranking."""

import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = PROJECT_ROOT / "mcp_server"
if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

from conftest import load_discovery_fixture
from tools.dataset_ranker import dedupe_datasets, rank_datasets
from tools.hf_dataset_tool import _parse_hf_item
from tools.query_planner import build_deterministic_query_plan


def test_house_price_never_matches_warehouse_and_task_match_wins():
    hf_raw = load_discovery_fixture("hf_datasets.json")
    candidates = [d for d in (_parse_hf_item(item) for item in hf_raw) if d]
    candidates.append({
        "dataset_id": "camnugent/california-housing-prices",
        "title": "California Housing Prices",
        "size_mb": 1.4,
        "usability_score": 0.94,
        "download_count": 290000,
        "tags": ["housing", "regression", "tabular"],
        "formats": ["CSV"],
        "task_types": ["regression", "tabular"],
        "source": "Kaggle",
    })

    plan = build_deterministic_query_plan("Find regression dataset for house price prediction")
    ranked = rank_datasets(plan, candidates, top_k=5)

    top3_ids = [d["dataset_id"] for d in ranked[:3]]
    assert "gvlassis/california-housing" in top3_ids or "camnugent/california-housing-prices" in top3_ids
    warehouse_idx = next((i for i, d in enumerate(ranked) if d["dataset_id"] == "retail/warehouse-inventory-logistics"), 99)
    assert warehouse_idx >= 2
    assert ranked[0]["relevance_score"] > ranked[warehouse_idx]["relevance_score"] if warehouse_idx < len(ranked) else True
    assert all("topic=" in " ".join(d["ranking_reasons"]) for d in ranked)


def test_cross_source_dedupe_collapses_identical_slugs():
    cands = [
        {"dataset_id": "mstz/heart-failure", "title": "Heart Failure", "source": "Hugging Face", "download_count": 1000, "formats": ["PARQUET"]},
        {"dataset_id": "mstz/heart-failure", "title": "Heart Failure", "source": "OpenML Mirror", "download_count": 500, "formats": ["CSV"]},
    ]
    deduped = dedupe_datasets(cands)
    assert len(deduped) == 1
    assert set(deduped[0]["provenance"]) == {"Hugging Face", "OpenML Mirror"}
    assert set(deduped[0]["formats"]) == {"PARQUET", "CSV"}

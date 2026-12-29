"""Mocked Kaggle API tests for [P2.4] filters, votes, file inspection, and missing credentials."""

import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = PROJECT_ROOT / "mcp_server"
if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

from conftest import load_discovery_fixture
import tools.kaggle_tool as kag_mod


def test_kaggle_missing_creds_returns_skipped_no_catalog(isolated_query_cache, monkeypatch):
    monkeypatch.delenv("DEMO_MODE", raising=False)
    monkeypatch.setattr(kag_mod, "_has_kaggle_credentials", lambda: False)

    with patch.object(kag_mod, "global_cache", isolated_query_cache):
        env = kag_mod.find_kaggle_datasets_envelope("fraud detection", use_cache=True)

    assert env.items == []
    assert env.sources[0].status == "skipped"


def test_kaggle_mocked_api_honors_filters_votes_and_file_list(isolated_query_cache, monkeypatch):
    monkeypatch.delenv("DEMO_MODE", raising=False)
    monkeypatch.setattr(kag_mod, "_has_kaggle_credentials", lambda: True)

    kag_raw = load_discovery_fixture("kaggle_datasets.json")
    kag_files = load_discovery_fixture("kaggle_files.json")

    fake_ds_objs = [
        SimpleNamespace(**item) for item in kag_raw
    ] + [
        # Too low usability -> MUST be filtered out
        SimpleNamespace(
            ref="low/quality-ds",
            title="Low Quality",
            totalBytes=1024,
            usabilityRating=0.30,
            downloadCount=50,
            voteCount=1,
            licenseName="MIT",
            tags=[],
            lastUpdated="2024-01-01",
        ),
        # Exceeds max_size_mb=100 -> MUST be filtered out
        SimpleNamespace(
            ref="huge/oversized-ds",
            title="Oversized Dataset",
            totalBytes=400 * 1024 * 1024,
            usabilityRating=0.95,
            downloadCount=1000,
            voteCount=99,
            licenseName="MIT",
            tags=[],
            lastUpdated="2024-01-01",
        ),
    ]

    class _FakeKaggleApi:
        def authenticate(self):
            return None

        def dataset_list(self, search="", sort_by="votes", page=1, max_size=None):
            return fake_ds_objs

        def dataset_list_files(self, dataset_id):
            names = [f["name"] for f in kag_files.get(dataset_id, [{"name": "data.csv"}])]
            return SimpleNamespace(files=[SimpleNamespace(name=n) for n in names])

    fake_mod = types.ModuleType("kaggle.api.kaggle_api_extended")
    fake_mod.KaggleApi = _FakeKaggleApi
    fake_pkg = types.ModuleType("kaggle")
    fake_api_pkg = types.ModuleType("kaggle.api")

    with patch.object(kag_mod, "global_cache", isolated_query_cache), \
         patch.dict(sys.modules, {
             "kaggle": fake_pkg,
             "kaggle.api": fake_api_pkg,
             "kaggle.api.kaggle_api_extended": fake_mod,
         }):
        env = kag_mod.find_kaggle_datasets_envelope(
            "fraud churn",
            max_results=10,
            min_usability_score=0.70,
            max_size_mb=100,
            include_files=True,
            use_cache=True,
        )
        insp = kag_mod.inspect_dataset("mlg-ulb/creditcardfraud")

    assert env.sources[0].status == "ok"
    ids = {d["dataset_id"] for d in env.items}
    assert "mlg-ulb/creditcardfraud" in ids
    assert "low/quality-ds" not in ids
    assert "huge/oversized-ds" not in ids
    cc = next(d for d in env.items if d["dataset_id"] == "mlg-ulb/creditcardfraud")
    assert cc["votes"] == 11200
    assert "CSV" in cc["formats"]
    assert insp["status"] == "available"
    assert "creditcard.csv" in insp["files"]

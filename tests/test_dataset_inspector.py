"""Tests for [P2.5] unified dataset_inspector service."""

import json
import sys
from pathlib import Path
from unittest.mock import patch
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = PROJECT_ROOT / "mcp_server"
if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

from tools.dataset_inspector import inspect_dataset_unified
import tools.dataset_inspector as insp_mod


def test_local_csv_and_parquet_inspection_with_schema_and_balance(tmp_path):
    csv_path = tmp_path / "sample_fraud.csv"
    df = pd.DataFrame({
        "user_id": [f"u{i}" for i in range(10)],
        "amount": [10.0, 20.0, None, 40.0, 50.0, 10.0, 70.0, 80.0, 90.0, 100.0],
        "is_fraud": [0, 0, 0, 0, 0, 0, 0, 0, 1, 1],
    })
    df.to_csv(csv_path, index=False)

    res = inspect_dataset_unified("local/sample_fraud", raw_dir=str(tmp_path), preview_limit=3, use_cache=False)
    assert res["status"] == "ok"
    assert res["formats"] == ["CSV"]
    assert res["cols"] == 3
    assert len(res["preview_rows"]) == 3
    assert res["missing_ratio"] > 0.0
    assert "classification" in res["task_types"]
    assert res["target_candidates"][0] == "is_fraud"
    assert res["class_balance_ratio"] == 0.25

    pq_path = tmp_path / "housing_reg.parquet"
    pd.DataFrame({
        "sq_ft": list(range(500, 1500, 50)),
        "median_house_value": [float(x * 200) for x in range(20)],
    }).to_parquet(pq_path, index=False)
    pq_res = inspect_dataset_unified("local/housing_reg", raw_dir=str(tmp_path), use_cache=False)
    assert pq_res["formats"] == ["PARQUET"]
    assert "regression" in pq_res["task_types"]
    assert pq_res["target_candidates"][0] == "median_house_value"


def test_hf_preview_inspection_and_caching(isolated_query_cache):
    payload = {
        "features": [
            {"name": "age", "type": {"dtype": "int64"}},
            {"name": "DEATH_EVENT", "type": {"dtype": "int64"}},
        ],
        "rows": [
            {"row_idx": 0, "row": {"age": 75, "DEATH_EVENT": 1}},
            {"row_idx": 1, "row": {"age": 55, "DEATH_EVENT": 0}},
            {"row_idx": 2, "row": {"age": 65, "DEATH_EVENT": 0}},
        ],
    }

    class _Resp:
        def read(self):
            return json.dumps(payload).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    calls = {"n": 0}

    def fake_urlopen(req, timeout=10):
        calls["n"] += 1
        return _Resp()

    with patch.object(insp_mod, "global_cache", isolated_query_cache), \
         patch("urllib.request.urlopen", side_effect=fake_urlopen):
        r1 = inspect_dataset_unified("mstz/heart-failure", source="Hugging Face", use_cache=True)
        r2 = inspect_dataset_unified("mstz/heart-failure", source="Hugging Face", use_cache=True)

    assert r1["status"] == "ok"
    assert calls["n"] == 1
    assert r2["cached"] is True
    assert r1["cols"] == 2
    assert r1["target_candidates"][0] == "DEATH_EVENT"


def test_missing_local_file_and_traversal_graceful(tmp_path):
    res = inspect_dataset_unified("local/does_not_exist", raw_dir=str(tmp_path), use_cache=False)
    assert res["status"] == "error"
    try:
        inspect_dataset_unified("local/../../etc/passwd", raw_dir=str(tmp_path), use_cache=False)
        assert False, "Expected ValueError on path traversal"
    except ValueError:
        pass

"""Tests for [P3.1] deterministic QueryPlanner and [P3.2] optional cached LLM planner."""

import json
import sys
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = PROJECT_ROOT / "mcp_server"
if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

from conftest import load_discovery_fixture
from tools.query_planner import build_deterministic_query_plan, plan_query
import tools.query_planner as qp_mod


def test_deterministic_planner_across_15_plus_queries():
    golden = load_discovery_fixture("golden_queries.json")["queries"]
    assert len(golden) >= 15

    plans = {q["id"]: build_deterministic_query_plan(q["query"]) for q in golden[:25]}
    assert plans["GQ-001"].intent == "papers"
    assert "cs.LG" in plans["GQ-001"].categories
    assert len(plans["GQ-001"].query_variants) >= 1
    assert plans["GQ-003"].intent == "both"
    assert plans["GQ-009"].task_type == "regression"
    assert plans["GQ-009"].modality == "tabular"
    assert plans["GQ-011"].expanded_query == "telecom customer churn"
    assert plans["GQ-014"].modality == "vision"
    assert "cs.CV" in plans["GQ-014"].categories
    assert plans["GQ-020"].task_type == "time_series"

    p_cons = build_deterministic_query_plan("High citation papers after 2023 under 100 MB with open access PDF on fraud")
    assert p_cons.date_from == "2023-01-01"
    assert p_cons.constraints["max_size_mb"] == 100
    assert p_cons.constraints["require_oa_pdf"] is True
    assert p_cons.constraints["sort_by"] == "cited_by_count"

    p_meta = build_deterministic_query_plan("How does AMRA work?")
    assert p_meta.intent == "meta"


def test_optional_llm_planner_gate_cache_and_fallback(isolated_query_cache, monkeypatch):
    # 1. Disabled by default -> llm_caller MUST NOT be invoked
    monkeypatch.delenv("ENABLE_LLM_QUERY_PLANNER", raising=False)
    calls = {"n": 0}

    def fake_llm(prompt: str) -> str:
        calls["n"] += 1
        return json.dumps({
            "intent": "papers",
            "query_variants": ["graph neural networks fraud", "camouflaged fraud detection"],
            "categories": ["cs.LG"],
        })

    plan_query("GNN papers for fraud", llm_caller=fake_llm, model_name="mock")
    assert calls["n"] == 0

    # 2. Enabled -> invokes LLM once, validates schema, caches hit on second call
    monkeypatch.setenv("ENABLE_LLM_QUERY_PLANNER", "true")
    with patch.object(qp_mod, "global_cache", isolated_query_cache):
        p1 = plan_query("GNN papers for fraud", llm_caller=fake_llm, model_name="mock", use_cache=True)
        p2 = plan_query("  gnn PAPERS for Fraud!! ", llm_caller=fake_llm, model_name="mock", use_cache=True)
    assert calls["n"] == 1
    assert p1.query_variants == p2.query_variants

    # 3. Malformed LLM output -> safe deterministic fallback
    def bad_llm(prompt: str) -> str:
        return "NOT VALID JSON AT ALL"

    p_bad = plan_query("customer churn dataset", llm_caller=bad_llm, model_name="mock", use_cache=False)
    assert p_bad.intent == "datasets"
    assert p_bad.task_type == "classification"

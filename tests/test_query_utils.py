"""Unit tests for [P1.3] deduped query normalization and acronym expansion."""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = PROJECT_ROOT / "mcp_server"
if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

from tools.query_utils import (
    extract_search_keywords,
    expand_search_query,
    build_canonical_query_pair,
)


def test_no_duplicate_terms_in_churn_and_fraud_expansion():
    assert expand_search_query("customer churn") == "customer churn"
    assert expand_search_query("Customer Churn prediction") == "customer churn prediction"
    assert expand_search_query("fraud detection") == "fraud detection"
    assert expand_search_query("financial fraud detection") == "financial fraud detection"
    assert expand_search_query("FRAUD fraud GNN!!") == "fraud detection graph neural network"


def test_acronym_expansion_preserves_meaningful_terms():
    expanded = expand_search_query("sota gnn models for fraud")
    assert "state of the art" in expanded
    assert "graph neural network" in expanded
    assert "fraud detection" in expanded
    tokens = expanded.split()
    assert len(tokens) == len(set(tokens))


def test_short_domain_acronyms_preserved_and_stopwords_stripped():
    clean, expanded = build_canonical_query_pair("Find recent papers on RL and CV benchmarks!")
    assert "rl" in clean.split()
    assert "cv" in clean.split()
    assert "reinforcement learning" in expanded
    assert "computer vision" in expanded


def test_empty_and_stopword_only_input_returns_empty():
    assert extract_search_keywords("") == ""
    assert extract_search_keywords("   !!!   ") == ""
    assert extract_search_keywords("Can you find me recent benchmark papers please?") == ""
    assert build_canonical_query_pair("search for dataset papers") == ("", "")

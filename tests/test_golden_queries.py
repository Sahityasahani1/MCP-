"""Schema & coverage validation tests for [P0.3] golden_queries.json."""

from conftest import load_discovery_fixture


def test_golden_queries_schema_and_coverage():
    data = load_discovery_fixture("golden_queries.json")
    queries = data.get("queries", [])
    assert len(queries) >= 50, f"Expected >=50 queries, found {len(queries)}"

    domains = {q["domain"] for q in queries}
    assert len(domains) >= 10, f"Expected >=10 domains, found {domains}"

    negatives = [q for q in queries if q.get("expect_zero_results")]
    assert len(negatives) >= 5, "Expected >=5 negative/zero-result queries"

    ambiguous_or_meta = [q for q in queries if q["domain"] == "ambiguous_or_meta"]
    assert len(ambiguous_or_meta) >= 5, "Expected >=5 ambiguous/meta queries"

    required_keys = {
        "id",
        "query",
        "domain",
        "intent",
        "expect_zero_results",
        "expected_paper_ids",
        "expected_dois",
        "expected_dataset_ids",
        "acceptable_sources",
        "require_oa_pdf",
        "disallowed_fallback_ids",
        "notes",
    }
    seen_ids = set()
    for q in queries:
        assert required_keys.issubset(q.keys()), f"Missing keys in {q.get('id')}"
        assert q["id"] not in seen_ids, f"Duplicate query id {q['id']}"
        seen_ids.add(q["id"])
        assert q["intent"] in {"papers", "datasets", "both", "meta", "zero_result"}

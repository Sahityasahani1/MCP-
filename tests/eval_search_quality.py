"""Offline Search Quality Evaluation Runner & CI Gate [P0.4].

Evaluates AMRA's paper & dataset retrieval pipeline offline against
tests/fixtures/discovery/golden_queries.json using recorded API fixtures
and a temporary isolated cache DB (zero live network requests, zero mutation
to data/cache/mcp_query_cache.db).

Metrics computed:
- recall_at_10: Mean Recall@10 over expected paper queries
- ndcg_at_10: Mean nDCG@10 over expected paper queries
- mrr: Mean Reciprocal Rank over expected paper queries
- top3_dataset_relevance_hit: Fraction of dataset queries hitting expected dataset in top 3
- oa_pdf_availability: Fraction of require_oa_pdf queries returning verified OA PDF URLs
- duplicate_rate: Cross-source duplicate rate in merged paper results
- degraded_fallback_rate: Fraction of normal queries tainted by silent off-topic/demo fallbacks
- zero_result_accuracy: Fraction of negative/out-of-scope queries returning 0 results without disallowed fallbacks
- routing_accuracy: Accuracy of meta vs. search routing decisions
"""

from __future__ import annotations

import argparse
import io
import json
import math
import re
import sys
import tempfile
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = PROJECT_ROOT / "mcp_server"
BACKEND_DIR = PROJECT_ROOT / "backend"
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "discovery"

for p in (str(MCP_DIR), str(BACKEND_DIR), str(PROJECT_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from tools.cache import QueryCache
import tools.cache as cache_mod
import tools.arxiv_tool as arxiv_mod
import tools.openalex_tool as oa_mod
import tools.hf_dataset_tool as hf_mod
import tools.kaggle_tool as kaggle_mod


def _load_fixture(name: str) -> Any:
    path = FIXTURES_DIR / name
    if path.suffix == ".json":
        return json.loads(path.read_text(encoding="utf-8"))
    return path.read_text(encoding="utf-8")


def _norm_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (title or "").lower())[:48]


def _covered_expected_ids(paper: Dict[str, Any], expected_ids: List[str], expected_dois: List[str]) -> List[str]:
    pid = re.sub(r"v\d+$", "", str(paper.get("id", "") or ""))
    arxiv_id = re.sub(r"v\d+$", "", str(paper.get("arxiv_id", "") or ""))
    doi = str(paper.get("doi", "") or "")
    matched: List[str] = []
    for exp in expected_ids:
        clean_exp = re.sub(r"v\d+$", "", exp)
        if clean_exp and (clean_exp == pid or clean_exp == arxiv_id):
            matched.append(clean_exp)
    if doi and doi in expected_dois:
        matched.append(doi)
    return matched


def _paper_matches_expected(paper: Dict[str, Any], expected_ids: List[str], expected_dois: List[str]) -> bool:
    return bool(_covered_expected_ids(paper, expected_ids, expected_dois))


class _FakeHTTPResponse:
    def __init__(self, payload_bytes: bytes, status_code: int = 200):
        self._buf = payload_bytes
        self.status_code = status_code
        self.text = payload_bytes.decode("utf-8", errors="replace")

    def read(self) -> bytes:
        return self._buf

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _filter_arxiv_xml(atom_xml: str, query_text: str) -> bytes:
    root = ET.fromstring(atom_xml)
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    # Strip arXiv cat: filters and Boolean operators while keeping ti:/abs:/all: search terms intact
    cleaned_expr = re.sub(r"\bcat:[^\s()]+", " ", query_text)
    cleaned_expr = re.sub(r"\b(?:ti|abs|all|au):", " ", cleaned_expr)
    cleaned_expr = re.sub(r"\b(?:AND|OR|NOT)\b", " ", cleaned_expr)
    q_tokens = {t for t in re.findall(r"[a-z0-9]+", cleaned_expr.lower()) if len(t) > 2}
    out_root = ET.Element("{http://www.w3.org/2005/Atom}feed")
    for entry in root.findall("atom:entry", ns):
        txt = (
            (entry.findtext("atom:title", default="", namespaces=ns) or "")
            + " "
            + (entry.findtext("atom:summary", default="", namespaces=ns) or "")
        ).lower()
        if any(tok in txt for tok in q_tokens):
            out_root.append(entry)
    return ET.tostring(out_root, encoding="utf-8", xml_declaration=True)


def _filter_openalex_json(oa_data: Dict[str, Any], query_text: str) -> bytes:
    q_tokens = {t for t in re.findall(r"[a-z0-9]+", query_text.lower()) if len(t) > 2}
    matched = []
    for w in oa_data.get("results", []):
        inv = " ".join((w.get("abstract_inverted_index") or {}).keys())
        concepts = " ".join(c.get("display_name", "") for c in (w.get("concepts") or []))
        corpus = f"{w.get('title', '')} {inv} {concepts}".lower()
        if any(tok in corpus for tok in q_tokens):
            matched.append(w)
    return json.dumps({"meta": {"count": len(matched)}, "results": matched}).encode("utf-8")


def _filter_hf_json(hf_items: List[Dict[str, Any]], query_text: str) -> bytes:
    q_tokens = {t for t in re.findall(r"[a-z0-9]+", query_text.lower()) if len(t) > 2}
    matched = []
    for item in hf_items:
        corpus = f"{item.get('id', '')} {' '.join(item.get('tags') or [])}".lower()
        if any(tok in corpus for tok in q_tokens):
            matched.append(item)
    return json.dumps(matched).encode("utf-8")


def _filter_uci_json(uci_items: List[Dict[str, Any]], query_text: str) -> bytes:
    q_tokens = {t for t in re.findall(r"[a-z0-9]+", query_text.lower()) if len(t) > 2}
    matched = []
    for item in uci_items:
        corpus = f"{item.get('name', '')} {item.get('slug', '')} {item.get('task', '')} {item.get('area', '')}".lower()
        if any(tok in corpus for tok in q_tokens):
            matched.append(item)
    return json.dumps(matched).encode("utf-8")


def _filter_datagov_json(dg_data: Dict[str, Any], query_text: str) -> bytes:
    q_tokens = {t for t in re.findall(r"[a-z0-9]+", query_text.lower()) if len(t) > 2}
    matched = []
    for item in dg_data.get("result", {}).get("results", []):
        tags = " ".join(t.get("name", "") if isinstance(t, dict) else str(t) for t in (item.get("tags") or []))
        corpus = f"{item.get('id', '')} {item.get('title', '')} {tags}".lower()
        if any(tok in corpus for tok in q_tokens):
            matched.append(item)
    return json.dumps({"result": {"results": matched}}).encode("utf-8")


def _build_fake_kaggle_api(kaggle_items: List[Dict[str, Any]], kaggle_files: Dict[str, Any]):
    class _Obj:
        def __init__(self, d):
            for k, v in d.items():
                setattr(self, k, v)
            self.size = f"{round(float(d.get('totalBytes', 0)) / (1024 * 1024), 2)}MB"

    class _FakeKaggleApi:
        def authenticate(self):
            return None

        def dataset_list(self, search="", page=1, **kwargs):
            q_toks = {t for t in re.findall(r"[a-z0-9]+", str(search).lower()) if len(t) > 2}
            out = []
            for item in kaggle_items:
                corpus = f"{item.get('ref', '')} {item.get('title', '')} {' '.join(item.get('tags') or [])}".lower()
                if not q_toks or any(t in corpus for t in q_toks):
                    out.append(_Obj(item))
            return out

        def dataset_list_files(self, dataset_id):
            files = kaggle_files.get(dataset_id, [])
            return [_Obj({"name": f}) for f in files]

    return _FakeKaggleApi


def _mock_offline_transport():
    arxiv_xml = _load_fixture("arxiv_atom.xml")
    oa_data = _load_fixture("openalex_works.json")
    hf_items = _load_fixture("hf_datasets.json")
    openml_data = _load_fixture("openml_datasets.json")
    uci_data = _load_fixture("uci_datasets.json")
    zenodo_data = _load_fixture("zenodo_records.json")
    datagov_data = _load_fixture("datagov_datasets.json")

    def fake_urlopen(req, *args, **kwargs):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        host = (parsed.hostname or "").lower()

        if "arxiv.org" in host:
            q = " ".join(qs.get("search_query", [""]))
            return _FakeHTTPResponse(_filter_arxiv_xml(arxiv_xml, q))
        if "openalex.org" in host:
            q = " ".join(qs.get("search", [""]))
            return _FakeHTTPResponse(_filter_openalex_json(oa_data, q))
        if "huggingface.co" in host:
            q = " ".join(qs.get("search", [""]))
            if not q and qs.get("task_categories"):
                q = " ".join(qs.get("task_categories", [""]))
            return _FakeHTTPResponse(_filter_hf_json(hf_items, q))
        if "openml.org" in host:
            return _FakeHTTPResponse(json.dumps(openml_data).encode("utf-8"))
        if "uci.edu" in host:
            q = " ".join(qs.get("search", [""]))
            return _FakeHTTPResponse(_filter_uci_json(uci_data, q))
        if "zenodo.org" in host:
            return _FakeHTTPResponse(json.dumps(zenodo_data).encode("utf-8"))
        if "data.gov" in host:
            q = " ".join(qs.get("q", [""]))
            return _FakeHTTPResponse(_filter_datagov_json(datagov_data, q))
        raise RuntimeError(f"Offline eval blocked unexpected URL: {url}")

    def fake_requests_get(url, *args, **kwargs):
        return fake_urlopen(url)

    return fake_urlopen, fake_requests_get


def _compute_ndcg_at_k(relevances: List[int], total_relevant: int, k: int = 10) -> float:
    if total_relevant <= 0:
        return 1.0
    dcg = sum((rel / math.log2(idx + 2)) for idx, rel in enumerate(relevances[:k]) if rel > 0)
    ideal_hits = min(total_relevant, k)
    idcg = sum((1.0 / math.log2(idx + 2)) for idx in range(ideal_hits))
    return (dcg / idcg) if idcg > 0 else 0.0


def run_evaluation(save_baseline_path: Optional[Path] = None) -> Dict[str, Any]:
    golden = _load_fixture("golden_queries.json")["queries"]
    fake_urlopen, fake_requests_get = _mock_offline_transport()

    from app.agent.orchestrator import _extract_search_keywords, _expand_search_query

    # Use temporary isolated cache DB cleanly
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        iso_cache = QueryCache(db_path=Path(tmpdir) / "eval_cache.db")
        try:
            return _run_evaluation_with_cache(
                golden, iso_cache, fake_urlopen, fake_requests_get,
                _extract_search_keywords, _expand_search_query, save_baseline_path,
            )
        finally:
            conn = getattr(iso_cache._local, "conn", None)
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
                iso_cache._local.conn = None


def _run_evaluation_with_cache(
    golden, iso_cache, fake_urlopen, fake_requests_get,
    _extract_search_keywords, _expand_search_query, save_baseline_path,
) -> Dict[str, Any]:
        kaggle_items = _load_fixture("kaggle_datasets.json")
        kaggle_files = _load_fixture("kaggle_files.json")
        fake_kaggle_cls = _build_fake_kaggle_api(kaggle_items, kaggle_files)
        fake_kaggle_mod = type(sys)("kaggle.api.kaggle_api_extended")
        fake_kaggle_mod.KaggleApi = fake_kaggle_cls
        fake_kaggle_pkg = type(sys)("kaggle.api")
        fake_kaggle_pkg.kaggle_api_extended = fake_kaggle_mod
        fake_kaggle_root = type(sys)("kaggle")
        fake_kaggle_root.api = fake_kaggle_pkg

        with patch.object(cache_mod, "global_cache", iso_cache), \
             patch.object(arxiv_mod, "global_cache", iso_cache), \
             patch.object(oa_mod, "global_cache", iso_cache), \
             patch.object(hf_mod, "global_cache", iso_cache), \
             patch.object(kaggle_mod, "global_cache", iso_cache), \
             patch.object(kaggle_mod, "_has_kaggle_credentials", return_value=True), \
             patch.dict("os.environ", {"ENABLE_DATAGOV_CONNECTOR": "true", "DEMO_MODE": "false"}), \
             patch.dict(sys.modules, {"kaggle": fake_kaggle_root, "kaggle.api": fake_kaggle_pkg, "kaggle.api.kaggle_api_extended": fake_kaggle_mod}), \
             patch("urllib.request.urlopen", side_effect=fake_urlopen), \
             patch("requests.get", side_effect=fake_requests_get), \
             patch.object(arxiv_mod, "_search_via_arxiv_package", side_effect=RuntimeError("Force HTTP atom fixture")):

            # Try DiscoveryService if implemented (Phase 3+), otherwise invoke legacy pipeline path cleanly
            discovery_svc = None
            try:
                from services.discovery_service import DiscoveryService
                discovery_svc = DiscoveryService()
            except Exception:
                discovery_svc = None

            paper_recalls: List[float] = []
            paper_ndcgs: List[float] = []
            paper_mrrs: List[float] = []
            oa_pdf_checks: List[float] = []
            duplicate_rates: List[float] = []
            dataset_top3_hits: List[float] = []
            fallback_violations = 0
            fallback_opportunities = 0
            zero_result_correct = 0
            zero_result_total = 0
            routing_correct = 0
            routing_total = 0
            duplicate_expansion_count = 0
            per_query_failures: List[Dict[str, Any]] = []

            for item in golden:
                query = item["query"]
                intent_exp = item["intent"]
                msg_lower = query.lower()

                if discovery_svc is not None and hasattr(discovery_svc, "plan_and_search"):
                    plan_and_res = discovery_svc.plan_and_search(query, max_results=10, use_cache=True)
                    routed_intent = plan_and_res.get("intent", "both")
                    papers = plan_and_res.get("papers", [])
                    datasets = plan_and_res.get("datasets", [])
                    clean_q = plan_and_res.get("clean_query", query)
                    expanded_q = plan_and_res.get("expanded_query", query)
                else:
                    is_meta = any(
                        q in msg_lower for q in [
                            "how does", "how it works", "how it fetch", "what tech", "architecture",
                            "explain", "what are the gap", "sample input", "durability", "challenge this",
                            "who are you", "what can you do", "help me understand",
                        ]
                    )
                    clean_q = _extract_search_keywords(query)
                    expanded_q = _expand_search_query(clean_q)
                    routed_intent = "meta" if is_meta else ("papers" if intent_exp == "papers" else ("datasets" if intent_exp == "datasets" else "both"))

                    papers = []
                    datasets = []
                    if not is_meta:
                        arx = arxiv_mod.search_academic_papers(clean_q, max_results=5, use_cache=True)
                        oa = oa_mod.search_openalex_papers(expanded_q, max_results=5, use_cache=True)
                        papers = oa + arx
                        papers.sort(key=lambda x: (x.get("citation_count") or 0), reverse=True)

                        kag = kaggle_mod.find_kaggle_datasets(clean_q, max_results=3, use_cache=True)
                        hf = hf_mod.find_huggingface_datasets(expanded_q, max_results=3, use_cache=True)
                        datasets = kag + hf
                        kw_tokens = set(re.findall(r"\w+", clean_q.lower()))
                        datasets.sort(
                            key=lambda d: (
                                sum(1 for kw in kw_tokens if kw in (d.get("title", "") + " " + d.get("dataset_id", "") + " " + " ".join(d.get("tags", []))).lower()),
                                d.get("download_count") or 0,
                                d.get("usability_score") or 0.0,
                            ),
                            reverse=True,
                        )

                # Check duplicate word expansion (e.g. "customer customer churn")
                exp_words = expanded_q.lower().split()
                if any(exp_words[i] == exp_words[i + 1] for i in range(len(exp_words) - 1)):
                    duplicate_expansion_count += 1

                # Routing check
                routing_total += 1
                if intent_exp == "meta":
                    if routed_intent == "meta":
                        routing_correct += 1
                    else:
                        per_query_failures.append({"id": item["id"], "reason": f"Expected meta, got {routed_intent}"})
                elif intent_exp in ("papers", "datasets", "both"):
                    if routed_intent != "meta":
                        routing_correct += 1
                    else:
                        per_query_failures.append({"id": item["id"], "reason": "Topical query falsely skipped as meta"})
                else:
                    routing_correct += 1

                # Negative / zero-result checks
                if item.get("expect_zero_results"):
                    zero_result_total += 1
                    returned_p_ids = {re.sub(r"v\d+$", "", str(p.get("id", ""))) for p in papers}
                    returned_d_ids = {str(d.get("dataset_id", "")) for d in datasets}
                    disallowed = set(item.get("disallowed_fallback_ids", []))
                    if (not papers and not datasets) or not (returned_p_ids & disallowed or returned_d_ids & disallowed):
                        if not papers and not datasets:
                            zero_result_correct += 1
                        else:
                            per_query_failures.append({"id": item["id"], "reason": f"Zero-result returned items: {returned_p_ids | returned_d_ids}"})
                    else:
                        per_query_failures.append({"id": item["id"], "reason": f"Disallowed fallback returned: {(returned_p_ids | returned_d_ids) & disallowed}"})
                    continue

                # Non-negative silent fallback check
                fallback_opportunities += 1
                if any(p.get("is_fallback") for p in papers) or any(d.get("is_mock_demo") or d.get("is_fallback") or d.get("is_synthetic") for d in datasets):
                    # In normal mode (DEMO_MODE=false), catalog/mock fallbacks must be 0
                    if item["acceptable_sources"] != ["UCI"]:
                        fallback_violations += 1

                # Paper IR metrics
                exp_pids = item.get("expected_paper_ids", [])
                exp_dois = item.get("expected_dois", [])
                if exp_pids or exp_dois:
                    rels = [1 if _paper_matches_expected(p, exp_pids, exp_dois) else 0 for p in papers[:10]]
                    covered_ids = set()
                    for p in papers[:10]:
                        covered_ids.update(_covered_expected_ids(p, exp_pids, exp_dois))
                    clean_exp_set = {re.sub(r"v\d+$", "", e) for e in (exp_pids or exp_dois)}
                    recall = min(1.0, len(covered_ids & clean_exp_set) / max(1, len(clean_exp_set)))
                    paper_recalls.append(recall)
                    unique_rel_slots = max(1, sum(1 for r in rels if r > 0) + len(clean_exp_set - covered_ids))
                    paper_ndcgs.append(_compute_ndcg_at_k(rels, unique_rel_slots, k=10))
                    first_rank = next((idx + 1 for idx, r in enumerate(rels) if r > 0), None)
                    paper_mrrs.append((1.0 / first_rank) if first_rank else 0.0)

                    if papers:
                        titles = [_norm_title(p.get("title", "")) for p in papers if p.get("title")]
                        dups = len(titles) - len(set(titles))
                        duplicate_rates.append(dups / max(1, len(titles)))

                    if item.get("require_oa_pdf"):
                        has_oa = any(
                            str(p.get("pdf_url", "")).startswith("https://")
                            and (p.get("has_oa_pdf", True))
                            and (".pdf" in p.get("pdf_url", "").lower() or "pdf=render" in p.get("pdf_url", "").lower())
                            for p in papers[:5]
                        )
                        oa_pdf_checks.append(1.0 if has_oa else 0.0)

                # Dataset top-3 relevance check
                exp_dids = item.get("expected_dataset_ids", [])
                if exp_dids:
                    top3_ids = [str(d.get("dataset_id", "")) for d in datasets[:3]]
                    hit = 1.0 if any(did in exp_dids for did in top3_ids) else 0.0
                    # Penalize explicit disallowed substring matches in top-3
                    if any(did in item.get("disallowed_fallback_ids", []) for did in top3_ids):
                        hit = 0.0
                    dataset_top3_hits.append(hit)

            metrics = {
                "total_queries": len(golden),
                "recall_at_10": round(sum(paper_recalls) / max(1, len(paper_recalls)), 4),
                "ndcg_at_10": round(sum(paper_ndcgs) / max(1, len(paper_ndcgs)), 4),
                "mrr": round(sum(paper_mrrs) / max(1, len(paper_mrrs)), 4),
                "top3_dataset_relevance_hit": round(sum(dataset_top3_hits) / max(1, len(dataset_top3_hits)), 4),
                "oa_pdf_availability": round(sum(oa_pdf_checks) / max(1, len(oa_pdf_checks)), 4),
                "duplicate_rate": round(sum(duplicate_rates) / max(1, len(duplicate_rates)), 4),
                "degraded_fallback_rate": round(fallback_violations / max(1, fallback_opportunities), 4),
                "zero_result_accuracy": round(zero_result_correct / max(1, zero_result_total), 4),
                "routing_accuracy": round(routing_correct / max(1, routing_total), 4),
                "duplicate_expansion_count": duplicate_expansion_count,
                "sample_failures": per_query_failures[:10],
            }

            if save_baseline_path is not None:
                save_baseline_path.parent.mkdir(parents=True, exist_ok=True)
                save_baseline_path.write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")

            return metrics


def main():
    parser = argparse.ArgumentParser(description="Run offline AMRA search quality evaluation.")
    parser.add_argument("--save-baseline", action="store_true", help="Write metrics to tests/fixtures/discovery/baseline_metrics.json")
    parser.add_argument("--gate", action="store_true", help="Fail if metrics regress below baseline_metrics.json")
    args = parser.parse_args()

    baseline_path = FIXTURES_DIR / "baseline_metrics.json"
    metrics = run_evaluation(save_baseline_path=baseline_path if args.save_baseline else None)
    print(json.dumps(metrics, indent=2))

    if args.gate:
        assert baseline_path.exists(), "baseline_metrics.json missing"
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        assert metrics["recall_at_10"] >= baseline["recall_at_10"], "Recall@10 regressed below baseline"
        assert metrics["ndcg_at_10"] >= baseline["ndcg_at_10"], "nDCG@10 regressed below baseline"
        assert metrics["mrr"] >= baseline["mrr"], "MRR regressed below baseline"
        assert metrics["zero_result_accuracy"] == 1.0, "Negative/zero-result queries leaked fallback results"
        assert metrics["duplicate_expansion_count"] == 0, "Duplicate expansion terms detected"
        assert metrics["degraded_fallback_rate"] == 0.0, "Silent demo/catalog fallback leaked in normal mode"
        print("[EVAL GATE] All quality & trust thresholds passed!")


if __name__ == "__main__":
    main()

"""OpenML Public REST Dataset Connector [P2.6]."""

from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

from ..cache import global_cache, normalize_query_text
from ..discovery_config import get_discovery_config
from ..discovery_models import DatasetResult, SearchEnvelope, SearchSourceStatus


def _extract_quality_map(qualities: List[Dict[str, Any]]) -> Dict[str, float]:
    out: Dict[str, float] = {}
    for q in qualities or []:
        name = str(q.get("name") or "")
        try:
            out[name] = float(q.get("value", 0))
        except (TypeError, ValueError):
            continue
    return out


class OpenMLConnector:
    """Searches active OpenML datasets via REST API without silent fake fallbacks."""

    source_name = "OpenML"

    def enabled(self) -> bool:
        return get_discovery_config().ENABLE_OPENML_CONNECTOR

    def search(
        self,
        query: str,
        max_results: int = 10,
        filters: Optional[Dict[str, Any]] = None,
        use_cache: bool = True,
    ) -> SearchEnvelope:
        cfg = get_discovery_config()
        if not cfg.ENABLE_OPENML_CONNECTOR:
            return SearchEnvelope(
                items=[],
                sources=[SearchSourceStatus(source=self.source_name, status="skipped", message="OpenML disabled.")],
                query=query,
            )

        clean_query = normalize_query_text(query)
        if not clean_query:
            return SearchEnvelope(
                items=[],
                sources=[SearchSourceStatus(source=self.source_name, status="zero_results", message="Empty query.")],
                query=query,
            )

        filters = filters or {}
        task_filter = str(filters.get("task_type") or "").lower()
        cache_params = {"query": clean_query, "max_results": max_results, "task": task_filter}
        t0 = time.perf_counter()

        if use_cache:
            cached, _ = global_cache.get_with_meta("openml_search", cache_params, namespace="live")
            if cached is not None:
                return SearchEnvelope(
                    items=cached,
                    sources=[
                        SearchSourceStatus(
                            source=self.source_name,
                            status="ok",
                            cached=True,
                            latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                            result_count=len(cached),
                        )
                    ],
                    query=query,
                )
            cached_zero, _ = global_cache.get_with_meta("openml_search", cache_params, namespace="zero_result")
            if cached_zero is not None:
                return SearchEnvelope(
                    items=[],
                    sources=[
                        SearchSourceStatus(
                            source=self.source_name,
                            status="zero_results",
                            cached=True,
                            latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                        )
                    ],
                    query=query,
                )

        url = "https://www.openml.org/api/v1/json/data/list/limit/100/status/active"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "AMRA-Research-Agent/3.0", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=cfg.SEARCH_TIMEOUT_SECONDS) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            raw_list = ((payload.get("data") or {}).get("dataset") or [])

            q_tokens = [t for t in re.findall(r"[a-z0-9]+", clean_query) if len(t) > 2]
            matches: List[Dict[str, Any]] = []
            for item in raw_list:
                did = item.get("did")
                name = str(item.get("name") or "").strip()
                if not did or not name:
                    continue
                qmap = _extract_quality_map(item.get("quality") or [])
                num_classes = qmap.get("NumberOfClasses", 0.0)
                num_inst = qmap.get("NumberOfInstances", 0.0)
                num_feat = qmap.get("NumberOfFeatures", 0.0)
                missing = qmap.get("NumberOfMissingValues", 0.0)
                inferred_task = "classification" if num_classes >= 2 else "regression"

                if task_filter in ("classification", "regression") and inferred_task != task_filter:
                    continue

                corpus = f"{name} {inferred_task} openml".lower().replace("-", " ").replace("_", " ")
                overlap = sum(1 for t in q_tokens if t in corpus)
                if overlap == 0:
                    continue

                total_cells = max(1.0, num_inst * max(1.0, num_feat))
                miss_ratio = min(1.0, missing / total_cells)
                q_proxy = round(max(0.4, min(0.98, 0.92 - miss_ratio * 0.5)), 2)

                ds_obj = DatasetResult(
                    dataset_id=f"openml:{did}",
                    title=name.replace("-", " ").replace("_", " ").title(),
                    size_mb=round(max(0.1, (num_inst * max(1.0, num_feat) * 8) / (1024 * 1024)), 2),
                    usability_score=q_proxy,
                    quality_proxy=q_proxy,
                    url=f"https://www.openml.org/d/{did}",
                    download_count=int(max(100, min(50000, num_inst))),
                    tags=[inferred_task, "tabular", "openml"],
                    source=self.source_name,
                    formats=[str(item.get("format") or "ARFF").upper()],
                    task_types=[inferred_task, "tabular"],
                ).model_dump(by_alias=True)
                ds_obj["_overlap"] = overlap
                matches.append(ds_obj)

            matches.sort(key=lambda d: (d.pop("_overlap", 0), d.get("usability_score", 0.0)), reverse=True)
            results = matches[:max(1, min(max_results, 20))]
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

            if not results:
                if use_cache:
                    global_cache.set_for_status("openml_search", cache_params, [], source_status="zero_results")
                return SearchEnvelope(
                    items=[],
                    sources=[SearchSourceStatus(source=self.source_name, status="zero_results", latency_ms=latency_ms)],
                    query=query,
                )

            if use_cache:
                global_cache.set_for_status("openml_search", cache_params, results, source_status="ok")
            return SearchEnvelope(
                items=results,
                sources=[SearchSourceStatus(source=self.source_name, status="ok", latency_ms=latency_ms, result_count=len(results))],
                query=query,
            )

        except Exception as exc:
            return SearchEnvelope(
                items=[],
                sources=[
                    SearchSourceStatus(
                        source=self.source_name,
                        status="error",
                        message=f"OpenML search failed: {str(exc)[:120]}",
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    )
                ],
                degraded=True,
                warnings=[f"OpenML live search unavailable ({str(exc)[:80]})."],
                query=query,
            )

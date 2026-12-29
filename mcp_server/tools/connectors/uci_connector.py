"""UCI Machine Learning Repository Connector [P2.6]."""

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


class UCIConnector:
    """Searches the UCI ML Repository public API with strict task/format normalization."""

    source_name = "UCI"

    def enabled(self) -> bool:
        return get_discovery_config().ENABLE_UCI_CONNECTOR

    def search(
        self,
        query: str,
        max_results: int = 10,
        filters: Optional[Dict[str, Any]] = None,
        use_cache: bool = True,
    ) -> SearchEnvelope:
        cfg = get_discovery_config()
        if not cfg.ENABLE_UCI_CONNECTOR:
            return SearchEnvelope(
                items=[],
                sources=[SearchSourceStatus(source=self.source_name, status="skipped", message="UCI disabled.")],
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
            cached, _ = global_cache.get_with_meta("uci_search", cache_params, namespace="live")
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

        url = f"https://archive.ics.uci.edu/api/datasets?{urllib.parse.urlencode({'search': clean_query, 'limit': max(10, max_results)})}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "AMRA-Research-Agent/3.0", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=cfg.SEARCH_TIMEOUT_SECONDS) as resp:
                raw_payload = json.loads(resp.read().decode("utf-8"))

            items_list = raw_payload if isinstance(raw_payload, list) else (raw_payload.get("data") or raw_payload.get("results") or [])
            q_tokens = [t for t in re.findall(r"[a-z0-9]+", clean_query) if len(t) > 2]

            results: List[Dict[str, Any]] = []
            for item in items_list:
                uid = item.get("id") or item.get("ID")
                name = str(item.get("name") or item.get("Name") or "").strip()
                if not uid or not name:
                    continue
                task_raw = str(item.get("task") or item.get("Task") or "tabular").lower()
                if task_filter in ("classification", "regression") and task_filter not in task_raw:
                    continue

                area = str(item.get("area") or item.get("SubjectArea") or "").lower()
                corpus = f"{name} {task_raw} {area} {item.get('slug', '')}".lower()
                overlap = sum(1 for t in q_tokens if t in corpus)
                if overlap == 0:
                    continue

                instances = float(item.get("num_instances") or item.get("NumInstances") or 1000)
                features = float(item.get("num_features") or item.get("NumFeatures") or 10)
                ds_obj = DatasetResult(
                    dataset_id=f"uci:{uid}",
                    title=name,
                    size_mb=round(max(0.1, (instances * max(1.0, features) * 8) / (1024 * 1024)), 2),
                    usability_score=0.90,
                    quality_proxy=0.90,
                    url=str(item.get("url") or f"https://archive.ics.uci.edu/dataset/{uid}"),
                    download_count=int(max(500, min(80000, instances))),
                    tags=[t for t in [task_raw, area, "tabular", "uci"] if t],
                    source=self.source_name,
                    formats=[str(f).upper() for f in (item.get("formats") or ["CSV"])],
                    license=str(item.get("license") or "CC BY 4.0"),
                    task_types=[task_raw, "tabular"],
                ).model_dump(by_alias=True)
                ds_obj["_overlap"] = overlap
                results.append(ds_obj)

            results.sort(key=lambda d: d.pop("_overlap", 0), reverse=True)
            results = results[:max(1, min(max_results, 20))]
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

            if not results:
                if use_cache:
                    global_cache.set_for_status("uci_search", cache_params, [], source_status="zero_results")
                return SearchEnvelope(
                    items=[],
                    sources=[SearchSourceStatus(source=self.source_name, status="zero_results", latency_ms=latency_ms)],
                    query=query,
                )

            if use_cache:
                global_cache.set_for_status("uci_search", cache_params, results, source_status="ok")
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
                        message=f"UCI search failed: {str(exc)[:120]}",
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    )
                ],
                degraded=True,
                warnings=[f"UCI live search unavailable ({str(exc)[:80]})."],
                query=query,
            )

"""Feature-flagged Optional Dataset Connectors: Zenodo, Data.gov & PwC Stub [P2.7].

All three connectors are disabled by default (ENABLE_ZENODO_CONNECTOR=false,
ENABLE_DATAGOV_CONNECTOR=false, ENABLE_PWC_CONNECTOR=false) and never return
hardcoded unrelated catalogs when upstream fails or returns empty results.
"""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

from ..cache import global_cache, normalize_query_text
from ..discovery_config import get_discovery_config
from ..discovery_models import DatasetResult, SearchEnvelope, SearchSourceStatus


class ZenodoConnector:
    """Zenodo public records API connector (disabled by default via ENABLE_ZENODO_CONNECTOR)."""

    source_name = "Zenodo"

    def enabled(self) -> bool:
        return get_discovery_config().ENABLE_ZENODO_CONNECTOR

    def search(
        self,
        query: str,
        max_results: int = 10,
        filters: Optional[Dict[str, Any]] = None,
        use_cache: bool = True,
    ) -> SearchEnvelope:
        cfg = get_discovery_config()
        if not cfg.ENABLE_ZENODO_CONNECTOR:
            return SearchEnvelope(
                items=[],
                sources=[SearchSourceStatus(source=self.source_name, status="skipped", message="Zenodo connector disabled.")],
                query=query,
            )

        clean_query = normalize_query_text(query)
        if not clean_query:
            return SearchEnvelope(
                items=[],
                sources=[SearchSourceStatus(source=self.source_name, status="zero_results", message="Empty query.")],
                query=query,
            )

        limit = max(1, min(max_results, 20))
        cache_params = {"query": clean_query, "max_results": limit}
        t0 = time.perf_counter()

        if use_cache:
            cached, _ = global_cache.get_with_meta("zenodo_search", cache_params, namespace="live")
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

        url = f"https://zenodo.org/api/records?{urllib.parse.urlencode({'q': clean_query, 'type': 'dataset', 'size': limit})}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "AMRA-Research-Agent/3.0", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=cfg.SEARCH_TIMEOUT_SECONDS) as resp:
                payload = json.loads(resp.read().decode("utf-8"))

            hits = ((payload.get("hits") or {}).get("hits") or [])
            results: List[Dict[str, Any]] = []
            for rec in hits[:limit]:
                rid = rec.get("id")
                if not rid:
                    continue
                meta = rec.get("metadata") or {}
                title = str(rec.get("title") or meta.get("title") or f"Zenodo {rid}").strip()
                files = rec.get("files") or []
                total_bytes = sum(int(f.get("size", 0) or 0) for f in files if isinstance(f, dict))
                formats = sorted({str(f.get("key", "")).split(".")[-1].upper() for f in files if "." in str(f.get("key", ""))})
                lic_obj = meta.get("license") or {}
                lic_id = str(lic_obj.get("id") or "") if isinstance(lic_obj, dict) else ""
                downloads = int(((rec.get("stats") or {}).get("downloads")) or 0)
                results.append(
                    DatasetResult(
                        dataset_id=f"zenodo:{rid}",
                        title=title,
                        size_mb=round(total_bytes / (1024 * 1024), 2),
                        usability_score=0.86 if formats else 0.72,
                        quality_proxy=0.86 if formats else 0.72,
                        url=str(((rec.get("links") or {}).get("html")) or f"https://zenodo.org/records/{rid}"),
                        download_count=downloads,
                        tags=[str(k).lower() for k in (meta.get("keywords") or [])[:8]],
                        formats=formats,
                        license=lic_id,
                        source=self.source_name,
                        task_types=["tabular"] if any(f in ("CSV", "PARQUET", "JSON") for f in formats) else [],
                    ).model_dump(by_alias=True)
                )

            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            if not results:
                if use_cache:
                    global_cache.set_for_status("zenodo_search", cache_params, [], source_status="zero_results")
                return SearchEnvelope(
                    items=[],
                    sources=[SearchSourceStatus(source=self.source_name, status="zero_results", latency_ms=latency_ms)],
                    query=query,
                )

            if use_cache:
                global_cache.set_for_status("zenodo_search", cache_params, results, source_status="ok")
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
                        message=f"Zenodo search failed: {str(exc)[:120]}",
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    )
                ],
                degraded=True,
                warnings=[f"Zenodo live search unavailable ({str(exc)[:80]})."],
                query=query,
            )


class DataGovConnector:
    """Data.gov CKAN public catalog connector (disabled by default via ENABLE_DATAGOV_CONNECTOR)."""

    source_name = "Data.gov"

    def enabled(self) -> bool:
        return get_discovery_config().ENABLE_DATAGOV_CONNECTOR

    def search(
        self,
        query: str,
        max_results: int = 10,
        filters: Optional[Dict[str, Any]] = None,
        use_cache: bool = True,
    ) -> SearchEnvelope:
        cfg = get_discovery_config()
        if not cfg.ENABLE_DATAGOV_CONNECTOR:
            return SearchEnvelope(
                items=[],
                sources=[SearchSourceStatus(source=self.source_name, status="skipped", message="Data.gov connector disabled.")],
                query=query,
            )

        clean_query = normalize_query_text(query)
        if not clean_query:
            return SearchEnvelope(
                items=[],
                sources=[SearchSourceStatus(source=self.source_name, status="zero_results", message="Empty query.")],
                query=query,
            )

        limit = max(1, min(max_results, 20))
        cache_params = {"query": clean_query, "max_results": limit}
        t0 = time.perf_counter()

        if use_cache:
            cached, _ = global_cache.get_with_meta("datagov_search", cache_params, namespace="live")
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

        url = f"https://catalog.data.gov/api/3/action/package_search?{urllib.parse.urlencode({'q': clean_query, 'rows': limit})}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "AMRA-Research-Agent/3.0", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=cfg.SEARCH_TIMEOUT_SECONDS) as resp:
                payload = json.loads(resp.read().decode("utf-8"))

            packages = ((payload.get("result") or {}).get("results") or [])
            results: List[Dict[str, Any]] = []
            for pkg in packages[:limit]:
                slug = str(pkg.get("name") or pkg.get("id") or "").strip()
                if not slug:
                    continue
                resources = pkg.get("resources") or []
                formats = sorted({str(r.get("format") or "").upper() for r in resources if r.get("format")})
                size_bytes = sum(int(r.get("size") or 0) for r in resources if isinstance(r, dict) and r.get("size"))
                tags = [str(t.get("name") or "").lower() for t in (pkg.get("tags") or []) if isinstance(t, dict) and t.get("name")]
                results.append(
                    DatasetResult(
                        dataset_id=slug,
                        title=str(pkg.get("title") or slug),
                        size_mb=round(size_bytes / (1024 * 1024), 2),
                        usability_score=0.82 if formats else 0.70,
                        quality_proxy=0.82 if formats else 0.70,
                        url=f"https://catalog.data.gov/dataset/{slug}",
                        tags=tags[:8],
                        formats=formats,
                        license=str(pkg.get("license_title") or ""),
                        source=self.source_name,
                        task_types=["tabular"] if any(f in ("CSV", "JSON", "PARQUET") for f in formats) else [],
                    ).model_dump(by_alias=True)
                )

            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            if not results:
                if use_cache:
                    global_cache.set_for_status("datagov_search", cache_params, [], source_status="zero_results")
                return SearchEnvelope(
                    items=[],
                    sources=[SearchSourceStatus(source=self.source_name, status="zero_results", latency_ms=latency_ms)],
                    query=query,
                )

            if use_cache:
                global_cache.set_for_status("datagov_search", cache_params, results, source_status="ok")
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
                        message=f"Data.gov search failed: {str(exc)[:120]}",
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    )
                ],
                degraded=True,
                warnings=[f"Data.gov live search unavailable ({str(exc)[:80]})."],
                query=query,
            )


class PapersWithCodeStubConnector:
    """Documented Papers-with-Code stub adapter.

    Papers with Code's legacy unauthenticated REST endpoint has been retired/redirected
    to Hugging Face Papers; this adapter keeps a clean protocol implementation that
    reports explicit status without making broken calls or fabricating results.
    """

    source_name = "PapersWithCode"

    def enabled(self) -> bool:
        return get_discovery_config().ENABLE_PWC_CONNECTOR

    def search(
        self,
        query: str,
        max_results: int = 10,
        filters: Optional[Dict[str, Any]] = None,
        use_cache: bool = True,
    ) -> SearchEnvelope:
        if not self.enabled():
            return SearchEnvelope(
                items=[],
                sources=[SearchSourceStatus(source=self.source_name, status="skipped", message="PapersWithCode connector disabled.")],
                query=query,
            )
        return SearchEnvelope(
            items=[],
            sources=[
                SearchSourceStatus(
                    source=self.source_name,
                    status="skipped",
                    message="Papers with Code public REST endpoint is deprecated; use Hugging Face/OpenAlex connectors.",
                )
            ],
            warnings=["PapersWithCode stub active: legacy public API retired in favor of Hugging Face."],
            query=query,
        )

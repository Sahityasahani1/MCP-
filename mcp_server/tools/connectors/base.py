"""Common Dataset Connector Plugin Protocol & Registry [P2.6]."""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Protocol, runtime_checkable

from ..discovery_models import SearchEnvelope, SearchSourceStatus


@runtime_checkable
class DatasetConnector(Protocol):
    """Protocol implemented by every external dataset registry connector."""

    source_name: str

    def enabled(self) -> bool:
        """Returns True if connector is enabled via feature flags."""
        ...

    def search(
        self,
        query: str,
        max_results: int = 10,
        filters: Optional[Dict[str, Any]] = None,
        use_cache: bool = True,
    ) -> SearchEnvelope:
        """Searches the registry and returns a SearchEnvelope of normalized DatasetResult dicts."""
        ...


class ConnectorRegistry:
    """Fault-isolated registry running enabled connectors and merging source statuses."""

    def __init__(self, connectors: Optional[List[DatasetConnector]] = None):
        self._connectors: List[DatasetConnector] = list(connectors or [])

    def register(self, connector: DatasetConnector) -> None:
        self._connectors.append(connector)

    def list_connectors(self) -> List[DatasetConnector]:
        return list(self._connectors)

    def search_all(
        self,
        query: str,
        max_results_per_source: int = 10,
        filters: Optional[Dict[str, Any]] = None,
        use_cache: bool = True,
    ) -> SearchEnvelope:
        all_items: List[Dict[str, Any]] = []
        statuses: List[SearchSourceStatus] = []
        warnings: List[str] = []
        degraded = False

        for conn in self._connectors:
            src_name = getattr(conn, "source_name", type(conn).__name__)
            if not conn.enabled():
                statuses.append(SearchSourceStatus(source=src_name, status="skipped", message=f"{src_name} disabled."))
                continue
            t0 = time.perf_counter()
            try:
                env = conn.search(query=query, max_results=max_results_per_source, filters=filters, use_cache=use_cache)
                all_items.extend(env.items)
                statuses.extend(env.sources)
                warnings.extend(env.warnings)
                if env.degraded:
                    degraded = True
            except Exception as exc:
                degraded = True
                latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                msg = f"{src_name} connector failed: {str(exc)[:120]}"
                statuses.append(
                    SearchSourceStatus(
                        source=src_name,
                        status="error",
                        message=msg,
                        latency_ms=latency_ms,
                        result_count=0,
                    )
                )
                warnings.append(msg)

        return SearchEnvelope(
            items=all_items,
            sources=statuses,
            degraded=degraded,
            warnings=warnings,
            query=query,
        )

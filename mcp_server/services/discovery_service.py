"""DiscoveryService Orchestration Boundary [P3.0 / P3.6].

Decouples FastAPI AgentOrchestrator and FastMCP server tool entrypoints from
direct connector imports, providing dependency injection for tests and a clean
migration path toward full MCP stdio/HTTP transport boundaries:

Migration Path to Out-of-Process MCP Transport:
1. Today: AgentOrchestrator invokes DiscoveryService in-process cleanly.
2. Next: Swap DiscoveryService method calls for an async MCP client session calling
   the exact same FastMCP tools (`search_academic_papers`, `search_open_dataset_registries`,
   `inspect_dataset_metadata`, `extract_paper_insights`) over stdio/SSE transport
   without changing AgentOrchestrator routing or SSE streaming schemas.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from typing import Any, Callable, Dict, List, Optional

from tools.arxiv_tool import search_academic_papers_envelope
from tools.openalex_tool import search_openalex_papers_envelope
from tools.kaggle_tool import find_kaggle_datasets_envelope
from tools.hf_dataset_tool import find_huggingface_datasets_envelope
from tools.pdf_reader_tool import extract_paper_insights
from tools.dataset_inspector import inspect_dataset_unified
from tools.connectors import build_default_connector_registry, ConnectorRegistry
from tools.cache import normalize_query_text
from tools.discovery_models import DiscoveryTelemetry, QueryPlan, SearchEnvelope, SearchSourceStatus
from tools.query_planner import plan_query


from tools.paper_ranker import rank_papers
from tools.dataset_ranker import rank_datasets
from tools.paper_insights import extract_structured_paper_insight, compare_papers_insights


class DiscoveryService:
    """Unified research, dataset, registry, and PDF discovery service with DI support."""

    def __init__(
        self,
        arxiv_searcher: Optional[Callable[..., SearchEnvelope]] = None,
        openalex_searcher: Optional[Callable[..., SearchEnvelope]] = None,
        kaggle_searcher: Optional[Callable[..., SearchEnvelope]] = None,
        hf_searcher: Optional[Callable[..., SearchEnvelope]] = None,
        registry: Optional[ConnectorRegistry] = None,
        pdf_extractor: Optional[Callable[..., Dict[str, Any]]] = None,
        dataset_inspector: Optional[Callable[..., Dict[str, Any]]] = None,
        planner: Optional[Callable[[str], QueryPlan]] = None,
        paper_ranker: Optional[Callable[..., List[Dict[str, Any]]]] = None,
        dataset_ranker: Optional[Callable[..., List[Dict[str, Any]]]] = None,
    ):
        self._arxiv_searcher = arxiv_searcher or search_academic_papers_envelope
        self._openalex_searcher = openalex_searcher or search_openalex_papers_envelope
        self._kaggle_searcher = kaggle_searcher or find_kaggle_datasets_envelope
        self._hf_searcher = hf_searcher or find_huggingface_datasets_envelope
        self._registry = registry or build_default_connector_registry()
        self._pdf_extractor = pdf_extractor or extract_paper_insights
        self._dataset_inspector = dataset_inspector or inspect_dataset_unified
        self._planner = planner or plan_query
        self._paper_ranker = paper_ranker or rank_papers
        self._dataset_ranker = dataset_ranker or rank_datasets

    def build_plan(self, query: str) -> QueryPlan:
        return self._planner(query)

    def search_papers(
        self,
        query: str,
        plan: Optional[QueryPlan] = None,
        max_results: int = 20,
        use_cache: bool = True,
    ) -> SearchEnvelope:
        active_plan = plan or self.build_plan(query)
        clean_q = active_plan.clean_query or query
        expanded_q = active_plan.expanded_query or clean_q
        concepts_dicts = [c.model_dump() for c in active_plan.concepts] if active_plan.concepts else None
        sort_by_oa = active_plan.constraints.get("sort_by", "relevance")

        arxiv_env = self._safe_call_env(
            "arXiv",
            self._arxiv_searcher,
            query=clean_q,
            max_results=max_results,
            sort_by="relevance",
            use_cache=use_cache,
            categories=active_plan.categories or None,
            concepts=concepts_dicts,
        )
        oa_env = self._safe_call_env(
            "OpenAlex",
            self._openalex_searcher,
            query=expanded_q,
            max_results=max_results,
            sort_by=sort_by_oa,
            use_cache=use_cache,
            date_from=active_plan.date_from,
            oa_only=bool(active_plan.constraints.get("require_oa_pdf", False)),
        )

        statuses = list(arxiv_env.sources) + list(oa_env.sources)
        warnings = list(dict.fromkeys(list(arxiv_env.warnings) + list(oa_env.warnings)))
        degraded = bool(arxiv_env.degraded or oa_env.degraded)

        if self._paper_ranker is not None:
            try:
                ranked = self._paper_ranker(
                    query_plan=active_plan,
                    source_lists=[oa_env.items, arxiv_env.items],
                    top_k=max_results,
                    use_cache=use_cache,
                )
            except TypeError:
                ranked = self._paper_ranker(
                    query_plan=active_plan,
                    source_lists=[oa_env.items, arxiv_env.items],
                    top_k=max_results,
                )
        else:
            ranked = self._default_dedupe_papers(oa_env.items, arxiv_env.items)[:max_results]

        return SearchEnvelope(
            items=ranked,
            sources=statuses,
            degraded=degraded,
            warnings=warnings,
            query=query,
        )

    def search_datasets(
        self,
        query: str,
        plan: Optional[QueryPlan] = None,
        max_results: int = 10,
        use_cache: bool = True,
    ) -> SearchEnvelope:
        active_plan = plan or self.build_plan(query)
        clean_q = active_plan.clean_query or query
        expanded_q = active_plan.expanded_query or clean_q
        max_size = int(active_plan.constraints.get("max_size_mb", 250))

        kag_env = self._safe_call_env(
            "Kaggle",
            self._kaggle_searcher,
            query=clean_q,
            max_results=max_results,
            max_size_mb=max_size,
            use_cache=use_cache,
        )
        hf_env = self._safe_call_env(
            "Hugging Face",
            self._hf_searcher,
            query=expanded_q,
            max_results=max_results,
            use_cache=use_cache,
            modality=active_plan.modality if active_plan.modality != "any" else None,
            query_variants=active_plan.query_variants,
        )
        extra_env = self._registry.search_all(
            query=clean_q,
            max_results_per_source=max_results,
            filters={"task_type": active_plan.task_type} if active_plan.task_type != "general" else None,
            use_cache=use_cache,
        )

        statuses = list(kag_env.sources) + list(hf_env.sources) + list(extra_env.sources)
        warnings = list(dict.fromkeys(list(kag_env.warnings) + list(hf_env.warnings) + list(extra_env.warnings)))
        degraded = bool(kag_env.degraded or hf_env.degraded or extra_env.degraded)
        combined = list(kag_env.items) + list(hf_env.items) + list(extra_env.items)

        if self._dataset_ranker is not None:
            ranked = self._dataset_ranker(
                query_plan=active_plan,
                candidates=combined,
                top_k=max_results,
            )
        else:
            ranked = self._default_dedupe_datasets(combined)[:max_results]

        return SearchEnvelope(
            items=ranked,
            sources=statuses,
            degraded=degraded,
            warnings=warnings,
            query=query,
        )

    def plan_and_search(
        self,
        query: str,
        max_results: int = 10,
        use_cache: bool = True,
    ) -> Dict[str, Any]:
        """Synchronous full pipeline: plan -> papers & datasets discovery -> ranked envelopes."""
        plan = self.build_plan(query)
        clean_q = plan.clean_query or query
        expanded_q = plan.expanded_query or clean_q

        if plan.intent == "meta":
            return {
                "intent": "meta",
                "clean_query": clean_q,
                "expanded_query": expanded_q,
                "plan": plan,
                "papers": [],
                "datasets": [],
                "source_statuses": [],
                "warnings": [],
                "degraded": False,
            }

        include_papers = plan.intent in ("papers", "both", "compare", "pdf")
        include_datasets = plan.intent in ("datasets", "both")

        papers: List[Dict[str, Any]] = []
        datasets: List[Dict[str, Any]] = []
        statuses: List[Dict[str, Any]] = []
        warnings: List[str] = []
        degraded = False

        if include_papers:
            p_env = self.search_papers(query=query, plan=plan, max_results=max_results, use_cache=use_cache)
            papers = list(p_env.items)[:max_results]
            statuses.extend([s.model_dump() for s in p_env.sources])
            warnings.extend(p_env.warnings)
            degraded = degraded or p_env.degraded

        if include_datasets:
            d_env = self.search_datasets(query=query, plan=plan, max_results=max_results, use_cache=use_cache)
            datasets = list(d_env.items)[:max_results]
            statuses.extend([s.model_dump() for s in d_env.sources])
            warnings.extend(d_env.warnings)
            degraded = degraded or d_env.degraded

        telemetry = self._emit_telemetry(query=query, statuses=statuses, papers=papers, datasets=datasets, degraded=degraded)
        return {
            "intent": plan.intent,
            "clean_query": clean_q,
            "expanded_query": expanded_q,
            "plan": plan,
            "papers": papers,
            "datasets": datasets,
            "source_statuses": statuses,
            "warnings": list(dict.fromkeys(warnings)),
            "degraded": degraded,
            "telemetry": telemetry,
        }

    async def discover_async(
        self,
        message: str,
        include_papers: bool = True,
        include_datasets: bool = True,
        use_cache: bool = True,
        plan: Optional[QueryPlan] = None,
    ) -> Dict[str, Any]:
        """Concurrent orchestration helper called by FastAPI AgentOrchestrator."""
        active_plan = plan or self.build_plan(message)
        tasks: Dict[str, Any] = {}
        if include_papers:
            tasks["papers"] = asyncio.to_thread(self.search_papers, message, active_plan, 20, use_cache)
        if include_datasets:
            tasks["datasets"] = asyncio.to_thread(self.search_datasets, message, active_plan, 10, use_cache)

        gathered = await asyncio.gather(*tasks.values(), return_exceptions=True) if tasks else []
        results_map = dict(zip(tasks.keys(), gathered))

        papers_env = results_map.get("papers")
        datasets_env = results_map.get("datasets")

        paper_items = list(papers_env.items) if isinstance(papers_env, SearchEnvelope) else []
        dataset_items = list(datasets_env.items) if isinstance(datasets_env, SearchEnvelope) else []
        statuses: List[Dict[str, Any]] = []
        warnings: List[str] = []
        degraded = False

        for label, env in (("arXiv/OpenAlex", papers_env), ("Datasets", datasets_env)):
            if isinstance(env, Exception):
                degraded = True
                warnings.append(f"{label} discovery error: {env}")
            elif isinstance(env, SearchEnvelope):
                statuses.extend([s.model_dump() for s in env.sources])
                warnings.extend(env.warnings)
                degraded = degraded or env.degraded

        telemetry = self._emit_telemetry(query=message, statuses=statuses, papers=paper_items, datasets=dataset_items, degraded=degraded)
        return {
            "plan": plan,
            "papers": paper_items,
            "datasets": dataset_items,
            "source_statuses": statuses,
            "warnings": list(dict.fromkeys(warnings)),
            "degraded": degraded,
            "telemetry": telemetry,
        }

    @staticmethod
    def _emit_telemetry(
        query: str,
        statuses: List[Dict[str, Any]],
        papers: List[Dict[str, Any]],
        datasets: List[Dict[str, Any]],
        degraded: bool,
    ) -> Dict[str, Any]:
        """Builds PII-free structured DiscoveryTelemetry and logs single-line metrics [P5.4]."""
        norm = normalize_query_text(query)
        q_hash = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:12] if norm else "empty0"
        tel = DiscoveryTelemetry(
            query_hash=q_hash,
            source_latencies_ms={str(s.get("source")): float(s.get("latency_ms") or 0.0) for s in statuses if s.get("source")},
            source_statuses={str(s.get("source")): str(s.get("status") or "unknown") for s in statuses if s.get("source")},
            cache_hits=sum(1 for s in statuses if s.get("cached")),
            cache_misses=sum(1 for s in statuses if not s.get("cached") and s.get("status") != "skipped"),
            candidate_counts={str(s.get("source")): int(s.get("result_count") or 0) for s in statuses if s.get("source")},
            returned_counts={"papers": len(papers), "datasets": len(datasets)},
            degraded=degraded,
            top_paper_source=papers[0].get("source") if papers else None,
            top_dataset_source=datasets[0].get("source") if datasets else None,
        )
        payload = tel.model_dump()
        logging.getLogger("amra.discovery").info("discovery_telemetry %s", json.dumps(payload, default=str))
        return payload

    def inspect_dataset(self, dataset_id: str, source: Optional[str] = None, user_id: Optional[str] = None) -> Dict[str, Any]:
        return self._dataset_inspector(dataset_id=dataset_id, source=source, user_id=user_id)

    def extract_pdf(self, pdf_url: str, focus_query: str = "") -> Dict[str, Any]:
        return self._pdf_extractor(pdf_url=pdf_url, focus_query=focus_query)

    def extract_structured_insight(
        self,
        pdf_url: str,
        focus_query: str = "",
        title: str = "",
        use_cache: bool = True,
    ) -> Dict[str, Any]:
        return extract_structured_paper_insight(
            pdf_url=pdf_url,
            focus_query=focus_query,
            title=title,
            use_cache=use_cache,
            pdf_extractor=self._pdf_extractor,
        )

    def compare_papers(
        self,
        papers: List[Dict[str, Any]],
        focus_query: str = "",
        max_papers: int = 3,
        use_cache: bool = True,
    ) -> List[Dict[str, Any]]:
        return compare_papers_insights(
            paper_items=papers,
            focus_query=focus_query,
            max_papers=max_papers,
            use_cache=use_cache,
            pdf_extractor=self._pdf_extractor,
        )

    @staticmethod
    def _safe_call_env(source_name: str, fn: Callable[..., SearchEnvelope], **kwargs: Any) -> SearchEnvelope:
        try:
            return fn(**kwargs)
        except TypeError:
            # Handle simplified injected stubs that only accept query/max_results/use_cache
            basic = {k: kwargs[k] for k in ("query", "max_results", "use_cache") if k in kwargs}
            return fn(**basic)
        except Exception as exc:
            return SearchEnvelope(
                items=[],
                sources=[SearchSourceStatus(source=source_name, status="error", message=str(exc)[:120])],
                degraded=True,
                warnings=[f"{source_name} failed: {str(exc)[:120]}"],
                query=str(kwargs.get("query", "")),
            )

    @staticmethod
    def _default_dedupe_papers(list_a: List[Dict[str, Any]], list_b: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        seen = set()
        out = []
        for p in list_a + list_b:
            norm = re.sub(r"[^a-z0-9]", "", str(p.get("title", "")).lower())[:48]
            if norm and norm not in seen:
                seen.add(norm)
                out.append(p)
        return out

    @staticmethod
    def _default_dedupe_datasets(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        seen = set()
        out = []
        for d in items:
            did = str(d.get("dataset_id", "")).lower()
            if did and did not in seen:
                seen.add(did)
                out.append(d)
        return out

"""Shared Pydantic v2 data contracts for AMRA discovery, ranking, and PDF insights.

Keeps tool connectors, DiscoveryService, FastMCP responses, FastAPI SSE schemas,
and evaluation scripts aligned on one strongly typed contract without coupling
mcp_server to backend.
"""

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field


SourceStatusValue = Literal["ok", "degraded", "error", "zero_results", "skipped"]


class SearchSourceStatus(BaseModel):
    """Per-source health, caching, and fallback telemetry for a discovery call."""

    source: str = Field(..., min_length=1)
    status: SourceStatusValue = "ok"
    message: str = ""
    cached: bool = False
    latency_ms: Optional[float] = Field(default=None, ge=0.0)
    result_count: int = Field(default=0, ge=0)
    is_demo: bool = False


class PaperResult(BaseModel):
    """Normalized academic literature metadata and ranking breakdown."""

    id: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    authors: List[str] = Field(default_factory=list)
    published: str = ""
    summary: str = ""
    pdf_url: str = ""
    categories: List[str] = Field(default_factory=list)
    source: str = "arXiv"
    doi: str = ""
    arxiv_id: str = ""
    citation_count: Optional[int] = Field(default=None, ge=0)
    relevance_score: float = Field(default=0.0, ge=0.0, le=1.0)
    ranking_reasons: List[str] = Field(default_factory=list)
    has_oa_pdf: bool = False
    provenance: List[str] = Field(default_factory=list)
    is_fallback: bool = False


class DatasetResult(BaseModel):
    """Normalized dataset candidate metadata, schema summary, and ranking breakdown."""

    model_config = ConfigDict(populate_by_name=True)

    dataset_id: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    size_mb: float = Field(default=0.0, ge=0.0)
    usability_score: float = Field(default=0.75, ge=0.0, le=1.0)
    url: str = ""
    download_count: int = Field(default=0, ge=0)
    likes: int = Field(default=0, ge=0)
    tags: List[str] = Field(default_factory=list)
    source: str = "Kaggle"
    formats: List[str] = Field(default_factory=list)
    license: str = ""
    dataset_schema: List[Dict[str, Any]] = Field(default_factory=list, alias="schema")
    preview_rows: List[Dict[str, Any]] = Field(default_factory=list)
    task_types: List[str] = Field(default_factory=list)
    target_candidates: List[str] = Field(default_factory=list)
    quality_proxy: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    last_modified: str = ""
    gated: bool = False
    relevance_score: float = Field(default=0.0, ge=0.0, le=1.0)
    ranking_reasons: List[str] = Field(default_factory=list)
    is_fallback: bool = False
    is_synthetic: bool = False
    is_mock_demo: bool = False


class SearchEnvelope(BaseModel):
    """Envelope returned by connectors and DiscoveryService carrying degraded flags cleanly."""

    items: List[Any] = Field(default_factory=list)
    sources: List[SearchSourceStatus] = Field(default_factory=list)
    degraded: bool = False
    warnings: List[str] = Field(default_factory=list)
    query: str = ""


class QueryConcept(BaseModel):
    """Single domain concept paired with controlled expansion synonyms."""

    term: str = Field(..., min_length=1)
    synonyms: List[str] = Field(default_factory=list)


class QueryPlan(BaseModel):
    """Structured query plan emitted by deterministic or optional cached LLM planner."""

    intent: Literal["papers", "datasets", "both", "meta", "local", "pdf", "compare"] = "both"
    concepts: List[QueryConcept] = Field(default_factory=list)
    clean_query: str = ""
    expanded_query: str = ""
    task_type: str = "general"
    modality: str = "any"
    constraints: Dict[str, Any] = Field(default_factory=dict)
    query_variants: List[str] = Field(default_factory=list)
    categories: List[str] = Field(default_factory=list)
    date_from: Optional[str] = None


class PaperExcerpt(BaseModel):
    """Page- and section-cited passage extracted from a verified open-access PDF."""

    page: int = Field(default=1, ge=1)
    section: str = "General"
    text: str = Field(..., min_length=1)
    score: float = Field(default=0.0, ge=0.0)


class PaperInsight(BaseModel):
    """Structured comparison summary anchored to retrieved PDF chunks."""

    pdf_url: str = Field(..., min_length=1)
    status: Literal["success", "partial", "no_match", "error"] = "success"
    extraction_method: str = "pypdf"
    pages_scanned: int = Field(default=0, ge=0)
    extracted_chars: int = Field(default=0, ge=0)
    problem: str = ""
    method: str = ""
    dataset: str = ""
    metrics: str = ""
    results: str = ""
    limitations: str = ""
    excerpts: List[PaperExcerpt] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


class DiscoveryTelemetry(BaseModel):
    """Structured per-search metrics without query PII."""

    query_hash: str = Field(..., min_length=6)
    source_latencies_ms: Dict[str, float] = Field(default_factory=dict)
    source_statuses: Dict[str, str] = Field(default_factory=dict)
    cache_hits: int = Field(default=0, ge=0)
    cache_misses: int = Field(default=0, ge=0)
    candidate_counts: Dict[str, int] = Field(default_factory=dict)
    returned_counts: Dict[str, int] = Field(default_factory=dict)
    degraded: bool = False
    top_paper_source: Optional[str] = None
    top_dataset_source: Optional[str] = None

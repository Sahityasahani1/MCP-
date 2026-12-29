"""Unit tests verifying [P0.1] discovery contracts and decoupled env config."""

import sys
from pathlib import Path
import pytest
from pydantic import ValidationError

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = PROJECT_ROOT / "mcp_server"
BACKEND_DIR = PROJECT_ROOT / "backend"
for p in (str(MCP_DIR), str(BACKEND_DIR), str(PROJECT_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from tools.discovery_models import (
    SearchSourceStatus,
    PaperResult,
    DatasetResult,
    SearchEnvelope,
    QueryConcept,
    QueryPlan,
    PaperExcerpt,
    PaperInsight,
    DiscoveryTelemetry,
)
from tools.discovery_config import get_discovery_config
from backend.app.config import Settings


def test_discovery_config_defaults_and_backend_parity():
    cfg = get_discovery_config()
    b_settings = Settings()

    assert cfg.DEMO_MODE is False
    assert cfg.ENABLE_LLM_QUERY_PLANNER is False
    assert cfg.ENABLE_LLM_RERANK is False
    assert cfg.ENABLE_PDF_OCR is False
    assert cfg.ERROR_CACHE_TTL == 0
    assert cfg.ZERO_RESULT_CACHE_TTL == 600
    assert cfg.FALLBACK_CACHE_TTL == 300
    assert cfg.LIVE_SEARCH_CACHE_TTL == 86400
    assert cfg.SEARCH_RETRY_ATTEMPTS == 3
    assert cfg.SEARCH_TIMEOUT_SECONDS == 10.0

    # Verify identical env flag defaults without importing backend in mcp_server
    for flag in (
        "DEMO_MODE",
        "ENABLE_ARXIV_CONNECTOR",
        "ENABLE_OPENALEX_CONNECTOR",
        "ENABLE_HUGGINGFACE_CONNECTOR",
        "ENABLE_KAGGLE_CONNECTOR",
        "ENABLE_OPENML_CONNECTOR",
        "ENABLE_UCI_CONNECTOR",
        "ENABLE_ZENODO_CONNECTOR",
        "ENABLE_DATAGOV_CONNECTOR",
        "ENABLE_LLM_QUERY_PLANNER",
        "ENABLE_LLM_RERANK",
        "ENABLE_PDF_OCR",
        "ERROR_CACHE_TTL",
        "ZERO_RESULT_CACHE_TTL",
        "FALLBACK_CACHE_TTL",
        "LIVE_SEARCH_CACHE_TTL",
    ):
        assert getattr(cfg, flag) == getattr(b_settings, flag), f"Parity mismatch for {flag}"


def test_discovery_config_env_overrides(monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setenv("ERROR_CACHE_TTL", "15")
    monkeypatch.setenv("ENABLE_ZENODO_CONNECTOR", "1")
    cfg = get_discovery_config()
    assert cfg.DEMO_MODE is True
    assert cfg.ERROR_CACHE_TTL == 15
    assert cfg.ENABLE_ZENODO_CONNECTOR is True


def test_models_serialization_and_bounds():
    paper = PaperResult(
        id="2008.08692v2",
        title="CARE-GNN for Camouflaged Fraud Detection",
        authors=["Yingtong Dou"],
        pdf_url="https://arxiv.org/pdf/2008.08692.pdf",
        source="arXiv",
        arxiv_id="2008.08692",
        relevance_score=0.91,
        ranking_reasons=["lexical_match=0.88", "has_oa_pdf"],
        has_oa_pdf=True,
        provenance=["arXiv", "OpenAlex"],
    )
    assert paper.model_dump()["relevance_score"] == 0.91

    with pytest.raises(ValidationError):
        PaperResult(id="x", title="y", relevance_score=1.5)

    ds = DatasetResult(
        dataset_id="mlg-ulb/creditcardfraud",
        title="Credit Card Fraud Detection",
        size_mb=66.0,
        usability_score=0.85,
        formats=["csv", "parquet"],
        task_types=["classification"],
        schema=[{"name": "Amount", "dtype": "float64"}],
        relevance_score=0.95,
        ranking_reasons=["topic_match=1.0", "tabular_format"],
    )
    dumped = ds.model_dump(by_alias=True)
    assert dumped["schema"] == [{"name": "Amount", "dtype": "float64"}]

    with pytest.raises(ValidationError):
        DatasetResult(dataset_id="a/b", title="bad", usability_score=1.2)

    env = SearchEnvelope(
        items=[paper],
        sources=[SearchSourceStatus(source="arXiv", status="ok", result_count=1)],
        degraded=False,
        warnings=[],
        query="gnn fraud",
    )
    assert env.sources[0].status == "ok"

    plan = QueryPlan(
        intent="both",
        concepts=[QueryConcept(term="gnn", synonyms=["graph neural network"])],
        clean_query="gnn fraud",
        expanded_query="graph neural network fraud detection",
        query_variants=["gnn fraud", "graph neural network fraud detection"],
    )
    assert plan.concepts[0].term == "gnn"

    insight = PaperInsight(
        pdf_url="https://arxiv.org/pdf/2008.08692.pdf",
        status="success",
        excerpts=[PaperExcerpt(page=2, section="Methodology", text="Label-aware similarity measure.", score=2.5)],
    )
    assert insight.excerpts[0].page == 2

    telem = DiscoveryTelemetry(
        query_hash="abcdef1234",
        source_latencies_ms={"arXiv": 42.1},
        source_statuses={"arXiv": "ok"},
        cache_hits=1,
    )
    assert telem.cache_hits == 1


def test_sse_events_backward_compatible_and_enriched():
    from backend.app.schemas.events import ToolResultEvent, CompleteEvent

    # Legacy payloads remain valid with defaults None
    tr_legacy = ToolResultEvent(tool="search_academic_papers", result=[])
    assert tr_legacy.source_statuses is None
    assert tr_legacy.degraded is None

    # Enriched SSE payloads validate cleanly [P5.1]
    tr_rich = ToolResultEvent(
        tool="find_kaggle_datasets",
        result=[],
        source_statuses=[{"source": "Kaggle", "status": "skipped", "result_count": 0}],
        degraded=True,
        warnings=["Kaggle search skipped because API credentials are not configured."],
    )
    assert tr_rich.degraded is True
    assert tr_rich.warnings

    comp = CompleteEvent(
        session_id="sess_1",
        source_statuses=[{"source": "arXiv", "status": "ok"}],
        degraded=False,
        warnings=[],
        paper_insights=[{"pdf_url": "https://arxiv.org/pdf/2008.08692.pdf", "status": "success"}],
    )
    assert comp.paper_insights and comp.source_statuses


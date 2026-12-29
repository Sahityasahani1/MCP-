"""Dependency-injection unit tests for [P3.0] DiscoveryService boundary."""

import asyncio
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = PROJECT_ROOT / "mcp_server"
if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

from services.discovery_service import DiscoveryService
from tools.connectors import ConnectorRegistry
from tools.discovery_models import SearchEnvelope, SearchSourceStatus


def test_discovery_service_dependency_injection_and_isolation():
    def fake_arxiv(query, max_results=10, **kwargs):
        return SearchEnvelope(
            items=[{"id": "2008.08692", "title": "CARE-GNN Fraud", "pdf_url": "https://arxiv.org/pdf/2008.08692.pdf", "source": "arXiv"}],
            sources=[SearchSourceStatus(source="arXiv", status="ok", result_count=1)],
            query=query,
        )

    def fake_openalex(query, max_results=10, **kwargs):
        raise RuntimeError("Simulated OpenAlex outage")

    def fake_kaggle(query, max_results=10, **kwargs):
        return SearchEnvelope(
            items=[{"dataset_id": "mlg-ulb/creditcardfraud", "title": "Credit Card Fraud", "source": "Kaggle"}],
            sources=[SearchSourceStatus(source="Kaggle", status="ok", result_count=1)],
            query=query,
        )

    def fake_hf(query, max_results=10, **kwargs):
        return SearchEnvelope(
            items=[],
            sources=[SearchSourceStatus(source="Hugging Face", status="zero_results")],
            query=query,
        )

    svc = DiscoveryService(
        arxiv_searcher=fake_arxiv,
        openalex_searcher=fake_openalex,
        kaggle_searcher=fake_kaggle,
        hf_searcher=fake_hf,
        registry=ConnectorRegistry([]),
    )

    out = asyncio.run(svc.discover_async("Find papers and datasets on gnn fraud"))
    assert len(out["papers"]) == 1
    assert out["papers"][0]["id"] == "2008.08692"
    assert len(out["datasets"]) == 1
    assert out["degraded"] is True
    assert any(s["source"] == "OpenAlex" and s["status"] == "error" for s in out["source_statuses"])

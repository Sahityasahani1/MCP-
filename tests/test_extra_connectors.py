"""Fixture tests for [P2.6] connector plugin registry, OpenML, and UCI connectors."""

import json
import sys
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = PROJECT_ROOT / "mcp_server"
if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

from conftest import load_discovery_fixture
from tools.connectors import (
    ConnectorRegistry,
    OpenMLConnector,
    UCIConnector,
    ZenodoConnector,
    DataGovConnector,
    PapersWithCodeStubConnector,
    build_default_connector_registry,
)
import tools.connectors.openml_connector as openml_mod
import tools.connectors.uci_connector as uci_mod
import tools.connectors.optional_connectors as opt_mod


class _BrokenConnector:
    source_name = "BrokenRegistry"

    def enabled(self) -> bool:
        return True

    def search(self, query, max_results=10, filters=None, use_cache=True):
        raise RuntimeError("Upstream 500 exploded")


class _Resp:
    def __init__(self, obj):
        self._b = json.dumps(obj).encode("utf-8")

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_openml_and_uci_connectors_with_fault_isolation(isolated_query_cache):
    openml_raw = load_discovery_fixture("openml_datasets.json")
    uci_raw = load_discovery_fixture("uci_datasets.json")

    def fake_urlopen(req, timeout=10):
        u = req.full_url
        if "openml.org" in u:
            return _Resp(openml_raw)
        if "archive.ics.uci.edu" in u:
            return _Resp(uci_raw)
        raise AssertionError(f"Unexpected URL: {u}")

    reg = ConnectorRegistry([OpenMLConnector(), UCIConnector(), _BrokenConnector()])
    with patch.object(openml_mod, "global_cache", isolated_query_cache), \
         patch.object(uci_mod, "global_cache", isolated_query_cache), \
         patch("urllib.request.urlopen", side_effect=fake_urlopen):
        env = reg.search_all("credit card classification", max_results_per_source=5, filters={"task_type": "classification"})

    ids = {d["dataset_id"] for d in env.items}
    assert "openml:1597" in ids
    assert "uci:350" in ids
    assert "openml:44025" not in ids  # Regression excluded by classification filter
    assert env.degraded is True
    assert any(s.source == "BrokenRegistry" and s.status == "error" for s in env.sources)
    assert any(s.source == "OpenML" and s.status == "ok" for s in env.sources)
    assert any(s.source == "UCI" and s.status == "ok" for s in env.sources)


def test_optional_zenodo_datagov_and_pwc_stub_disabled_by_default_and_enabled_with_fixtures(
    isolated_query_cache, monkeypatch
):
    monkeypatch.delenv("ENABLE_ZENODO_CONNECTOR", raising=False)
    monkeypatch.delenv("ENABLE_DATAGOV_CONNECTOR", raising=False)
    monkeypatch.delenv("ENABLE_PWC_CONNECTOR", raising=False)

    reg_default = ConnectorRegistry([ZenodoConnector(), DataGovConnector(), PapersWithCodeStubConnector()])
    env_off = reg_default.search_all("battery degradation")
    assert env_off.items == []
    assert all(s.status == "skipped" for s in env_off.sources)

    monkeypatch.setenv("ENABLE_ZENODO_CONNECTOR", "true")
    monkeypatch.setenv("ENABLE_DATAGOV_CONNECTOR", "true")
    monkeypatch.setenv("ENABLE_PWC_CONNECTOR", "true")

    zen_raw = load_discovery_fixture("zenodo_records.json")
    dg_raw = load_discovery_fixture("datagov_datasets.json")

    def fake_urlopen(req, timeout=10):
        u = req.full_url
        if "zenodo.org" in u:
            return _Resp(zen_raw)
        if "catalog.data.gov" in u:
            return _Resp(dg_raw)
        raise AssertionError(f"Unexpected URL: {u}")

    with patch.object(opt_mod, "global_cache", isolated_query_cache), \
         patch("urllib.request.urlopen", side_effect=fake_urlopen):
        env_on = reg_default.search_all("battery hospital", max_results_per_source=5)

    ids = {d["dataset_id"] for d in env_on.items}
    assert "zenodo:1092341" in ids
    assert "us-hospital-readmission-metrics" in ids
    assert any(s.source == "PapersWithCode" and s.status == "skipped" for s in env_on.sources)
    assert build_default_connector_registry().list_connectors()


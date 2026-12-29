"""Shared pytest configuration and offline discovery fixture helpers [P0.2]."""

import json
import os
import socket
import sys
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = PROJECT_ROOT / "mcp_server"
BACKEND_DIR = PROJECT_ROOT / "backend"
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "discovery"

for p in (str(MCP_DIR), str(BACKEND_DIR), str(PROJECT_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)


def is_live_search_enabled() -> bool:
    """Live HTTP search tests run only when RUN_LIVE_SEARCH_TESTS=1."""
    return os.getenv("RUN_LIVE_SEARCH_TESTS", "").strip() == "1"


def load_discovery_fixture(filename: str) -> Any:
    """Loads a JSON, XML, or binary fixture from tests/fixtures/discovery/."""
    path = (FIXTURES_DIR / filename).resolve()
    if not path.exists() or FIXTURES_DIR.resolve() not in path.parents:
        raise FileNotFoundError(f"Fixture not found: {filename}")
    if path.suffix.lower() == ".json":
        return json.loads(path.read_text(encoding="utf-8"))
    if path.suffix.lower() == ".pdf":
        return path.read_bytes()
    return path.read_text(encoding="utf-8")


@pytest.fixture
def discovery_fixture_loader():
    """Returns callable loader for tests/fixtures/discovery artifacts."""
    return load_discovery_fixture


@pytest.fixture
def isolated_query_cache(tmp_path, monkeypatch):
    """Provides a clean per-test SQLite TTL QueryCache without mutating repo cache DB."""
    from tools.cache import QueryCache

    test_cache = QueryCache(db_path=tmp_path / "test_query_cache.db")
    import tools.cache as cache_mod
    monkeypatch.setattr(cache_mod, "global_cache", test_cache)
    return test_cache


@pytest.fixture
def block_live_http(monkeypatch):
    """Fails fast if tested code attempts external HTTP/HTTPS calls while offline."""
    if is_live_search_enabled():
        return

    def _forbid_urlopen(req, *args, **kwargs):
        url = getattr(req, "full_url", str(req))
        raise RuntimeError(f"Live network blocked during offline test: {url}")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_urlopen)

    try:
        import requests
        def _forbid_requests(*args, **kwargs):
            raise RuntimeError(f"Live requests HTTP blocked during offline test: {args}")
        monkeypatch.setattr(requests.Session, "request", _forbid_requests)
    except ImportError:
        pass


def validate_fixture_schemas() -> dict:
    """Sanity checks all recorded discovery fixtures for schema completeness."""
    atom_xml = load_discovery_fixture("arxiv_atom.xml")
    root = ET.fromstring(atom_xml)
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    arxiv_entries = root.findall("atom:entry", ns)

    oa_works = load_discovery_fixture("openalex_works.json")
    oa_empty = load_discovery_fixture("openalex_empty.json")
    hf_items = load_discovery_fixture("hf_datasets.json")
    kaggle_items = load_discovery_fixture("kaggle_datasets.json")
    openml_items = load_discovery_fixture("openml_datasets.json")["data"]["dataset"]
    uci_items = load_discovery_fixture("uci_datasets.json")

    assert len(arxiv_entries) >= 5
    assert len(oa_works.get("results", [])) >= 4
    assert oa_empty.get("results") == []
    assert len(hf_items) >= 5
    assert len(kaggle_items) >= 3
    assert len(openml_items) >= 2
    assert len(uci_items) >= 2

    return {
        "arxiv_entries": len(arxiv_entries),
        "openalex_works": len(oa_works["results"]),
        "hf_datasets": len(hf_items),
        "kaggle_datasets": len(kaggle_items),
        "openml_datasets": len(openml_items),
        "uci_datasets": len(uci_items),
    }

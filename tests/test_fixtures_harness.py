"""Verification tests for [P0.2] offline discovery fixtures & zero-HTTP guard."""

import urllib.request
import pytest
from pypdf import PdfReader
import io
from conftest import load_discovery_fixture, validate_fixture_schemas, is_live_search_enabled


def test_fixture_schemas_valid():
    counts = validate_fixture_schemas()
    assert counts["arxiv_entries"] >= 5
    assert counts["openalex_works"] >= 4
    assert counts["hf_datasets"] >= 5


def test_pdf_fixtures_parse_with_pypdf():
    gnn_bytes = load_discovery_fixture("sample_paper_gnn.pdf")
    reader = PdfReader(io.BytesIO(gnn_bytes))
    assert len(reader.pages) == 3
    full_text = "\n".join((p.extract_text() or "") for p in reader.pages)
    assert "CARE-GNN" in full_text
    assert "Methodology" in full_text

    scanned_bytes = load_discovery_fixture("sample_scanned_empty.pdf")
    scanned_reader = PdfReader(io.BytesIO(scanned_bytes))
    assert len(scanned_reader.pages) == 1
    assert (scanned_reader.pages[0].extract_text() or "").strip() == ""


def test_offline_network_guard_blocks_external_http(block_live_http):
    assert not is_live_search_enabled()
    with pytest.raises(RuntimeError, match="Live network blocked"):
        urllib.request.urlopen("https://api.openalex.org/works?search=test")

"""Offline PDF extraction, section detection, scanned fallback & OCR hook tests [P4.2]."""

import io
import socket
import sys
import zlib
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = PROJECT_ROOT / "mcp_server"
if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

from conftest import load_discovery_fixture
import tools.pdf_reader_tool as pdf_mod


class _MockHTTPResp:
    def __init__(self, headers: dict, body: bytes):
        self.status = 200
        self.headers = headers
        self._stream = io.BytesIO(body)

    def read(self, n: int = -1):
        return self._stream.read(n)

    def close(self):
        pass


def test_section_aware_extraction_from_multipage_fixture(isolated_query_cache):
    public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("128.84.21.199", 443))]
    pdf_bytes = load_discovery_fixture("sample_paper_gnn.pdf")

    with patch("socket.getaddrinfo", return_value=public_dns), \
         patch.object(pdf_mod, "_open_single_hop_no_redirect", return_value=_MockHTTPResp({"Content-Type": "application/pdf"}, pdf_bytes)), \
         patch.object(pdf_mod, "global_cache", isolated_query_cache):
        res = pdf_mod.extract_paper_insights(
            "https://arxiv.org/pdf/2008.08692.pdf",
            focus_query="Methodology focal loss fraud",
        )
        assert res["status"] == "success"
        assert res["extraction_method"] in ("pypdf", "pymupdf", "fallback_stream")
        assert res["pages_scanned"] == 3
        assert res["cited_excerpts"]
        first = res["cited_excerpts"][0]
        assert first["page"] >= 1
        assert first["section"] in ("Abstract", "Introduction", "Methodology", "Experiments", "Results", "Limitations", "Conclusion", "General")


def test_scanned_empty_pdf_returns_partial_unless_ocr_enabled(isolated_query_cache, monkeypatch):
    public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("128.84.21.199", 443))]
    scanned_bytes = load_discovery_fixture("sample_scanned_empty.pdf")

    monkeypatch.setenv("ENABLE_PDF_OCR", "false")
    with patch("socket.getaddrinfo", return_value=public_dns), \
         patch.object(pdf_mod, "_open_single_hop_no_redirect", return_value=_MockHTTPResp({"Content-Type": "application/pdf"}, scanned_bytes)), \
         patch.object(pdf_mod, "global_cache", isolated_query_cache):
        partial = pdf_mod.extract_paper_insights("https://arxiv.org/pdf/2402.01234.pdf", focus_query="anomaly detection")
        assert partial["status"] == "partial"
        assert partial["extraction_method"] == "none"
        assert partial["excerpts"] == []
        assert partial["warnings"]

    monkeypatch.setenv("ENABLE_PDF_OCR", "true")
    with patch("socket.getaddrinfo", return_value=public_dns), \
         patch.object(pdf_mod, "_open_single_hop_no_redirect", return_value=_MockHTTPResp({"Content-Type": "application/pdf"}, scanned_bytes)), \
         patch.object(pdf_mod, "global_cache", isolated_query_cache):
        ocr_res = pdf_mod.extract_paper_insights(
            "https://arxiv.org/pdf/2402.01234.pdf",
            focus_query="federated anomaly",
            ocr_fn=lambda _b: "Methodology: Federated anomaly detection trains EHR encoders privately across hospitals.",
        )
        assert ocr_res["status"] == "success"
        assert ocr_res["extraction_method"] == "ocr"
        assert any("federated" in ex.lower() for ex in ocr_res["excerpts"])


def test_fallback_extractor_filters_binary_garbage_streams():
    binary_stream = zlib.compress(b"\x00\x01\x02\x03\xfe\xffBinaryFontGlyphData")
    fake_pdf = b"%PDF-1.4\nstream\n" + binary_stream + b"\nendstream\n%%EOF"
    extracted = pdf_mod._fallback_extract_pdf_text(fake_pdf)
    assert extracted == ""

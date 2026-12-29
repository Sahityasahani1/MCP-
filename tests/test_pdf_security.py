"""Security & SSRF hardening tests for [P1.7] pdf_reader_tool.py."""

import io
import socket
import sys
from pathlib import Path
from unittest.mock import patch
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = PROJECT_ROOT / "mcp_server"
if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

from conftest import load_discovery_fixture
import tools.pdf_reader_tool as pdf_mod


class _MockHTTPResp:
    def __init__(self, status: int, headers: dict, body: bytes = b""):
        self.status = status
        self.headers = headers
        self._stream = io.BytesIO(body)

    def getcode(self):
        return self.status

    def read(self, n: int = -1):
        return self._stream.read(n)

    def close(self):
        pass


def test_blocks_non_https_and_disallowed_domains():
    with pytest.raises(ValueError, match="HTTPS"):
        pdf_mod.validate_academic_pdf_url("http://arxiv.org/pdf/2008.08692.pdf")

    with pytest.raises(ValueError, match="allowlist"):
        pdf_mod.validate_academic_pdf_url("https://evil.example.com/payload.pdf")

    with pytest.raises(ValueError, match="credentials"):
        pdf_mod.validate_academic_pdf_url("https://user:pass@arxiv.org/pdf/2008.08692.pdf")


@pytest.mark.parametrize("bad_ip", ["127.0.0.1", "10.0.0.5", "172.16.0.9", "192.168.1.10", "169.254.169.254", "::1"])
def test_blocks_private_loopback_linklocal_resolved_ips(bad_ip):
    fake_addrinfo = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (bad_ip, 443))]
    with patch("socket.getaddrinfo", return_value=fake_addrinfo):
        with pytest.raises(ValueError, match="SSRF guard blocked non-public resolved IP"):
            pdf_mod.validate_academic_pdf_url("https://arxiv.org/pdf/2008.08692.pdf", resolve_dns=True)


def test_blocks_redirect_escape_to_disallowed_or_private_host():
    public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("128.84.21.199", 443))]
    private_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443))]

    # Redirect to evil domain MUST fail
    with patch("socket.getaddrinfo", return_value=public_dns):
        with patch.object(
            pdf_mod,
            "_open_single_hop_no_redirect",
            return_value=_MockHTTPResp(302, {"Location": "https://evil-internal.com/secret.pdf"}),
        ):
            with pytest.raises(ValueError, match="allowlist"):
                pdf_mod._fetch_pdf_bytes_safely("https://arxiv.org/pdf/2008.08692.pdf")

    # Redirect to allowlisted domain whose DNS resolves to IMDS private IP MUST fail
    dns_side_effect = [public_dns, private_dns]
    with patch("socket.getaddrinfo", side_effect=dns_side_effect):
        with patch.object(
            pdf_mod,
            "_open_single_hop_no_redirect",
            return_value=_MockHTTPResp(302, {"Location": "https://export.arxiv.org/pdf/2008.08692.pdf"}),
        ):
            with pytest.raises(ValueError, match="SSRF guard blocked non-public"):
                pdf_mod._fetch_pdf_bytes_safely("https://arxiv.org/pdf/2008.08692.pdf")


def test_rejects_wrong_content_type_and_oversize_and_extracts_fixture(isolated_query_cache):
    public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("128.84.21.199", 443))]
    pdf_bytes = load_discovery_fixture("sample_paper_gnn.pdf")

    with patch("socket.getaddrinfo", return_value=public_dns):
        # 1. HTML error page masquerading as PDF
        with patch.object(
            pdf_mod,
            "_open_single_hop_no_redirect",
            return_value=_MockHTTPResp(200, {"Content-Type": "text/html; charset=utf-8"}, b"<html>blocked</html>"),
        ):
            with pytest.raises(ValueError, match="non-PDF Content-Type"):
                pdf_mod._fetch_pdf_bytes_safely("https://arxiv.org/pdf/2008.08692.pdf")

        # 2. Oversize Content-Length (> 20 MB)
        with patch.object(
            pdf_mod,
            "_open_single_hop_no_redirect",
            return_value=_MockHTTPResp(
                200,
                {"Content-Type": "application/pdf", "Content-Length": str(25 * 1024 * 1024)},
                b"%PDF-1.4",
            ),
        ):
            with pytest.raises(ValueError, match="20 MB"):
                pdf_mod._fetch_pdf_bytes_safely("https://arxiv.org/pdf/2008.08692.pdf")

        # 3. Valid PDF fixture succeeds & caches in isolated pdf namespace
        with patch.object(
            pdf_mod,
            "_open_single_hop_no_redirect",
            return_value=_MockHTTPResp(200, {"Content-Type": "application/pdf"}, pdf_bytes),
        ):
            with patch.object(pdf_mod, "global_cache", isolated_query_cache):
                res = pdf_mod.extract_paper_insights(
                    "https://arxiv.org/pdf/2008.08692.pdf",
                    focus_query="similarity focal loss methodology",
                )
                assert res["status"] == "success"
                assert res["pages_scanned"] == 3
                assert res["excerpts"]
                assert any("similarity" in ex.lower() or "focal" in ex.lower() for ex in res["excerpts"])
                assert isolated_query_cache.get("pdf_url_status", {"url": "https://arxiv.org/pdf/2008.08692.pdf"}, namespace="pdf")["verified"] is True


def test_expanded_oa_allowlist_permits_verified_academic_repositories():
    for url in (
        "https://pmc.ncbi.nlm.nih.gov/articles/PMC1234567/pdf/main.pdf",
        "https://openreview.net/pdf?id=abc123",
        "https://link.springer.com/content/pdf/10.1007/s00521-024-0001.pdf",
        "https://www.mdpi.com/2076-3417/14/1/10/pdf",
        "https://www.nature.com/articles/s41586-024-00001-0.pdf",
        "https://aclanthology.org/2024.acl-long.1.pdf",
    ):
        assert pdf_mod.validate_academic_pdf_url(url, resolve_dns=False) == url

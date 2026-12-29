"""Academic Paper PDF Insight Extractor (SSRF-Hardened + SQLite TTL Cached) [P1.7].

Fetches open-access PDFs exclusively from verified academic repositories,
disables automatic HTTP redirects to validate every hop against HTTPS, domain allowlist,
and non-private resolved DNS IPs, enforces Content-Type and 20 MB download caps,
and caches extracted text safely.
"""

from __future__ import annotations

import io
import ipaddress
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
import zlib
from typing import Any, Dict, List, Set

from .cache import global_cache
from .discovery_config import get_discovery_config

try:
    from pypdf import PdfReader
    HAS_PYPDF = True
except ImportError:
    PdfReader = None
    HAS_PYPDF = False

ALLOWED_PDF_DOMAINS: Set[str] = {
    "arxiv.org",
    "export.arxiv.org",
    "dl.acm.org",
    "aclanthology.org",
    "proceedings.neurips.cc",
    "openaccess.thecvf.com",
    "europepmc.org",
    "biorxiv.org",
    "medrxiv.org",
    "jmlr.org",
}

MAX_REDIRECT_HOPS = 5


def get_allowed_pdf_domains() -> Set[str]:
    """Combines base academic allowlist with optional PDF_ALLOWED_EXTRA_DOMAINS env."""
    cfg = get_discovery_config()
    extra = {d.strip().lower() for d in cfg.PDF_ALLOWED_EXTRA_DOMAINS.split(",") if d.strip()}
    return ALLOWED_PDF_DOMAINS | extra


def _is_forbidden_ip(ip_str: str) -> bool:
    """Returns True if IP address is loopback, private, link-local, reserved, multicast, or unspecified."""
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_reserved
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
        or not ip_obj.is_global
    )


def _resolve_host_ips(hostname: str, port: int = 443) -> List[str]:
    """Resolves hostname to distinct IP strings via system DNS (isolated for test mocking)."""
    infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    ips: List[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr and isinstance(sockaddr, tuple):
            ip_val = str(sockaddr[0]).split("%")[0]
            if ip_val not in ips:
                ips.append(ip_val)
    return ips


def validate_host_is_public(hostname: str, port: int = 443) -> List[str]:
    """Ensures hostname neither is a private/local IP literal nor resolves to any internal IP."""
    host_clean = (hostname or "").strip().strip("[]").lower()
    if not host_clean or host_clean in ("localhost", "localhost.localdomain"):
        raise ValueError(f"SSRF guard blocked forbidden host: '{hostname}'.")

    # Direct IP literal check
    try:
        ipaddress.ip_address(host_clean)
    except ValueError:
        pass
    else:
        raise ValueError(f"SSRF guard forbids direct IP literal URLs: '{host_clean}'.")

    ips = _resolve_host_ips(host_clean, port)
    if not ips:
        raise ValueError(f"Could not resolve hostname '{host_clean}'.")
    for ip_str in ips:
        if _is_forbidden_ip(ip_str):
            raise ValueError(f"SSRF guard blocked non-public resolved IP '{ip_str}' for host '{host_clean}'.")
    return ips


def validate_academic_pdf_url(pdf_url: str, resolve_dns: bool = False) -> str:
    """Enforces HTTPS, valid host, and academic repository allowlist (plus optional public DNS check)."""
    clean = (pdf_url or "").strip()
    parsed = urllib.parse.urlparse(clean)
    if parsed.scheme != "https":
        raise ValueError("PDF URL must use HTTPS.")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("PDF URL missing hostname.")
    if parsed.username or parsed.password:
        raise ValueError("PDF URL must not include embedded credentials.")

    allowed_domains = get_allowed_pdf_domains()
    if not any(host == dom or host.endswith(f".{dom}") for dom in allowed_domains):
        raise ValueError(f"Domain '{host}' is not in the verified academic repository allowlist.")

    if resolve_dns:
        validate_host_is_public(host, port=parsed.port or 443)
    return clean


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Prevents urllib from following HTTP redirects automatically."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _open_single_hop_no_redirect(url: str, timeout: float):
    """Performs a single HTTP GET without auto-following redirects, returning (status, headers, stream)."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "AMRA-Research-Agent/3.0",
            "Accept": "application/pdf",
        },
    )
    opener = urllib.request.build_opener(_NoRedirectHandler())
    try:
        return opener.open(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code in (301, 302, 303, 307, 308):
            return exc
        raise


def _fetch_pdf_bytes_safely(
    pdf_url: str,
    max_bytes: Optional[int] = None,
    timeout: Optional[float] = None,
) -> bytes:
    """Downloads PDF bytes after strict hop-by-hop redirect, DNS SSRF, Content-Type, and size checks."""
    cfg = get_discovery_config()
    size_limit = max_bytes if max_bytes is not None else cfg.PDF_MAX_BYTES
    req_timeout = timeout if timeout is not None else min(15.0, max(5.0, cfg.SEARCH_TIMEOUT_SECONDS))

    current_url = validate_academic_pdf_url(pdf_url, resolve_dns=True)
    resp = None
    for _hop in range(MAX_REDIRECT_HOPS + 1):
        resp = _open_single_hop_no_redirect(current_url, timeout=req_timeout)
        status_code = getattr(resp, "status", None) or (resp.getcode() if hasattr(resp, "getcode") else 200)
        if status_code in (301, 302, 303, 307, 308):
            location = resp.headers.get("Location") or resp.headers.get("location")
            try:
                resp.close()
            except Exception:
                pass
            if not location:
                raise ValueError("HTTP redirect response missing Location header.")
            next_url = urllib.parse.urljoin(current_url, location.strip())
            current_url = validate_academic_pdf_url(next_url, resolve_dns=True)
            continue
        break
    else:
        raise ValueError(f"Exceeded maximum PDF redirect hops ({MAX_REDIRECT_HOPS}).")

    try:
        content_type = (resp.headers.get("Content-Type") or resp.headers.get("content-type") or "").lower()
        if "application/pdf" not in content_type:
            raise ValueError(f"Rejected upstream resource with non-PDF Content-Type: '{content_type or 'unknown'}'.")

        content_len_hdr = resp.headers.get("Content-Length") or resp.headers.get("content-length")
        if content_len_hdr:
            try:
                if int(content_len_hdr) > size_limit:
                    raise ValueError("PDF Content-Length exceeds 20 MB download safety ceiling.")
            except ValueError as ve:
                if "ceiling" in str(ve):
                    raise

        buf = bytearray()
        while chunk := resp.read(256 * 1024):
            buf.extend(chunk)
            if len(buf) > size_limit:
                raise ValueError("PDF exceeds 20 MB download safety ceiling.")
        return bytes(buf)
    finally:
        try:
            resp.close()
        except Exception:
            pass


def _fallback_extract_pdf_text(raw_bytes: bytes) -> str:
    """Lightweight pure-Python PDF text extraction fallback when pypdf is not installed."""
    chunks: List[str] = []
    for m in re.finditer(rb"stream[\r\n]+(.*?)[\r\n]+endstream", raw_bytes, re.DOTALL):
        stream_data = m.group(1)
        try:
            decompressed = zlib.decompress(stream_data)
        except Exception:
            decompressed = stream_data
        for lit in re.finditer(rb"\(([^()]{3,300})\)\s*Tj", decompressed):
            try:
                text = lit.group(1).decode("latin-1", errors="ignore")
                clean = re.sub(r"[^a-zA-Z0-9\s.,;:%()\-/]", " ", text)
                clean = re.sub(r"\s+", " ", clean).strip()
                if len(clean) >= 4:
                    chunks.append(clean)
            except Exception:
                continue
        if len(" ".join(chunks)) > 12000:
            break
    return " ".join(chunks)[:15000]


def extract_paper_insights(
    pdf_url: str,
    focus_query: str = "",
    max_excerpts: int = 4,
    use_cache: bool = True,
) -> Dict[str, Any]:
    """Downloads an academic PDF safely and returns structured method/metric excerpts."""
    safe_url = validate_academic_pdf_url(pdf_url, resolve_dns=False)
    cache_params = {"url": safe_url}

    full_text = ""
    page_count = 0
    if use_cache:
        cached = global_cache.get("pdf_text", cache_params, namespace="pdf")
        if cached and isinstance(cached, dict):
            full_text = cached.get("text", "")
            page_count = cached.get("pages", 0)

    if not full_text:
        raw_bytes = _fetch_pdf_bytes_safely(safe_url)
        if HAS_PYPDF and PdfReader is not None:
            reader = PdfReader(io.BytesIO(raw_bytes))
            page_count = len(reader.pages)
            texts = []
            cfg = get_discovery_config()
            for p in reader.pages[: cfg.PDF_MAX_PAGES]:
                t = p.extract_text() or ""
                if t:
                    texts.append(re.sub(r"\s+", " ", t).strip())
            full_text = "\n".join(texts)[: cfg.PDF_MAX_CHARS]
        else:
            full_text = _fallback_extract_pdf_text(raw_bytes)
            page_count = max(1, full_text.count("\n") + 1) if full_text else 0

        if use_cache and full_text:
            cfg = get_discovery_config()
            global_cache.set(
                "pdf_text",
                cache_params,
                {"text": full_text, "pages": page_count},
                ttl_seconds=cfg.PDF_CACHE_TTL,
                namespace="pdf",
                source_status="ok",
            )

    terms = [w for w in re.findall(r"\w+", (focus_query or "").lower()) if len(w) > 2]
    paragraphs = [p.strip() for p in re.split(r"(?<=[.!?])\s+(?=[A-Z])|\n+", full_text) if len(p.strip()) > 40]
    scored = []
    for p in paragraphs[:150]:
        p_low = p.lower()
        score = sum(1 for t in terms if t in p_low) if terms else 1
        scored.append((score, p[:500]))
    scored.sort(key=lambda x: x[0], reverse=True)
    top_excerpts = [text for _, text in scored[:max_excerpts]]

    return {
        "status": "success" if full_text else "partial",
        "pdf_url": safe_url,
        "pages_scanned": page_count,
        "extracted_chars": len(full_text),
        "excerpts": top_excerpts,
        "summary_snippet": full_text[:600],
    }

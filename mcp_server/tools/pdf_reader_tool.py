"""Academic Paper PDF Insight Extractor (SSRF-Hardened + SQLite TTL Cached).

Fetches open-access PDFs exclusively from verified academic repositories
(arXiv, OpenAlex OA, NeurIPS, ACL, ACM, BioRxiv), enforces a 20 MB download limit,
extracts clean passages with pypdf (or zlib/text fallback), and caches results.
"""

import io
import re
import urllib.parse
import urllib.request
import zlib
from typing import Dict, Any, List
from .cache import global_cache

try:
    from pypdf import PdfReader
    HAS_PYPDF = True
except ImportError:
    PdfReader = None
    HAS_PYPDF = False

ALLOWED_PDF_DOMAINS = {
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


def validate_academic_pdf_url(pdf_url: str) -> str:
    """Enforces HTTPS and domain allowlist to eliminate SSRF risks."""
    clean = (pdf_url or "").strip()
    parsed = urllib.parse.urlparse(clean)
    if parsed.scheme != "https":
        raise ValueError("PDF URL must use HTTPS.")
    host = (parsed.hostname or "").lower()
    if not any(host == dom or host.endswith(f".{dom}") for dom in ALLOWED_PDF_DOMAINS):
        raise ValueError(f"Domain '{host}' is not in the verified academic repository allowlist.")
    return clean


def _fallback_extract_pdf_text(raw_bytes: bytes) -> str:
    """Lightweight pure-Python PDF text extraction fallback when pypdf is not installed."""
    chunks: List[str] = []
    # Scan compressed streams first
    for m in re.finditer(rb"stream[\r\n]+(.*?)[\r\n]+endstream", raw_bytes, re.DOTALL):
        stream_data = m.group(1)
        try:
            decompressed = zlib.decompress(stream_data)
        except Exception:
            decompressed = stream_data
        # Extract literal strings inside PDF TJ/Tj text operators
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
    safe_url = validate_academic_pdf_url(pdf_url)
    cache_params = {"url": safe_url}

    full_text = ""
    page_count = 0
    if use_cache:
        cached = global_cache.get("pdf_text", cache_params)
        if cached and isinstance(cached, dict):
            full_text = cached.get("text", "")
            page_count = cached.get("pages", 0)

    if not full_text:
        req = urllib.request.Request(safe_url, headers={"User-Agent": "AMRA-Research-Agent/3.0"})
        max_bytes = 20 * 1024 * 1024
        buf = bytearray()
        with urllib.request.urlopen(req, timeout=12) as resp:
            while chunk := resp.read(256 * 1024):
                buf.extend(chunk)
                if len(buf) > max_bytes:
                    raise ValueError("PDF exceeds 20 MB download safety ceiling.")

        raw_bytes = bytes(buf)
        if HAS_PYPDF and PdfReader is not None:
            reader = PdfReader(io.BytesIO(raw_bytes))
            page_count = len(reader.pages)
            texts = []
            for p in reader.pages[:12]:
                t = p.extract_text() or ""
                if t:
                    texts.append(re.sub(r"\s+", " ", t).strip())
            full_text = "\n".join(texts)[:25000]
        else:
            full_text = _fallback_extract_pdf_text(raw_bytes)
            page_count = max(1, full_text.count("\n") + 1) if full_text else 0

        if use_cache and full_text:
            global_cache.set("pdf_text", cache_params, {"text": full_text, "pages": page_count}, ttl_seconds=86400 * 7)

    # Rank excerpts by focus_query keyword overlap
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

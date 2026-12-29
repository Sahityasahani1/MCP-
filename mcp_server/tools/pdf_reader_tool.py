"""Academic Paper PDF Retrieval & Section-Cited BM25 Extractor [P1.7 / P4.1 / P4.2 / P4.3].

Features:
- SSRF-hardened HTTPS + academic domain allowlist + hop-by-hop redirect & public DNS guards.
- Short verified-URL status caching alongside long-lived SQLite PDF extraction cache.
- Optional PyMuPDF / pypdf extraction with section-heading detection, page citations,
  hardened pure-Python stream fallback, and feature-flagged OCR hook.
- BM25 / TF-IDF chunk ranking (~300-600 chars) + optional cached embedding rerank.
"""

from __future__ import annotations

import hashlib
import io
import ipaddress
import math
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
import zlib
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from .cache import global_cache, normalize_query_text
from .discovery_config import get_discovery_config
from .discovery_models import PaperExcerpt

try:
    import fitz  # PyMuPDF (optional)
    HAS_PYMUPDF = True
except ImportError:
    fitz = None
    HAS_PYMUPDF = False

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
    "proceedings.mlr.press",
    "openaccess.thecvf.com",
    "openreview.net",
    "europepmc.org",
    "pmc.ncbi.nlm.nih.gov",
    "ncbi.nlm.nih.gov",
    "biorxiv.org",
    "medrxiv.org",
    "jmlr.org",
    "link.springer.com",
    "mdpi.com",
    "www.mdpi.com",
    "nature.com",
    "www.nature.com",
    "ieeexplore.ieee.org",
    "journals.plos.org",
    "www.frontiersin.org",
}

MAX_REDIRECT_HOPS = 5

_SECTION_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    ("Abstract", re.compile(r"^\s*(?:0+\.?\s*)?abstract\b", re.IGNORECASE)),
    ("Introduction", re.compile(r"^\s*(?:1\.?\s*|i\.?\s*)?introduction\b", re.IGNORECASE)),
    ("Related Work", re.compile(r"^\s*(?:\d+\.?\s*|[ivx]+\.?\s*)?(?:related work|background|literature review)\b", re.IGNORECASE)),
    ("Methodology", re.compile(r"^\s*(?:\d+\.?\s*|[ivx]+\.?\s*)?(?:method|methods|methodology|approach|architecture|model|framework|proposed)\b", re.IGNORECASE)),
    ("Experiments", re.compile(r"^\s*(?:\d+\.?\s*|[ivx]+\.?\s*)?(?:experiment|experiments|experimental setup|evaluation setup|datasets?)\b", re.IGNORECASE)),
    ("Results", re.compile(r"^\s*(?:\d+\.?\s*|[ivx]+\.?\s*)?(?:results|empirical results|ablation|findings|comparison)\b", re.IGNORECASE)),
    ("Limitations", re.compile(r"^\s*(?:\d+\.?\s*|[ivx]+\.?\s*)?(?:limitation|limitations|discussion|threats to validity)\b", re.IGNORECASE)),
    ("Conclusion", re.compile(r"^\s*(?:\d+\.?\s*|[ivx]+\.?\s*)?(?:conclusion|conclusions|summary|future work)\b", re.IGNORECASE)),
]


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


def check_pdf_url_verified(pdf_url: str) -> Optional[Dict[str, Any]]:
    """Checks domain allowlist + returns cached short-TTL verification status if available."""
    safe_url = validate_academic_pdf_url(pdf_url, resolve_dns=False)
    cached = global_cache.get("pdf_url_status", {"url": safe_url}, namespace="pdf")
    return cached if isinstance(cached, dict) else None


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Prevents urllib from following HTTP redirects automatically."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _open_single_hop_no_redirect(url: str, timeout: float):
    """Performs a single HTTP GET without auto-following redirects, returning response or redirect."""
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
            global_cache.set(
                "pdf_url_status",
                {"url": pdf_url.strip()},
                {"verified": False, "reason": f"non-pdf:{content_type or 'unknown'}"},
                ttl_seconds=300,
                namespace="pdf",
                source_status="error",
            )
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

        global_cache.set(
            "pdf_url_status",
            {"url": pdf_url.strip()},
            {"verified": True, "final_url": current_url, "bytes": len(buf)},
            ttl_seconds=3600,
            namespace="pdf",
            source_status="ok",
        )
        return bytes(buf)
    finally:
        try:
            resp.close()
        except Exception:
            pass


def _is_clean_text_chunk(text: str) -> bool:
    """Rejects binary stream garbage with low printable/alphabetic ratios."""
    if not text or len(text.strip()) < 6:
        return False
    # Reject ASCII control characters except standard whitespace
    if any(ord(ch) < 9 or (13 < ord(ch) < 32) for ch in text):
        return False
    alpha_or_space = sum(1 for ch in text if ch.isalnum() or ch.isspace() or ch in ".,;:%()/-")
    ratio = alpha_or_space / max(1, len(text))
    words = [w for w in text.split() if any(c.isalpha() for c in w)]
    return ratio >= 0.80 and len(words) >= 2


def _fallback_extract_pdf_text(raw_bytes: bytes) -> str:
    """Hardened pure-Python PDF text extraction fallback filtering non-text binary streams [P4.2]."""
    chunks: List[str] = []
    for m in re.finditer(rb"stream[\r\n]+(.*?)[\r\n]+endstream", raw_bytes, re.DOTALL):
        stream_data = m.group(1)
        try:
            decompressed = zlib.decompress(stream_data)
        except Exception:
            decompressed = stream_data
        # Only scan content streams showing text operators (Tj / TJ / BT)
        if b"Tj" not in decompressed and b"TJ" not in decompressed and b"BT" not in decompressed:
            continue
        for lit in re.finditer(rb"\(([^()]{3,350})\)\s*Tj", decompressed):
            try:
                text = lit.group(1).decode("latin-1", errors="ignore")
                clean = re.sub(r"[^a-zA-Z0-9\s.,;:%()\-/]", " ", text)
                clean = re.sub(r"\s+", " ", clean).strip()
                if _is_clean_text_chunk(clean):
                    chunks.append(clean)
            except Exception:
                continue
        if len(" ".join(chunks)) > 12000:
            break
    return " ".join(chunks)[:15000]


def _detect_section_heading(line: str, current_section: str = "General") -> str:
    stripped = (line or "").strip()
    if not stripped or len(stripped) > 85:
        return current_section
    for label, pat in _SECTION_PATTERNS:
        if pat.match(stripped):
            return label
    return current_section


def _extract_pages_and_sections(
    raw_bytes: bytes,
    max_pages: int,
    max_chars: int,
    ocr_fn: Optional[Callable[[bytes], str]] = None,
    grobid_fn: Optional[Callable[[bytes], List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Extracts page- & section-annotated blocks cleanly via optional GROBID/PyMuPDF/pypdf/OCR [P4.2]."""
    cfg = get_discovery_config()
    page_blocks: List[Dict[str, Any]] = []
    method = "none"
    total_pages = 0

    if grobid_fn is not None:
        try:
            g_blocks = grobid_fn(raw_bytes)
            if isinstance(g_blocks, list) and g_blocks:
                return {
                    "blocks": g_blocks,
                    "pages_scanned": max((int(b.get("page", 1)) for b in g_blocks), default=1),
                    "method": "grobid",
                    "warnings": [],
                }
        except Exception:
            pass

    if HAS_PYMUPDF and fitz is not None:
        try:
            doc = fitz.open(stream=raw_bytes, filetype="pdf")
            total_pages = len(doc)
            method = "pymupdf"
            cur_section = "Abstract"
            acc_chars = 0
            for idx, page in enumerate(doc):
                if idx >= max_pages or acc_chars >= max_chars:
                    break
                raw_txt = page.get_text("text") or ""
                lines = [ln.strip() for ln in raw_txt.splitlines() if ln.strip()]
                cleaned_lines: List[str] = []
                for ln in lines:
                    new_sec = _detect_section_heading(ln, cur_section)
                    if new_sec != cur_section:
                        if cleaned_lines:
                            blk = " ".join(cleaned_lines)[: max_chars - acc_chars]
                            page_blocks.append({"page": idx + 1, "section": cur_section, "text": blk})
                            acc_chars += len(blk)
                            cleaned_lines = []
                        cur_section = new_sec
                    cleaned_lines.append(ln)
                if cleaned_lines and acc_chars < max_chars:
                    blk = " ".join(cleaned_lines)[: max_chars - acc_chars]
                    page_blocks.append({"page": idx + 1, "section": cur_section, "text": blk})
                    acc_chars += len(blk)
        except Exception:
            page_blocks = []

    if not page_blocks and HAS_PYPDF and PdfReader is not None:
        try:
            reader = PdfReader(io.BytesIO(raw_bytes))
            total_pages = len(reader.pages)
            method = "pypdf"
            cur_section = "Abstract"
            acc_chars = 0
            for idx, p in enumerate(reader.pages[:max_pages]):
                if acc_chars >= max_chars:
                    break
                raw_txt = p.extract_text() or ""
                lines = [ln.strip() for ln in raw_txt.splitlines() if ln.strip()]
                cleaned_lines: List[str] = []
                for ln in lines:
                    new_sec = _detect_section_heading(ln, cur_section)
                    if new_sec != cur_section:
                        if cleaned_lines:
                            blk = " ".join(cleaned_lines)[: max_chars - acc_chars]
                            if _is_clean_text_chunk(blk):
                                page_blocks.append({"page": idx + 1, "section": cur_section, "text": blk})
                                acc_chars += len(blk)
                            cleaned_lines = []
                        cur_section = new_sec
                    cleaned_lines.append(ln)
                if cleaned_lines and acc_chars < max_chars:
                    blk = re.sub(r"\s+", " ", " ".join(cleaned_lines)).strip()[: max_chars - acc_chars]
                    if _is_clean_text_chunk(blk):
                        page_blocks.append({"page": idx + 1, "section": cur_section, "text": blk})
                        acc_chars += len(blk)
        except Exception:
            page_blocks = []

    if not page_blocks:
        fb_txt = _fallback_extract_pdf_text(raw_bytes)
        if fb_txt:
            method = "fallback_stream"
            total_pages = max(total_pages, 1)
            page_blocks = [{"page": 1, "section": _detect_section_heading(fb_txt[:60], "Abstract"), "text": fb_txt[:max_chars]}]

    warnings: List[str] = []
    extracted_chars = sum(len(b.get("text", "")) for b in page_blocks)
    if extracted_chars < 40:
        if cfg.ENABLE_PDF_OCR and ocr_fn is not None:
            try:
                ocr_txt = (ocr_fn(raw_bytes) or "").strip()
                if ocr_txt:
                    method = "ocr"
                    page_blocks = [{"page": 1, "section": "Abstract", "text": ocr_txt[:max_chars]}]
                    extracted_chars = len(ocr_txt[:max_chars])
            except Exception as exc:
                warnings.append(f"OCR hook failed: {exc}")
        if extracted_chars < 40:
            method = "none"
            warnings.append("Scanned or image-only PDF yielded insufficient extractable text (OCR disabled or empty).")

    return {
        "blocks": page_blocks,
        "pages_scanned": total_pages,
        "method": method,
        "warnings": warnings,
    }


def chunk_page_sections(
    blocks: List[Dict[str, Any]],
    target_min: int = 300,
    target_max: int = 600,
) -> List[Dict[str, Any]]:
    """Splits page/section blocks into ~300-600 character chunks preserving page & section citations [P4.3]."""
    chunks: List[Dict[str, Any]] = []
    for blk in blocks:
        page = max(1, int(blk.get("page", 1)))
        section = str(blk.get("section") or "General")
        text = re.sub(r"\s+", " ", str(blk.get("text") or "")).strip()
        if len(text) < 25:
            continue

        # Also update section dynamically if heading starts inline inside extracted pypdf line-collapsed text
        for label, pat in _SECTION_PATTERNS:
            if pat.search(text[:65]):
                section = label
                break

        if len(text) <= target_max:
            chunks.append({"page": page, "section": section, "text": text})
            continue

        sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])", text)
        buf = ""
        for sent in sentences:
            if not sent:
                continue
            if len(buf) + len(sent) + 1 <= target_max:
                buf = (buf + " " + sent).strip()
            else:
                if len(buf) >= min(60, target_min):
                    chunks.append({"page": page, "section": section, "text": buf})
                    buf = sent[:target_max]
                else:
                    combined = (buf + " " + sent).strip()
                    chunks.append({"page": page, "section": section, "text": combined[:target_max]})
                    buf = combined[target_max:].strip()
        if buf and len(buf) >= 25:
            chunks.append({"page": page, "section": section, "text": buf[:target_max]})
    return chunks


def rank_pdf_chunks_bm25(
    chunks: List[Dict[str, Any]],
    focus_query: str = "",
    max_excerpts: int = 4,
    embedding_scorer: Optional[Callable[[str, List[Dict[str, Any]]], List[float]]] = None,
    use_cache: bool = True,
) -> List[PaperExcerpt]:
    """Ranks PDF chunks using BM25 + optional cached embedding boost returning cited PaperExcerpts [P4.3]."""
    if not chunks:
        return []

    terms = [w for w in re.findall(r"[a-z0-9]+", (focus_query or "").lower()) if len(w) > 2]
    # Remove ultra-generic words when checking whether any domain match exists
    terms = [t for t in terms if t not in {"the", "and", "for", "with", "paper", "pdf", "what", "how"}]

    if not terms:
        return [
            PaperExcerpt(
                page=c["page"],
                section=c["section"],
                text=c["text"],
                score=round(1.0 / (idx + 1), 4),
            )
            for idx, c in enumerate(chunks[:max_excerpts])
        ]

    n_docs = len(chunks)
    tokenized_chunks = [re.findall(r"[a-z0-9]+", f"{c['section']} {c['text']}".lower()) for c in chunks]
    avgdl = sum(len(toks) for toks in tokenized_chunks) / max(1, n_docs)

    idf: Dict[str, float] = {}
    for term in set(terms):
        df = sum(1 for toks in tokenized_chunks if term in toks)
        idf[term] = math.log((n_docs - df + 0.5) / (df + 0.5) + 1.0) if df > 0 else 0.0

    cfg = get_discovery_config()
    emb_scores: Optional[List[float]] = None
    if cfg.ENABLE_PDF_EMBEDDINGS and embedding_scorer is not None:
        chunk_hash = hashlib.md5("||".join(c["text"][:80] for c in chunks[:30]).encode("utf-8")).hexdigest()[:12]
        cache_key = {"query": normalize_query_text(focus_query), "chunk_hash": chunk_hash}
        if use_cache:
            cached_emb = global_cache.get("pdf_chunk_embeddings", cache_key, namespace="pdf")
            if isinstance(cached_emb, list) and len(cached_emb) == len(chunks):
                emb_scores = [float(x) for x in cached_emb]
        if emb_scores is None:
            try:
                emb_scores = embedding_scorer(focus_query, chunks)
                if use_cache and isinstance(emb_scores, list) and len(emb_scores) == len(chunks):
                    global_cache.set("pdf_chunk_embeddings", cache_key, emb_scores, ttl_seconds=cfg.PDF_CACHE_TTL, namespace="pdf")
            except Exception:
                emb_scores = None

    k1, b = 1.5, 0.75
    scored: List[Tuple[float, Dict[str, Any]]] = []
    for idx, (c, toks) in enumerate(zip(chunks, tokenized_chunks)):
        tf: Dict[str, int] = {}
        for t in toks:
            tf[t] = tf.get(t, 0) + 1
        dl = max(1, len(toks))
        bm25 = 0.0
        sec_low = c["section"].lower()
        for t in set(terms):
            f = tf.get(t, 0)
            if f > 0:
                bm25 += idf[t] * ((f * (k1 + 1.0)) / (f + k1 * (1.0 - b + b * (dl / max(1.0, avgdl)))))
            if t in sec_low:
                bm25 += 0.35

        if emb_scores is not None and idx < len(emb_scores):
            bm25 = (0.7 * bm25) + (0.3 * max(0.0, float(emb_scores[idx])))

        if bm25 > 0.0:
            scored.append((bm25, c))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [
        PaperExcerpt(
            page=c["page"],
            section=c["section"],
            text=c["text"],
            score=round(sc, 4),
        )
        for sc, c in scored[:max_excerpts]
    ]


def extract_paper_insights(
    pdf_url: str,
    focus_query: str = "",
    max_excerpts: int = 4,
    use_cache: bool = True,
    ocr_fn: Optional[Callable[[bytes], str]] = None,
    grobid_fn: Optional[Callable[[bytes], List[Dict[str, Any]]]] = None,
    embedding_scorer: Optional[Callable[[str, List[Dict[str, Any]]], List[float]]] = None,
) -> Dict[str, Any]:
    """Downloads an academic PDF safely and returns section/page-cited BM25 excerpts [P4.1..P4.3]."""
    safe_url = validate_academic_pdf_url(pdf_url, resolve_dns=False)
    cfg = get_discovery_config()
    cache_params = {"url": safe_url, "max_pages": cfg.PDF_MAX_PAGES, "max_chars": cfg.PDF_MAX_CHARS}

    blocks: List[Dict[str, Any]] = []
    page_count = 0
    method = "none"
    warnings: List[str] = []

    if use_cache:
        cached = global_cache.get("pdf_text", cache_params, namespace="pdf")
        if cached and isinstance(cached, dict) and isinstance(cached.get("blocks"), list):
            blocks = cached["blocks"]
            page_count = int(cached.get("pages", 0))
            method = str(cached.get("method", "pypdf"))
            warnings = list(cached.get("warnings") or [])

    if not blocks and not warnings:
        raw_bytes = _fetch_pdf_bytes_safely(safe_url)
        extracted = _extract_pages_and_sections(
            raw_bytes,
            max_pages=cfg.PDF_MAX_PAGES,
            max_chars=cfg.PDF_MAX_CHARS,
            ocr_fn=ocr_fn,
            grobid_fn=grobid_fn,
        )
        blocks = extracted["blocks"]
        page_count = extracted["pages_scanned"]
        method = extracted["method"]
        warnings = extracted["warnings"]

        if use_cache and blocks:
            global_cache.set(
                "pdf_text",
                cache_params,
                {"blocks": blocks, "pages": page_count, "method": method, "warnings": warnings},
                ttl_seconds=cfg.PDF_CACHE_TTL,
                namespace="pdf",
                source_status="ok",
            )

    full_text = "\n".join(str(b.get("text", "")) for b in blocks).strip()
    if not full_text:
        return {
            "status": "partial",
            "pdf_url": safe_url,
            "extraction_method": method,
            "pages_scanned": page_count,
            "extracted_chars": 0,
            "excerpts": [],
            "cited_excerpts": [],
            "summary_snippet": "",
            "warnings": warnings or ["No extractable text found in PDF."],
        }

    chunks = chunk_page_sections(blocks, target_min=300, target_max=600)
    ranked_excerpts = rank_pdf_chunks_bm25(
        chunks,
        focus_query=focus_query,
        max_excerpts=max_excerpts,
        embedding_scorer=embedding_scorer,
        use_cache=use_cache,
    )

    if not ranked_excerpts:
        return {
            "status": "no_match",
            "pdf_url": safe_url,
            "extraction_method": method,
            "pages_scanned": page_count,
            "extracted_chars": len(full_text),
            "excerpts": [],
            "cited_excerpts": [],
            "summary_snippet": full_text[:600],
            "warnings": warnings + ([f"No passage matched focus query '{focus_query}'."] if focus_query else []),
        }

    cited_dicts = [ex.model_dump() for ex in ranked_excerpts]
    # Keep string-formatted excerpts for backward compatibility alongside structured PaperExcerpt records
    formatted_excerpts = [f"[p.{d['page']} | {d['section']}] {d['text']}" for d in cited_dicts]

    return {
        "status": "success",
        "pdf_url": safe_url,
        "extraction_method": method,
        "pages_scanned": page_count,
        "extracted_chars": len(full_text),
        "excerpts": formatted_excerpts,
        "cited_excerpts": cited_dicts,
        "summary_snippet": full_text[:600],
        "warnings": warnings,
    }

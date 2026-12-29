"""arXiv Search Tool for Autonomous ML Research Agent [P1.6 / P2.2].

Builds structured fielded Boolean arXiv queries with phrase quoting and synonym
grouping, enforces a global thread-safe rate limiter with exponential retry/backoff,
and supports separated TTL caching with canonical HTTPS URL guarantees.
"""

from __future__ import annotations

import random
import re
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional
import requests

from .cache import global_cache, normalize_query_text
from .discovery_config import get_discovery_config
from .discovery_models import PaperResult, SearchEnvelope, SearchSourceStatus
from .query_utils import QUERY_ACRONYMS, _dedupe_tokens_preserve_order


def _clean_text(text: str) -> str:
    """Removes irregular whitespace and newlines."""
    if not text:
        return ""
    return re.sub(r"\s+", " ", text).strip()


class _GlobalRateLimiter:
    """Thread-safe minimum-interval rate limiter protecting shared arXiv API requests."""

    def __init__(self):
        self._lock = threading.Lock()
        self._last_call_ts: float = 0.0

    def wait_if_needed(self, min_interval_seconds: Optional[float] = None) -> None:
        cfg = get_discovery_config()
        interval = cfg.ARXIV_MIN_INTERVAL_SECONDS if min_interval_seconds is None else max(0.0, min_interval_seconds)
        if interval <= 0.0:
            return
        with self._lock:
            now = time.monotonic()
            elapsed = now - self._last_call_ts
            if elapsed < interval and self._last_call_ts > 0.0:
                time.sleep(interval - elapsed)
            self._last_call_ts = time.monotonic()

    def reset(self) -> None:
        with self._lock:
            self._last_call_ts = 0.0


arxiv_rate_limiter = _GlobalRateLimiter()


def _format_arxiv_term(term: str) -> str:
    clean = term.strip().strip('"')
    if " " in clean or "-" in clean:
        return f'all:"{clean}"'
    return f"all:{clean}"


def build_arxiv_search_query(
    query: str,
    concepts: Optional[List[Dict[str, Any]]] = None,
    categories: Optional[List[str]] = None,
) -> str:
    """Builds a structured fielded Boolean arXiv query string with deduplicated concepts."""
    raw = (query or "").strip()
    if not raw and not concepts:
        return ""

    # Preserve caller-supplied fielded queries verbatim (e.g. 'cat:cs.LG AND all:fraud')
    if raw and re.search(r"\b(all|ti|abs|au|cat):", raw):
        return raw

    clauses: List[str] = []
    seen_terms = set()

    if concepts:
        for concept in concepts:
            base = str(concept.get("term", "")).strip()
            syns = [str(s).strip() for s in (concept.get("synonyms") or []) if str(s).strip()]
            group_terms: List[str] = []
            for cand in [base, *syns]:
                low = cand.lower()
                if low and low not in seen_terms:
                    seen_terms.add(low)
                    group_terms.append(_format_arxiv_term(cand))
            if len(group_terms) == 1:
                clauses.append(group_terms[0])
            elif len(group_terms) > 1:
                clauses.append(f"({' OR '.join(group_terms)})")
    else:
        tokens = _dedupe_tokens_preserve_order(
            [re.sub(r"[^\w.-]", "", t).strip(".-") for t in raw.split() if re.sub(r"[^\w.-]", "", t).strip(".-")]
        )
        for tok in tokens:
            if tok in seen_terms:
                continue
            seen_terms.add(tok)
            if tok in QUERY_ACRONYMS:
                syn = QUERY_ACRONYMS[tok]
                seen_terms.add(syn.lower())
                clauses.append(f"({_format_arxiv_term(tok)} OR {_format_arxiv_term(syn)})")
            else:
                clauses.append(_format_arxiv_term(tok))

    if not clauses:
        return ""

    bool_query = " AND ".join(clauses)
    clean_cats = [c.strip() for c in (categories or []) if re.match(r"^[a-zA-Z-]+(\.[a-zA-Z-]+)?$", str(c).strip())]
    if clean_cats:
        cat_expr = " OR ".join(f"cat:{c}" for c in dict.fromkeys(clean_cats))
        bool_query = f"({bool_query}) AND ({cat_expr})"
    return bool_query


def _canonical_arxiv_pdf(clean_id: str, raw_pdf: Optional[str] = None) -> str:
    bare_id = (clean_id or "").strip()
    candidate = (raw_pdf or "").strip()
    if candidate.startswith("http://"):
        candidate = "https://" + candidate[7:]
    if candidate.startswith("https://arxiv.org/pdf/"):
        if not candidate.endswith(".pdf"):
            candidate = f"{candidate}.pdf"
        return candidate
    return f"https://arxiv.org/pdf/{bare_id}.pdf"


def _search_via_arxiv_package(formatted_query: str, max_results: int, sort_by: str) -> List[Dict[str, Any]]:
    """Attempts search using the official arxiv Python package."""
    import arxiv

    sort_criterion = arxiv.SortCriterion.Relevance
    if sort_by == "lastUpdatedDate":
        sort_criterion = arxiv.SortCriterion.LastUpdatedDate
    elif sort_by == "submittedDate":
        sort_criterion = arxiv.SortCriterion.SubmittedDate

    cfg = get_discovery_config()
    client = arxiv.Client(page_size=max_results, delay_seconds=0.0, num_retries=max(1, cfg.SEARCH_RETRY_ATTEMPTS - 1))
    search = arxiv.Search(
        query=formatted_query,
        max_results=max_results,
        sort_by=sort_criterion,
    )

    results = []
    for paper in client.results(search):
        clean_id = paper.get_short_id()
        bare_id = re.sub(r"v\d+$", "", clean_id)
        pdf_url = _canonical_arxiv_pdf(clean_id, paper.pdf_url)
        summary_full = _clean_text(paper.summary)
        results.append({
            "id": clean_id,
            "arxiv_id": bare_id,
            "title": _clean_text(paper.title),
            "authors": [author.name for author in paper.authors],
            "published": paper.published.strftime("%Y-%m-%d") if paper.published else "",
            "summary": summary_full[:600] + ("..." if len(summary_full) > 600 else ""),
            "pdf_url": pdf_url,
            "has_oa_pdf": True,
            "categories": list(paper.categories or []),
            "source": "arXiv",
            "provenance": ["arXiv"],
        })
    return results


def _search_via_http_fallback(formatted_query: str, max_results: int, sort_by: str) -> List[Dict[str, Any]]:
    """Direct HTTP Atom API request using the structured query builder & global rate limit."""
    cfg = get_discovery_config()
    base_url = "https://export.arxiv.org/api/query"
    params = {
        "search_query": formatted_query,
        "start": 0,
        "max_results": max_results,
        "sortBy": sort_by if sort_by in ["relevance", "lastUpdatedDate", "submittedDate"] else "relevance",
        "sortOrder": "descending",
    }
    encoded_url = f"{base_url}?{urllib.parse.urlencode(params)}"
    response = requests.get(encoded_url, timeout=cfg.SEARCH_TIMEOUT_SECONDS)
    if getattr(response, "status_code", 200) in (429, 500, 502, 503, 504):
        err = requests.HTTPError(f"HTTP {response.status_code}")
        err.response = response
        raise err
    response.raise_for_status()

    try:
        root = ET.fromstring(response.text)
    except ET.ParseError as exc:
        raise ValueError(f"Malformed Atom XML from arXiv: {exc}") from exc
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    results = []

    for entry in root.findall("atom:entry", ns):
        id_elem = entry.find("atom:id", ns)
        raw_id = id_elem.text if id_elem is not None and id_elem.text else ""
        arxiv_id = raw_id.split("/abs/")[-1] if "/abs/" in raw_id else raw_id
        bare_id = re.sub(r"v\d+$", "", arxiv_id)

        title_elem = entry.find("atom:title", ns)
        title = _clean_text(title_elem.text) if title_elem is not None and title_elem.text else "Untitled"

        summary_elem = entry.find("atom:summary", ns)
        summary = _clean_text(summary_elem.text) if summary_elem is not None and summary_elem.text else ""

        published_elem = entry.find("atom:published", ns)
        published = published_elem.text[:10] if published_elem is not None and published_elem.text else ""

        authors = [
            _clean_text(a.find("atom:name", ns).text)
            for a in entry.findall("atom:author", ns)
            if a.find("atom:name", ns) is not None and a.find("atom:name", ns).text
        ]
        categories = [
            str(cat.attrib.get("term", "")).strip()
            for cat in entry.findall("atom:category", ns)
            if cat.attrib.get("term")
        ]

        raw_pdf_link = None
        for link in entry.findall("atom:link", ns):
            if link.attrib.get("title") == "pdf" or link.attrib.get("type") == "application/pdf":
                raw_pdf_link = link.attrib.get("href")
                break
        pdf_url = _canonical_arxiv_pdf(arxiv_id, raw_pdf_link)

        results.append({
            "id": arxiv_id,
            "arxiv_id": bare_id,
            "title": title,
            "authors": authors,
            "published": published,
            "summary": summary[:600] + ("..." if len(summary) > 600 else ""),
            "pdf_url": pdf_url,
            "has_oa_pdf": True,
            "categories": categories,
            "source": "arXiv",
            "provenance": ["arXiv"],
        })

    return results


def search_academic_papers_envelope(
    query: str,
    max_results: int = 5,
    sort_by: str = "relevance",
    use_cache: bool = True,
    categories: Optional[List[str]] = None,
    concepts: Optional[List[Dict[str, Any]]] = None,
) -> SearchEnvelope:
    """Searches arXiv with structured Boolean query builder, global rate limit, and status envelope."""
    cfg = get_discovery_config()
    if not cfg.ENABLE_ARXIV_CONNECTOR:
        return SearchEnvelope(
            items=[],
            sources=[SearchSourceStatus(source="arXiv", status="skipped", message="arXiv connector disabled by config.")],
            query=query,
        )

    clean_query = normalize_query_text(query)
    if not clean_query and not concepts:
        return SearchEnvelope(
            items=[],
            sources=[SearchSourceStatus(source="arXiv", status="zero_results", message="Empty search query.")],
            query=query,
        )

    max_results = max(1, min(max_results, 30))
    formatted_query = build_arxiv_search_query(clean_query, concepts=concepts, categories=categories)
    cache_params = {
        "query": formatted_query or clean_query,
        "max_results": max_results,
        "sort_by": sort_by,
    }

    t0 = time.perf_counter()
    if use_cache:
        cached_live, meta_live = global_cache.get_with_meta("arxiv_search", cache_params, namespace="live")
        if cached_live is not None:
            return SearchEnvelope(
                items=cached_live,
                sources=[
                    SearchSourceStatus(
                        source="arXiv",
                        status="ok",
                        cached=True,
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                        result_count=len(cached_live),
                    )
                ],
                query=query,
            )
        cached_zero, _ = global_cache.get_with_meta("arxiv_search", cache_params, namespace="zero_result")
        if cached_zero is not None:
            return SearchEnvelope(
                items=[],
                sources=[
                    SearchSourceStatus(
                        source="arXiv",
                        status="zero_results",
                        message="No matching arXiv papers found (cached).",
                        cached=True,
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                        result_count=0,
                    )
                ],
                query=query,
            )

    last_exc: Optional[Exception] = None
    results: Optional[List[Dict[str, Any]]] = None

    for attempt in range(cfg.SEARCH_RETRY_ATTEMPTS):
        arxiv_rate_limiter.wait_if_needed()
        try:
            results = _search_via_arxiv_package(formatted_query, max_results, sort_by)
            break
        except Exception:
            try:
                results = _search_via_http_fallback(formatted_query, max_results, sort_by)
                break
            except Exception as http_exc:
                last_exc = http_exc
                if attempt < cfg.SEARCH_RETRY_ATTEMPTS - 1:
                    delay = min(4.0, (0.5 * (2 ** attempt)) + random.uniform(0.0, 0.2))
                    time.sleep(delay)

    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    if results is None:
        return SearchEnvelope(
            items=[],
            sources=[
                SearchSourceStatus(
                    source="arXiv",
                    status="error",
                    message=f"arXiv search failed: {str(last_exc)[:120]}",
                    latency_ms=latency_ms,
                    result_count=0,
                )
            ],
            degraded=True,
            warnings=["arXiv academic search encountered a temporary upstream error."],
            query=query,
        )

    if not results:
        if use_cache:
            global_cache.set_for_status("arxiv_search", cache_params, [], source_status="zero_results")
        return SearchEnvelope(
            items=[],
            sources=[
                SearchSourceStatus(
                    source="arXiv",
                    status="zero_results",
                    message="No matching arXiv papers found.",
                    latency_ms=latency_ms,
                    result_count=0,
                )
            ],
            query=query,
        )

    if use_cache:
        global_cache.set_for_status("arxiv_search", cache_params, results, source_status="ok")

    return SearchEnvelope(
        items=results,
        sources=[
            SearchSourceStatus(
                source="arXiv",
                status="ok",
                cached=False,
                latency_ms=latency_ms,
                result_count=len(results),
            )
        ],
        query=query,
    )


def search_academic_papers(
    query: str,
    max_results: int = 5,
    sort_by: str = "relevance",
    use_cache: bool = True,
) -> List[Dict[str, Any]]:
    """Backward-compatible list wrapper returning normalized arXiv paper dictionaries."""
    env = search_academic_papers_envelope(
        query=query,
        max_results=max_results,
        sort_by=sort_by,
        use_cache=use_cache,
    )
    return list(env.items)

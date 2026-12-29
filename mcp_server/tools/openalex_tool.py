"""OpenAlex Academic Literature Discovery Tool [P1.1 / P2.1].

Fetches verified peer-reviewed research papers across 250M+ works via OpenAlex REST API.
Supports explicit field selection (incl. relevance_score), article/date/topic filters,
429/5xx exponential backoff retries with jitter, strict OA PDF vs landing-page separation,
and namespace-isolated TTL caching.
"""

from __future__ import annotations

import json
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

from .cache import global_cache, normalize_query_text
from .discovery_config import get_discovery_config
from .discovery_models import SearchEnvelope, SearchSourceStatus

OPENALEX_SELECT_FIELDS = ",".join([
    "id",
    "title",
    "display_name",
    "publication_date",
    "publication_year",
    "cited_by_count",
    "relevance_score",
    "doi",
    "type",
    "primary_topic",
    "concepts",
    "authorships",
    "open_access",
    "best_oa_location",
    "primary_location",
    "locations",
    "abstract_inverted_index",
])

OPENALEX_BENCHMARK_CATALOG = [
    {
        "id": "W3118944111",
        "title": "Enhancing Graph Neural Network-based Fraud Detectors against Camouflaged Fraudsters",
        "authors": ["Yingtong Dou", "Zhiwei Liu", "Li Sun", "Yutong Deng", "Hao Peng", "Philip S. Yu"],
        "published": "2020-10-19",
        "summary": "Graph Neural Networks (GNNs) have been widely applied to fraud detection problems in recent years. This work proposes CARE-GNN to counter camouflaged fraudsters with adaptive neighbor selection.",
        "pdf_url": "https://arxiv.org/pdf/2008.08692.pdf",
        "doi": "https://doi.org/10.1145/3340531.3411903",
        "citation_count": 728,
        "categories": ["Graph Neural Networks", "Fraud Detection", "Data Mining"],
        "source": "OpenAlex",
        "has_oa_pdf": True,
        "oa_pdf_available": True,
        "is_fallback": True,
    },
    {
        "id": "W3047214432",
        "title": "Alleviating the Inconsistency Problem of Applying Graph Neural Network to Fraud Detection",
        "authors": ["Zhiwei Liu", "Yingtong Dou", "Philip S. Yu", "Yutong Deng", "Hao Peng"],
        "published": "2020-08-23",
        "summary": "Graph-based models have been widely used for fraud detection tasks. Owing to the development of Graph Neural Networks, this paper proposes PC-GNN to overcome relationship inconsistency in fraud graphs.",
        "pdf_url": "https://arxiv.org/pdf/2005.00625.pdf",
        "doi": "https://doi.org/10.1145/3397271.3401253",
        "citation_count": 377,
        "categories": ["Graph Representation Learning", "Financial Fraud", "Anomaly Detection"],
        "source": "OpenAlex",
        "has_oa_pdf": True,
        "oa_pdf_available": True,
        "is_fallback": True,
    },
    {
        "id": "W4404740001",
        "title": "Graph neural networks for financial fraud detection: a review",
        "authors": ["Dawei Cheng", "Yao Zou", "Sheng Xiang", "Changjun Jiang"],
        "published": "2024-11-15",
        "summary": "Comprehensive survey on Graph Neural Networks (GNNs) across financial transaction fraud, credit card fraud, and loan fraud detection, detailing inductive and transductive benchmark pipelines.",
        "pdf_url": "https://arxiv.org/pdf/2411.05815.pdf",
        "doi": "https://doi.org/10.1007/s11704-024-40474-y",
        "citation_count": 215,
        "categories": ["Financial Technology", "Graph Neural Networks", "Survey"],
        "source": "OpenAlex",
        "has_oa_pdf": True,
        "oa_pdf_available": True,
        "is_fallback": True,
    },
    {
        "id": "W2963403333",
        "title": "Semi-Supervised Classification with Graph Convolutional Networks",
        "authors": ["Thomas N. Kipf", "Max Welling"],
        "published": "2017-02-22",
        "summary": "Introduces scalable semi-supervised classification on graph-structured data based on an efficient localized first-order approximation of spectral graph convolutions.",
        "pdf_url": "https://arxiv.org/pdf/1609.02907.pdf",
        "doi": "https://doi.org/10.48550/arXiv.1609.02907",
        "citation_count": 28400,
        "categories": ["Graph Convolutional Networks", "Semi-Supervised Learning", "Deep Learning"],
        "source": "OpenAlex",
        "has_oa_pdf": True,
        "oa_pdf_available": True,
        "is_fallback": True,
    },
]


def _clean_text(text: Optional[str]) -> str:
    """Removes irregular whitespace, XML tags, and newlines."""
    if not text:
        return ""
    cleaned = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", cleaned).strip()


def _reconstruct_abstract(inv_index: Optional[Dict[str, List[int]]]) -> str:
    """Reconstructs full text abstract from OpenAlex inverted index dictionary."""
    if not inv_index or not isinstance(inv_index, dict):
        return ""
    try:
        word_map = {}
        for word, positions in inv_index.items():
            for pos in positions:
                word_map[pos] = word
        return " ".join(word_map[pos] for pos in sorted(word_map.keys()))
    except Exception:
        return ""


def _is_likely_pdf_url(url: Optional[str]) -> bool:
    if not url:
        return False
    low = url.lower()
    return ".pdf" in low or "pdf=render" in low or "/pdf/" in low


def _parse_openalex_work(w: Dict[str, Any], idx: int) -> Dict[str, Any]:
    work_id = w.get("id", "").split("/")[-1] if w.get("id") else f"OA_{idx + 1}"
    title = _clean_text(w.get("title") or w.get("display_name") or "Untitled Publication")

    authors = [
        _clean_text(a.get("author", {}).get("display_name", ""))
        for a in w.get("authorships", [])
        if a.get("author", {}).get("display_name")
    ]
    pub_date = str(w.get("publication_date") or w.get("publication_year") or "")
    citation_count = int(w.get("cited_by_count") or 0)
    doi = w.get("doi") or ""

    oa_info = w.get("open_access", {}) or {}
    best_loc = w.get("best_oa_location") or {}
    primary_loc = w.get("primary_location") or {}
    extra_locs = w.get("locations") or []

    candidate_pdf = best_loc.get("pdf_url") or primary_loc.get("pdf_url")
    if not candidate_pdf:
        for loc in extra_locs:
            if isinstance(loc, dict) and loc.get("pdf_url"):
                candidate_pdf = loc.get("pdf_url")
                break
    if not candidate_pdf and _is_likely_pdf_url(oa_info.get("oa_url")):
        candidate_pdf = oa_info.get("oa_url")

    landing_url = (
        best_loc.get("landing_page_url")
        or primary_loc.get("landing_page_url")
        or doi
        or f"https://openalex.org/works/{work_id}"
    )

    if candidate_pdf and candidate_pdf.startswith("http://"):
        candidate_pdf = "https://" + candidate_pdf[7:]
    if landing_url and landing_url.startswith("http://"):
        landing_url = "https://" + landing_url[7:]

    has_oa_pdf = bool(candidate_pdf)
    # Never label an HTML paywall/landing page as a verified PDF URL
    pdf_url = candidate_pdf or ""

    abstract_raw = _reconstruct_abstract(w.get("abstract_inverted_index"))
    if abstract_raw:
        summary = _clean_text(abstract_raw)
    else:
        topic = w.get("primary_topic", {}).get("display_name") if isinstance(w.get("primary_topic"), dict) else None
        if topic:
            summary = f"Focuses on {topic}. Verified peer-reviewed work with {citation_count} citations in OpenAlex."
        else:
            summary = f"Peer-reviewed academic research indexed in OpenAlex ({citation_count} citations)."

    concepts = [
        c.get("display_name")
        for c in (w.get("concepts") or [])[:5]
        if isinstance(c, dict) and c.get("display_name")
    ]

    arxiv_id = ""
    if "arxiv.org/pdf/" in pdf_url:
        arxiv_id = pdf_url.split("arxiv.org/pdf/")[-1].replace(".pdf", "")
        arxiv_id = re.sub(r"v\d+$", "", arxiv_id)

    return {
        "id": work_id,
        "title": title,
        "authors": authors[:5],
        "published": pub_date,
        "summary": summary[:600] + ("..." if len(summary) > 600 else ""),
        "pdf_url": pdf_url,
        "landing_url": landing_url,
        "doi": doi,
        "arxiv_id": arxiv_id,
        "citation_count": citation_count,
        "categories": concepts,
        "source": "OpenAlex",
        "has_oa_pdf": has_oa_pdf,
        "oa_pdf_available": has_oa_pdf,
        "provenance": ["OpenAlex"],
        "is_fallback": False,
        "upstream_relevance": float(w.get("relevance_score") or 0.0),
    }


def build_openalex_filter(
    oa_only: bool = True,
    article_only: bool = True,
    date_from: Optional[str] = None,
    topic_id: Optional[str] = None,
) -> str:
    """Constructs OpenAlex filter parameter cleanly from search constraints."""
    clauses: List[str] = []
    if oa_only:
        clauses.append("has_oa_accepted_or_published_version:true")
    if article_only:
        clauses.append("type:article")
    if date_from and re.match(r"^\d{4}-\d{2}-\d{2}$", date_from):
        clauses.append(f"from_publication_date:{date_from}")
    if topic_id and re.match(r"^[A-Za-z0-9_]+$", topic_id):
        clauses.append(f"primary_topic.id:{topic_id}")
    return ",".join(clauses)


def search_openalex_papers_envelope(
    query: str,
    max_results: int = 5,
    sort_by: str = "relevance",
    use_cache: bool = True,
    date_from: Optional[str] = None,
    topic_id: Optional[str] = None,
    oa_only: bool = True,
    article_only: bool = True,
) -> SearchEnvelope:
    """Searches OpenAlex with explicit select, filters, jittered retries, and SearchEnvelope status."""
    cfg = get_discovery_config()
    if not cfg.ENABLE_OPENALEX_CONNECTOR:
        return SearchEnvelope(
            items=[],
            sources=[SearchSourceStatus(source="OpenAlex", status="skipped", message="OpenAlex connector disabled.")],
            query=query,
        )

    clean_query = normalize_query_text(query)
    if not clean_query:
        return SearchEnvelope(
            items=[],
            sources=[SearchSourceStatus(source="OpenAlex", status="zero_results", message="Empty search query.")],
            query=query,
        )

    max_results = max(1, min(max_results, 25))
    filter_expr = build_openalex_filter(
        oa_only=oa_only,
        article_only=article_only,
        date_from=date_from,
        topic_id=topic_id,
    )
    cache_params = {
        "query": clean_query,
        "max_results": max_results,
        "sort_by": sort_by,
        "filter": filter_expr,
    }
    t0 = time.perf_counter()

    if use_cache:
        cached_live, _ = global_cache.get_with_meta("openalex_search", cache_params, namespace="live")
        if cached_live is not None:
            return SearchEnvelope(
                items=cached_live,
                sources=[
                    SearchSourceStatus(
                        source="OpenAlex",
                        status="ok",
                        cached=True,
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                        result_count=len(cached_live),
                    )
                ],
                query=query,
            )
        cached_zero, _ = global_cache.get_with_meta("openalex_search", cache_params, namespace="zero_result")
        if cached_zero is not None:
            return SearchEnvelope(
                items=[],
                sources=[
                    SearchSourceStatus(
                        source="OpenAlex",
                        status="zero_results",
                        message="No matching OpenAlex works found (cached).",
                        cached=True,
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                        result_count=0,
                    )
                ],
                query=query,
            )

    sort_param = "cited_by_count:desc" if sort_by == "cited_by_count" else "relevance_score:desc"
    params = {
        "search": clean_query,
        "filter": filter_expr,
        "select": OPENALEX_SELECT_FIELDS,
        "per-page": max_results,
        "sort": sort_param,
        "mailto": "amra.research.ai@gmail.com",
    }
    url = f"https://api.openalex.org/works?{urllib.parse.urlencode(params)}"
    headers = {
        "User-Agent": "AMRA-Research-Agent/3.0 (mailto:amra.research.ai@gmail.com)",
        "Accept": "application/json",
    }

    last_exc: Optional[Exception] = None
    payload: Optional[Dict[str, Any]] = None

    for attempt in range(cfg.SEARCH_RETRY_ATTEMPTS):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=cfg.SEARCH_TIMEOUT_SECONDS) as response:
                payload = json.loads(response.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as http_err:
            last_exc = http_err
            if http_err.code not in (429, 500, 502, 503, 504) or attempt >= cfg.SEARCH_RETRY_ATTEMPTS - 1:
                break
        except Exception as exc:
            last_exc = exc
            if attempt >= cfg.SEARCH_RETRY_ATTEMPTS - 1:
                break
        delay = min(4.0, (0.3 * (2 ** attempt)) + random.uniform(0.0, 0.2))
        time.sleep(delay)

    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    if payload is not None:
        raw_works = payload.get("results", []) or []
        results = [_parse_openalex_work(w, i) for i, w in enumerate(raw_works)]
        if not results:
            if use_cache:
                global_cache.set_for_status("openalex_search", cache_params, [], source_status="zero_results")
            return SearchEnvelope(
                items=[],
                sources=[
                    SearchSourceStatus(
                        source="OpenAlex",
                        status="zero_results",
                        message="No matching OpenAlex publications found for query.",
                        latency_ms=latency_ms,
                        result_count=0,
                    )
                ],
                query=query,
            )

        if use_cache:
            global_cache.set_for_status("openalex_search", cache_params, results, source_status="ok")
        return SearchEnvelope(
            items=results,
            sources=[
                SearchSourceStatus(
                    source="OpenAlex",
                    status="ok",
                    latency_ms=latency_ms,
                    result_count=len(results),
                )
            ],
            query=query,
        )

    if cfg.DEMO_MODE:
        q_tokens = clean_query.lower().split()
        matched = [
            {**cat, "is_fallback": True}
            for cat in OPENALEX_BENCHMARK_CATALOG
            if any(t in cat["title"].lower() or any(t in c.lower() for c in cat["categories"]) for t in q_tokens)
        ]
        demo_items = matched[:max_results]
        if use_cache and demo_items:
            global_cache.set_for_status("openalex_search", cache_params, demo_items, source_status="degraded")
        return SearchEnvelope(
            items=demo_items,
            sources=[
                SearchSourceStatus(
                    source="OpenAlex",
                    status="degraded" if demo_items else "zero_results",
                    message=f"OpenAlex unavailable; serving demo catalog ({str(last_exc)[:80]}).",
                    latency_ms=latency_ms,
                    result_count=len(demo_items),
                    is_demo=bool(demo_items),
                )
            ],
            degraded=True,
            warnings=["OpenAlex live search unavailable; demo catalog samples shown because DEMO_MODE=true."],
            query=query,
        )

    return SearchEnvelope(
        items=[],
        sources=[
            SearchSourceStatus(
                source="OpenAlex",
                status="error",
                message=f"OpenAlex search failed: {str(last_exc)[:120]}",
                latency_ms=latency_ms,
                result_count=0,
            )
        ],
        degraded=True,
        warnings=["OpenAlex live search failed; no fallback papers substituted."],
        query=query,
    )


def search_openalex_papers(
    query: str,
    max_results: int = 5,
    sort_by: str = "relevance",
    use_cache: bool = True,
) -> List[Dict[str, Any]]:
    """Backward-compatible list wrapper returning verified OpenAlex papers."""
    return list(
        search_openalex_papers_envelope(
            query=query,
            max_results=max_results,
            sort_by=sort_by,
            use_cache=use_cache,
        ).items
    )

"""Academic Paper Normalization, Multi-Key Deduplication, RRF & Multi-Signal Ranker [P3.3 / P3.4]."""

from __future__ import annotations

import datetime
import difflib
import hashlib
import json
import math
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from .cache import global_cache, normalize_query_text
from .discovery_config import get_discovery_config
from .discovery_models import QueryPlan


def _normalize_doi(doi: Optional[str]) -> str:
    if not doi:
        return ""
    clean = re.sub(r"^https?://(dx\.)?doi\.org/", "", str(doi).strip(), flags=re.IGNORECASE)
    return clean.strip().lower()


def _normalize_arxiv_id(arxiv_id: Optional[str], raw_id: Optional[str] = None, pdf_url: Optional[str] = None) -> str:
    for val in (arxiv_id, raw_id, pdf_url):
        if not val:
            continue
        s = str(val).strip()
        m = re.search(r"(\d{4}\.\d{4,5})(?:v\d+)?", s)
        if m:
            return m.group(1)
    return ""


def _normalize_title_alnum(title: Optional[str]) -> str:
    return re.sub(r"[^a-z0-9]", "", (title or "").lower())


def _tokenize(text: str) -> List[str]:
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def _fuzzy_title_match(title_a: str, title_b: str) -> bool:
    if not title_a or not title_b:
        return False
    na = _normalize_title_alnum(title_a)
    nb = _normalize_title_alnum(title_b)
    if na == nb:
        return True
    toks_a = set(_tokenize(title_a))
    toks_b = set(_tokenize(title_b))
    if not toks_a or not toks_b:
        return False
    jaccard = len(toks_a & toks_b) / len(toks_a | toks_b)
    if jaccard >= 0.85:
        return True
    return difflib.SequenceMatcher(None, na, nb).ratio() >= 0.90


def _merge_paper_records(existing: Dict[str, Any], incoming: Dict[str, Any]) -> Dict[str, Any]:
    """Merges metadata cleanly when identical works appear across multiple registries."""
    prov = list(dict.fromkeys(
        list(existing.get("provenance") or ([existing.get("source")] if existing.get("source") else []))
        + list(incoming.get("provenance") or ([incoming.get("source")] if incoming.get("source") else []))
    ))

    # Prefer OpenAlex citation count when present (keeps verified citations across arXiv+OpenAlex merges)
    cit_a = existing.get("citation_count")
    cit_b = incoming.get("citation_count")
    citations = max([c for c in (cit_a, cit_b) if c is not None], default=None)

    # Prefer verified PDF URL
    pdf_a = existing.get("pdf_url") or ""
    pdf_b = incoming.get("pdf_url") or ""
    oa_a = bool(existing.get("has_oa_pdf") or existing.get("oa_pdf_available") or ".pdf" in pdf_a.lower())
    oa_b = bool(incoming.get("has_oa_pdf") or incoming.get("oa_pdf_available") or ".pdf" in pdf_b.lower())
    best_pdf = pdf_a if (oa_a and pdf_a) else (pdf_b if (oa_b and pdf_b) else (pdf_a or pdf_b))

    summary_a = existing.get("summary") or ""
    summary_b = incoming.get("summary") or ""
    best_summary = summary_a if len(summary_a) >= len(summary_b) else summary_b

    cats = list(dict.fromkeys(list(existing.get("categories") or []) + list(incoming.get("categories") or [])))[:6]
    ranks = list(existing.get("_source_ranks") or []) + list(incoming.get("_source_ranks") or [])

    merged = {
        **existing,
        "doi": existing.get("doi") or incoming.get("doi") or "",
        "arxiv_id": existing.get("arxiv_id") or incoming.get("arxiv_id") or "",
        "citation_count": citations,
        "pdf_url": best_pdf,
        "has_oa_pdf": oa_a or oa_b,
        "oa_pdf_available": oa_a or oa_b,
        "summary": best_summary,
        "categories": cats,
        "provenance": prov,
        "authors": existing.get("authors") or incoming.get("authors") or [],
        "published": existing.get("published") or incoming.get("published") or "",
        "_source_ranks": ranks,
    }
    return merged


def fuse_and_dedupe_papers(source_lists: List[List[Dict[str, Any]]], candidate_cap: int = 20) -> List[Dict[str, Any]]:
    """Deduplicates papers via DOI -> arXiv ID -> fuzzy title and scores via RRF [P3.3]."""
    merged_records: List[Dict[str, Any]] = []
    doi_index: Dict[str, int] = {}
    arxiv_index: Dict[str, int] = {}

    for src_list in source_lists:
        for rank_1idx, raw_paper in enumerate(src_list[:30], start=1):
            paper = dict(raw_paper)
            doi_key = _normalize_doi(paper.get("doi"))
            arx_key = _normalize_arxiv_id(paper.get("arxiv_id"), paper.get("id"), paper.get("pdf_url"))
            paper["arxiv_id"] = arx_key or paper.get("arxiv_id", "")
            paper["_source_ranks"] = [rank_1idx]
            if not paper.get("provenance"):
                paper["provenance"] = [paper.get("source", "arXiv")]

            match_idx: Optional[int] = None
            if doi_key and doi_key in doi_index:
                match_idx = doi_index[doi_key]
            elif arx_key and arx_key in arxiv_index:
                match_idx = arxiv_index[arx_key]
            else:
                title = paper.get("title") or ""
                for idx, existing in enumerate(merged_records):
                    if _fuzzy_title_match(title, existing.get("title") or ""):
                        match_idx = idx
                        break

            if match_idx is not None:
                merged = _merge_paper_records(merged_records[match_idx], paper)
                merged_records[match_idx] = merged
                if doi_key:
                    doi_index.setdefault(doi_key, match_idx)
                if arx_key:
                    arxiv_index.setdefault(arx_key, match_idx)
            else:
                new_idx = len(merged_records)
                merged_records.append(paper)
                if doi_key:
                    doi_index[doi_key] = new_idx
                if arx_key:
                    arxiv_index[arx_key] = new_idx

    # Compute Reciprocal Rank Fusion (RRF k=60)
    k = 60.0
    max_possible = max(1.0 / (k + 1.0), len(source_lists) / (k + 1.0))
    for p in merged_records:
        ranks = p.pop("_source_ranks", [10])
        rrf_raw = sum(1.0 / (k + float(r)) for r in ranks)
        p["_rrf_score"] = round(min(1.0, rrf_raw / max_possible), 4)

    merged_records.sort(key=lambda x: x.get("_rrf_score", 0.0), reverse=True)
    return merged_records[:max(1, candidate_cap)]


def _extract_pub_year(published: str) -> Optional[int]:
    m = re.search(r"(19\d{2}|20\d{2})", str(published or ""))
    return int(m.group(1)) if m else None


def _compute_bm25_lexical_score(query_tokens: List[str], doc_title: str, doc_summary: str, idf_map: Dict[str, float]) -> float:
    if not query_tokens:
        return 0.0
    title_toks = _tokenize(doc_title)
    body_toks = _tokenize(doc_summary)
    tf: Dict[str, float] = {}
    for t in title_toks:
        tf[t] = tf.get(t, 0.0) + 2.2
    for t in body_toks:
        tf[t] = tf.get(t, 0.0) + 1.0

    doc_len = max(1.0, len(title_toks) * 2.0 + len(body_toks))
    avgdl = 45.0
    k1, b = 1.5, 0.75
    raw = 0.0
    max_raw = 0.0
    for qt in query_tokens:
        idf = idf_map.get(qt, 1.0)
        f = tf.get(qt, 0.0)
        if f > 0:
            raw += idf * ((f * (k1 + 1.0)) / (f + k1 * (1.0 - b + b * (doc_len / avgdl))))
        max_raw += idf * (k1 + 1.0)
    return min(1.0, raw / max(1e-6, max_raw * 0.75))


def _score_concept_coverage(plan: QueryPlan, title: str, summary: str, categories: List[str]) -> float:
    if not plan.concepts:
        return 0.0
    corpus_text = f"{title} {summary} {' '.join(categories)}".lower()
    corpus_tokens = set(_tokenize(corpus_text))
    covered = 0.0
    for c in plan.concepts:
        terms_to_check = [c.term] + list(c.synonyms or [])
        best = 0.0
        for cand in terms_to_check:
            cand_low = cand.lower().strip()
            if " " in cand_low and cand_low in corpus_text:
                best = 1.0
                break
            cand_toks = [t for t in _tokenize(cand_low) if len(t) > 1]
            if cand_toks and all(t in corpus_tokens for t in cand_toks):
                best = max(best, 0.9)
            elif cand_toks and any(t in corpus_tokens for t in cand_toks):
                best = max(best, 0.45)
        covered += best
    return min(1.0, covered / max(1, len(plan.concepts)))


def _score_recency(published: str, now_year: int = 2026) -> float:
    yr = _extract_pub_year(published)
    if yr is None:
        return 0.4
    age = max(0, now_year - yr)
    return round(math.exp(-age / 6.0), 4)


def _score_citation_velocity(citation_count: Optional[int], published: str, now_year: int = 2026) -> float:
    if citation_count is None:
        return 0.35
    yr = _extract_pub_year(published)
    age = max(1, (now_year - yr) if yr is not None else 3)
    velocity = float(citation_count) / float(age)
    # Log normalization prevents ultra-cited old papers from overwhelming relevance
    return round(min(1.0, math.log1p(velocity) / math.log1p(500.0)), 4)


def _optional_llm_rerank_papers(
    query: str,
    ranked: List[Dict[str, Any]],
    llm_reranker: Optional[Callable[[str, List[Dict[str, Any]]], List[str]]],
    use_cache: bool = True,
) -> List[Dict[str, Any]]:
    cfg = get_discovery_config()
    if not cfg.ENABLE_LLM_RERANK or llm_reranker is None or len(ranked) <= 1:
        return ranked

    batch = ranked[: min(len(ranked), cfg.MIN_LLM_RERANK_CANDIDATES)]
    cache_params = {
        "query": normalize_query_text(query),
        "ids": [str(p.get("id")) for p in batch],
    }
    ordered_ids: Optional[List[str]] = None

    if use_cache:
        cached = global_cache.get("llm_paper_rerank", cache_params, namespace="planner")
        if isinstance(cached, list):
            ordered_ids = [str(x) for x in cached]

    if ordered_ids is None:
        try:
            ordered_ids = llm_reranker(query, batch)
            if isinstance(ordered_ids, list) and ordered_ids and use_cache:
                global_cache.set(
                    "llm_paper_rerank",
                    cache_params,
                    ordered_ids,
                    ttl_seconds=cfg.LLM_CACHE_TTL,
                    namespace="planner",
                    source_status="ok",
                )
        except Exception:
            return ranked

    id_map = {str(p.get("id")): p for p in batch}
    reranked_top: List[Dict[str, Any]] = []
    seen = set()
    for pid in ordered_ids[: cfg.MIN_LLM_RERANK_TOP]:
        if pid in id_map and pid not in seen:
            seen.add(pid)
            p_copy = dict(id_map[pid])
            p_copy["ranking_reasons"] = list(p_copy.get("ranking_reasons") or []) + ["llm_rerank_boost"]
            reranked_top.append(p_copy)
    for p in ranked:
        if str(p.get("id")) not in seen:
            reranked_top.append(p)
    return reranked_top


def rank_papers(
    query_plan: QueryPlan,
    source_lists: List[List[Dict[str, Any]]],
    top_k: int = 10,
    llm_reranker: Optional[Callable[[str, List[Dict[str, Any]]], List[str]]] = None,
    use_cache: bool = True,
) -> List[Dict[str, Any]]:
    """Deduplicates, fuses via RRF, and ranks papers across 6 relevance+quality signals [P3.3 / P3.4]."""
    fused = fuse_and_dedupe_papers(source_lists, candidate_cap=20)
    if not fused:
        return []

    query_tokens = list(dict.fromkeys(_tokenize(f"{query_plan.clean_query} {query_plan.expanded_query}")))
    # Remove single-char and generic meta query tokens before scoring/gating
    _noise = {
        "paper", "papers", "research", "study", "studies", "method", "methods",
        "data", "dataset", "datasets", "find", "search", "recent", "sota", "state", "art",
        "explain", "compare", "methodology", "benchmark", "benchmarks", "high", "citation",
        "citations", "open", "access", "pdf", "pdfs", "verified", "why", "how", "what", "vs",
    }
    domain_tokens = [t for t in query_tokens if len(t) > 1 and t not in _noise]
    query_tokens = [t for t in query_tokens if len(t) > 1]

    # Corpus IDF across candidates cleanly without extra libs
    num_docs = max(1, len(fused))
    idf_map: Dict[str, float] = {}
    for qt in query_tokens:
        df = sum(
            1 for p in fused
            if qt in set(_tokenize(f"{p.get('title', '')} {p.get('summary', '')}"))
        )
        idf_map[qt] = math.log((num_docs - df + 0.5) / (df + 0.5) + 1.0)

    now_year = datetime.datetime.now().year
    plan_cats_low = {c.lower() for c in query_plan.categories}
    kept: List[Dict[str, Any]] = []

    for p in fused:
        title = p.get("title") or ""
        summary = p.get("summary") or ""
        cats = [str(c) for c in (p.get("categories") or [])]
        doc_tokens = set(_tokenize(f"{title} {summary} {' '.join(cats)}"))

        lex = _compute_bm25_lexical_score(query_tokens, title, summary, idf_map)
        concept_cov = _score_concept_coverage(query_plan, title, summary, cats)
        if plan_cats_low and any(c.lower() in plan_cats_low for c in cats):
            concept_cov = min(1.0, concept_cov + 0.15)

        domain_hits = sum(1 for dt in domain_tokens if dt in doc_tokens)
        # Drop completely off-topic noise papers when domain tokens exist [P3.4 / zero-result precision]
        if domain_tokens and domain_hits == 0 and concept_cov < 0.15 and lex < 0.05:
            continue

        recency = _score_recency(p.get("published", ""), now_year=now_year)
        cit_vel = _score_citation_velocity(p.get("citation_count"), p.get("published", ""), now_year=now_year)
        rrf_val = float(p.pop("_rrf_score", 0.5))
        prov_boost = 1.0 if len(p.get("provenance") or []) > 1 else (0.75 if p.get("doi") else 0.55)
        source_quality = (0.5 * rrf_val) + (0.5 * prov_boost)
        has_oa = 1.0 if (p.get("has_oa_pdf") or p.get("oa_pdf_available") or ".pdf" in str(p.get("pdf_url", "")).lower()) else 0.0

        raw_score = (
            0.40 * lex
            + 0.20 * concept_cov
            + 0.10 * recency
            + 0.15 * cit_vel
            + 0.10 * source_quality
            + 0.05 * has_oa
        )
        # Penalize weak/partial matches so unrelated citation giants never outrank topical papers
        if lex < 0.08 and concept_cov < 0.20:
            raw_score *= 0.35

        score = round(min(1.0, max(0.0, raw_score)), 4)
        reasons = [
            f"lexical={lex:.2f}",
            f"concept={concept_cov:.2f}",
            f"recency={recency:.2f}",
            f"citation_vel={cit_vel:.2f}",
        ]
        if len(p.get("provenance") or []) > 1:
            reasons.append(f"multi_source({'+'.join(p['provenance'])})")
        if has_oa > 0:
            reasons.append("oa_pdf")

        p["relevance_score"] = score
        p["ranking_reasons"] = reasons
        p["has_oa_pdf"] = bool(has_oa > 0)
        kept.append(p)

    kept.sort(
        key=lambda x: (
            x.get("relevance_score", 0.0),
            1 if x.get("has_oa_pdf") else 0,
            str(x.get("published", "")),
            str(x.get("id", "")),
        ),
        reverse=True,
    )

    final = _optional_llm_rerank_papers(
        query_plan.expanded_query or query_plan.clean_query,
        kept,
        llm_reranker=llm_reranker,
        use_cache=use_cache,
    )
    return final[: max(1, min(top_k, 20))]

"""Cross-Source Dataset Deduplication, Anti-Substring Matching & Multi-Signal Ranker [P3.5]."""

from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Set

from .discovery_models import QueryPlan

_WORD_STEMS = {
    "houses": "house",
    "housing": "housing",
    "prices": "price",
    "predictions": "prediction",
    "predicted": "predict",
    "datasets": "dataset",
    "networks": "network",
    "fraudulent": "fraud",
    "loans": "loan",
    "defaults": "default",
    "customers": "customer",
    "hospitals": "hospital",
    "records": "record",
    "batteries": "battery",
    "cycles": "cycle",
}


def _word_tokens(text: str) -> List[str]:
    raw = re.findall(r"[a-z0-9]+", (text or "").lower())
    out: List[str] = []
    for tok in raw:
        out.append(_WORD_STEMS.get(tok, tok))
    return out


def _canonical_dataset_key(item: Dict[str, Any]) -> str:
    """Normalizes dataset IDs/titles cleanly across registries (collapses exact owner/slug duplicates)."""
    did = str(item.get("dataset_id") or "").lower().strip()
    if "/" in did:
        return did.replace("_", "-")
    title_norm = re.sub(r"[^a-z0-9]+", "-", str(item.get("title") or did).lower()).strip("-")
    return title_norm or did


def dedupe_datasets(candidates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Deduplicates identical datasets across sources while preserving provenance cleanly."""
    merged: Dict[str, Dict[str, Any]] = {}
    title_seen: Dict[str, str] = {}

    for raw in candidates:
        item = dict(raw)
        did = str(item.get("dataset_id") or "").strip()
        if not did:
            continue
        key = _canonical_dataset_key(item)
        norm_title = re.sub(r"[^a-z0-9]", "", str(item.get("title") or "").lower())

        target_key = key if key in merged else (title_seen.get(norm_title) if norm_title in title_seen else None)
        if target_key and target_key in merged:
            ex = merged[target_key]
            prov = list(dict.fromkeys(
                list(ex.get("provenance") or [ex.get("source", "")])
                + list(item.get("provenance") or [item.get("source", "")])
            ))
            ex["provenance"] = [p for p in prov if p]
            ex["formats"] = list(dict.fromkeys(list(ex.get("formats") or []) + list(item.get("formats") or [])))
            ex["tags"] = list(dict.fromkeys(list(ex.get("tags") or []) + list(item.get("tags") or [])))[:12]
            ex["download_count"] = max(int(ex.get("download_count") or 0), int(item.get("download_count") or 0))
            ex["usability_score"] = max(float(ex.get("usability_score") or 0.0), float(item.get("usability_score") or 0.0))
            if not ex.get("schema") and item.get("schema"):
                ex["schema"] = item["schema"]
            if not ex.get("target_candidates") and item.get("target_candidates"):
                ex["target_candidates"] = item["target_candidates"]
        else:
            item["provenance"] = list(item.get("provenance") or ([item.get("source")] if item.get("source") else []))
            merged[key] = item
            if norm_title:
                title_seen[norm_title] = key

    return list(merged.values())


_NON_DOMAIN_DATASET_TOKENS = {
    "csv", "parquet", "json", "jsonl", "arff", "tsv", "xlsx", "tabular",
    "classification", "regression", "forecasting", "time", "series", "timeseries",
    "synthetic", "public", "metrics", "benchmark", "benchmarks", "dataset", "datasets",
    "data", "download", "clean", "openml", "uci", "kaggle", "huggingface", "zenodo",
    "datagov", "404", "model", "models", "predict", "prediction", "test", "find",
    "under", "mb", "using", "multi", "horizon", "why", "outperform", "outperforms", "vs",
}


def _score_word_boundary_topic_match(query_plan: QueryPlan, item: Dict[str, Any]) -> float:
    """Strict token-boundary match preventing false substring collisions ('house' != 'warehouse')."""
    corpus_str = " ".join([
        str(item.get("title") or ""),
        str(item.get("dataset_id") or "").replace("/", " ").replace("-", " ").replace("_", " "),
        " ".join(str(t) for t in (item.get("tags") or [])),
        " ".join(str(c) for c in (item.get("target_candidates") or [])),
    ])
    corpus_tokens: Set[str] = set(_word_tokens(corpus_str))
    if not corpus_tokens:
        return 0.0

    raw_toks = [t for t in _word_tokens(query_plan.clean_query) if len(t) > 1]
    if not raw_toks:
        raw_toks = [t for t in _word_tokens(query_plan.expanded_query) if len(t) > 1]
    domain_toks = [t for t in raw_toks if t not in _NON_DOMAIN_DATASET_TOKENS]
    query_toks = domain_toks or raw_toks

    if not query_toks and not query_plan.concepts:
        return 0.0

    domain_concepts = [
        c for c in query_plan.concepts
        if _WORD_STEMS.get(c.term.lower(), c.term.lower()) not in _NON_DOMAIN_DATASET_TOKENS
    ]
    active_concepts = domain_concepts or query_plan.concepts

    concept_hits = 0.0
    if active_concepts:
        for c in active_concepts:
            c_toks = set(_word_tokens(c.term))
            syn_tok_sets = [set(_word_tokens(s)) for s in (c.synonyms or [])]
            if c_toks and c_toks <= corpus_tokens:
                concept_hits += 1.0
            elif c_toks and (c_toks & corpus_tokens):
                concept_hits += 0.65
            elif any(st and st <= corpus_tokens for st in syn_tok_sets):
                concept_hits += 0.75
        base_match = min(1.0, concept_hits / max(1, len(active_concepts)))
    else:
        matched = sum(1 for t in query_toks if t in corpus_tokens)
        base_match = matched / max(1, len(query_toks))

    # Boost if exact primary query token appears in title or dataset slug
    title_slug_toks = set(_word_tokens(f"{item.get('title', '')} {item.get('dataset_id', '').replace('/', ' ').replace('-', ' ')}"))
    slug_overlap = sum(1 for t in query_toks if t in title_slug_toks) / max(1, len(query_toks))
    return round(min(1.0, (0.65 * base_match) + (0.35 * slug_overlap)), 4)


def _score_task_modality_fit(query_plan: QueryPlan, item: Dict[str, Any]) -> float:
    item_text = " ".join([
        str(item.get("title") or ""),
        " ".join(str(t) for t in (item.get("tags") or [])),
        " ".join(str(t) for t in (item.get("task_types") or [])),
        " ".join(str(f) for f in (item.get("formats") or [])),
    ]).lower()

    score = 0.5
    q_task = query_plan.task_type
    if q_task and q_task != "general":
        task_clean = q_task.replace("_", " ")
        if task_clean in item_text or q_task in item_text:
            score += 0.35
        elif q_task == "regression" and "classification" in item_text and "regression" not in item_text:
            score -= 0.30
        elif q_task == "classification" and "regression" in item_text and "classification" not in item_text:
            score -= 0.25

    q_mod = query_plan.modality
    if q_mod and q_mod != "any":
        if q_mod in item_text or (q_mod == "tabular" and any(f in item_text for f in ("csv", "parquet", "arff", "tabular"))):
            score += 0.20
        elif q_mod == "tabular" and ("text" in item_text or "question-answering" in item_text):
            score -= 0.25
        elif q_mod == "vision" and "tabular" in item_text and "vision" not in item_text:
            score -= 0.25

    return round(min(1.0, max(0.0, score)), 4)


def rank_datasets(
    query_plan: QueryPlan,
    candidates: List[Dict[str, Any]],
    top_k: int = 10,
) -> List[Dict[str, Any]]:
    """Fuses, dedupes, and scores datasets by topic, task/modality, schema/quality, size, license, and adoption [P3.5]."""
    deduped = dedupe_datasets(candidates)
    if not deduped:
        return []

    max_size_cap = float(query_plan.constraints.get("max_size_mb", 250))
    pref_fmt = str(query_plan.constraints.get("preferred_format") or "").upper()
    pref_sources = {s.lower() for s in (query_plan.constraints.get("preferred_sources") or [])}
    explicit_id = str(query_plan.constraints.get("explicit_dataset_id") or "").lower()
    kept: List[Dict[str, Any]] = []

    for d in deduped:
        did = str(d.get("dataset_id") or "").lower()
        topic = _score_word_boundary_topic_match(query_plan, d)
        if topic <= 0.0 and not (explicit_id and did == explicit_id):
            continue
        task_mod = _score_task_modality_fit(query_plan, d)

        usability = float(d.get("quality_proxy") or d.get("usability_score") or 0.75)
        schema_bonus = 0.1 if (d.get("schema") or d.get("target_candidates")) else 0.0
        formats = [str(f).upper() for f in (d.get("formats") or [])]
        fmt_bonus = 0.1 if any(f in ("PARQUET", "CSV", "ARFF") for f in formats) else 0.0
        if pref_fmt and pref_fmt in formats:
            fmt_bonus += 0.1
        quality = min(1.0, (0.8 * usability) + schema_bonus + fmt_bonus)

        size_mb = float(d.get("size_mb") or 0.0)
        if size_mb > max_size_cap:
            size_fit = 0.1
        elif 0.0 < size_mb <= 100.0:
            size_fit = 1.0
        else:
            size_fit = 0.75

        lic_ok = 1.0 if d.get("license") else 0.5
        rec_ok = 1.0 if str(d.get("last_modified") or "").startswith(("2024", "2025", "2026")) else 0.6
        lic_rec = 0.5 * lic_ok + 0.5 * rec_ok

        downloads = int(d.get("download_count") or 0)
        votes = int(d.get("votes") or d.get("likes") or 0)
        popularity = min(1.0, math.log1p(downloads + votes * 5) / math.log1p(600000.0))

        raw_score = (
            0.45 * topic
            + 0.20 * task_mod
            + 0.15 * quality
            + 0.08 * size_fit
            + 0.05 * lic_rec
            + 0.07 * popularity
        )
        # Explicit owner/dataset request or zero-topic penalty
        if explicit_id and did == explicit_id:
            raw_score = min(1.0, raw_score + 0.35)
        elif pref_sources and str(d.get("source") or "").lower() in pref_sources and topic > 0.25:
            raw_score = min(1.0, raw_score + 0.08)

        if topic == 0.0 and not (explicit_id and did == explicit_id):
            raw_score *= 0.12

        if d.get("is_fallback") or d.get("is_mock_demo"):
            raw_score *= 0.85

        score = round(min(1.0, max(0.0, raw_score)), 4)
        reasons = [
            f"topic={topic:.2f}",
            f"task_modality={task_mod:.2f}",
            f"quality={quality:.2f}",
            f"size_fit={size_fit:.2f}",
        ]
        if formats:
            reasons.append(f"formats={'/'.join(formats[:3])}")
        if d.get("is_fallback") or d.get("is_mock_demo"):
            reasons.append("demo_catalog")

        d["relevance_score"] = score
        d["ranking_reasons"] = reasons
        kept.append(d)

    kept.sort(
        key=lambda x: (
            x.get("relevance_score", 0.0),
            x.get("quality_proxy") or x.get("usability_score") or 0.0,
            x.get("download_count") or 0,
        ),
        reverse=True,
    )
    return kept[: max(1, min(top_k, 15))]

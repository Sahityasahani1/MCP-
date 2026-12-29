"""Structured Deterministic & Optional Cached LLM Query Planner [P3.1 / P3.2].

Produces a normalized QueryPlan containing intent, concepts/synonyms, ML task
and modality classification, size/date/OA/format constraints, search variants,
and arXiv/OpenAlex category hints without unnecessary LLM calls.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable, Dict, List, Optional

from .cache import global_cache, normalize_query_text
from .discovery_config import get_discovery_config
from .discovery_models import QueryConcept, QueryPlan
from .query_utils import QUERY_ACRONYMS, expand_search_query, extract_search_keywords

_META_EXACT_PHRASES = (
    "who are you",
    "what can you do",
    "how does amra",
    "how amra works",
    "explain amra",
    "amra architecture",
    "how does the backend work",
    "how does this website",
    "challenge this website",
    "durability of the project",
    "sample input",
    "help me understand amra",
)

_GREETING_WORDS = {"hi", "hello", "hey", "greetings", "help"}

DOMAIN_SYNONYM_ONTOLOGY: Dict[str, List[str]] = {
    **{k: [v] for k, v in QUERY_ACRONYMS.items()},
    "housing": ["house price", "real estate"],
    "house": ["housing", "real estate"],
    "energy": ["electricity load", "power consumption", "hourly energy consumption"],
    "electricity": ["hourly energy consumption", "power consumption"],
    "pjm": ["hourly energy consumption", "electricity load"],
    "hourly": ["hourly energy consumption", "time series"],
    "battery": ["lithium-ion", "cell degradation"],
    "heart": ["cardiac", "clinical survival"],
    "credit": ["credit card", "credit risk"],
    "warehouse": ["inventory", "supply chain"],
    "bike": ["bike sharing", "demand regression"],
    "lightgbm": ["gradient boosted decision trees", "gbdt"],
    "xgboost": ["gradient boosted trees", "gbdt"],
    "transformer": ["self-attention", "attention architecture"],
    "anomaly": ["outlier detection", "fraud detection"],
    "rag": ["retrieval augmented generation", "question answering", "nlp"],
    "dpo": ["direct preference optimization", "question answering", "nlp"],
}

_ARXIV_CATEGORY_HINTS: Dict[str, List[str]] = {
    "gnn": ["cs.LG", "cs.SI"],
    "graph": ["cs.LG", "cs.SI"],
    "fraud": ["cs.CE", "cs.LG"],
    "tabular": ["cs.LG", "stat.ML"],
    "lightgbm": ["cs.LG", "stat.ML"],
    "regression": ["cs.LG", "stat.ML"],
    "classification": ["cs.LG", "stat.ML"],
    "vision": ["cs.CV"],
    "image": ["cs.CV"],
    "vit": ["cs.CV"],
    "nlp": ["cs.CL"],
    "language": ["cs.CL"],
    "dpo": ["cs.CL", "cs.LG"],
    "rag": ["cs.CL", "cs.IR"],
    "healthcare": ["cs.LG", "q-bio.QM"],
    "clinical": ["cs.LG", "q-bio.QM"],
    "battery": ["physics.app-ph", "cs.LG"],
}


def _classify_intent(message: str, clean_query: str) -> tuple[str, Optional[str], List[str]]:
    msg_lower = (message or "").lower().strip()
    local_match = re.search(r"\blocal/([a-zA-Z0-9_\-]+)\b", message or "")
    local_id = f"local/{local_match.group(1)}" if local_match else None
    pdf_urls = re.findall(r"https://[^\s)>\"]+\.pdf\b", message or "")

    if local_id:
        return "local", local_id, pdf_urls

    msg_words = set(re.findall(r"[a-z]+", msg_lower))
    if (bool(msg_words) and msg_words <= _GREETING_WORDS) or any(p in msg_lower for p in _META_EXACT_PHRASES):
        return "meta", None, []

    if pdf_urls and not any(w in msg_lower for w in ("search", "find papers", "find dataset", "dataset")):
        return "pdf", None, pdf_urls

    has_slug = bool(re.search(r"\b[a-zA-Z0-9_-]+/[a-zA-Z0-9_.-]+\b", message or "") and "http" not in msg_lower)
    is_compare = any(k in msg_lower for k in ("compare methodology", "deep dive", "extract from pdf", "read pdf"))
    paper_kw = any(
        re.search(rf"\b{re.escape(w)}\b", msg_lower)
        for w in (
            "paper", "papers", "arxiv", "openalex", "literature", "research", "survey", "surveys",
            "citation", "citations", "methodology", "loss function", "compare", "sota",
            "why", "outperform", "outperforms", "vs", "versus", "neural", "models",
        )
    ) or bool(re.search(r"\b(?:cs|stat|q-bio|physics|math)\.[a-zA-Z-]+\b", msg_lower))

    dataset_kw = has_slug or any(
        re.search(rf"\b{re.escape(w)}\b", msg_lower)
        for w in ("data", "dataset", "datasets", "kaggle", "huggingface", "hugging face", "openml", "uci", "csv", "parquet", "table", "tabular", "clean", "download", "train", "ingest", "regression dataset", "classification dataset")
    )

    if is_compare and not dataset_kw:
        return "compare", None, pdf_urls
    if paper_kw and not dataset_kw:
        return "papers", None, pdf_urls
    if dataset_kw and not paper_kw:
        return "datasets", None, pdf_urls
    if paper_kw and dataset_kw:
        return "both", None, pdf_urls
    if clean_query:
        return "both", None, pdf_urls
    return "meta", None, []


def _detect_task_and_modality(msg_lower: str) -> tuple[str, str]:
    task_type = "general"
    if any(w in msg_lower for w in ("forecast", "forecasting", "horizon", "time series", "timeseries", "temporal")):
        task_type = "time_series"
    elif any(w in msg_lower for w in ("regression", "house price", "housing price", "median house", "rmse", "continuous")):
        task_type = "regression"
    elif any(w in msg_lower for w in ("question answering", "qa ", "squad", "dpo", "rag", "translation")):
        task_type = "question_answering"
    elif any(w in msg_lower for w in ("classification", "churn", "fraud", "default risk", "binary", "income", "imbalanced", "heart failure")):
        task_type = "classification"

    modality = "any"
    if any(w in msg_lower for w in ("vision", "image", "images", "vit", "cs.cv", "ocr")):
        modality = "vision"
    elif any(w in msg_lower for w in ("nlp", "language model", "rag", "dpo", "text", "cs.cl", "question answering")):
        modality = "nlp"
    elif any(w in msg_lower for w in ("time series", "timeseries", "hourly", "energy", "battery", "degradation")):
        modality = "timeseries"
    elif any(w in msg_lower for w in ("tabular", "csv", "parquet", "table", "lightgbm", "xgboost", "churn", "housing", "house", "census", "fraud", "credit")):
        modality = "tabular"
    elif any(w in msg_lower for w in ("graph neural", "gnn", "gcn")):
        modality = "graph"
    elif task_type in ("regression", "classification"):
        modality = "tabular"

    return task_type, modality


def _extract_constraints(message: str, msg_lower: str) -> tuple[Dict[str, Any], Optional[str]]:
    constraints: Dict[str, Any] = {}
    date_from: Optional[str] = None

    size_m = re.search(r"(?:under|less than|below|max|<)\s*(\d+(?:\.\d+)?)\s*(?:mb|megabytes?)", msg_lower)
    if size_m:
        constraints["max_size_mb"] = int(float(size_m.group(1)))

    year_m = re.search(r"(?:after|since|from)\s*(20\d{2})", msg_lower)
    if year_m:
        date_from = f"{year_m.group(1)}-01-01"
        constraints["date_from"] = date_from

    if any(w in msg_lower for w in ("open access", "open-access", "free pdf", "oa pdf", "verified pdf")):
        constraints["require_oa_pdf"] = True

    if any(w in msg_lower for w in ("high citation", "high-citation", "most cited", "top cited")):
        constraints["sort_by"] = "cited_by_count"

    for fmt in ("parquet", "csv", "jsonl", "arff"):
        if re.search(rf"\b{fmt}\b", msg_lower):
            constraints["preferred_format"] = fmt.upper()
            break

    sources = []
    for key, label in (
        ("arxiv", "arXiv"),
        ("openalex", "OpenAlex"),
        ("kaggle", "Kaggle"),
        ("hugging face", "Hugging Face"),
        ("huggingface", "Hugging Face"),
        ("openml", "OpenML"),
        ("uci", "UCI"),
        ("zenodo", "Zenodo"),
        ("data.gov", "Data.gov"),
    ):
        if key in msg_lower and label not in sources:
            sources.append(label)
    if sources:
        constraints["preferred_sources"] = sources

    slug_m = re.search(r"\b([a-zA-Z0-9_-]+/[a-zA-Z0-9_.-]+)\b", message or "")
    if slug_m and "http" not in msg_lower and not slug_m.group(1).startswith("local/"):
        constraints["explicit_dataset_id"] = slug_m.group(1)

    return constraints, date_from


def build_deterministic_query_plan(message: str) -> QueryPlan:
    """Builds a structured, duplicate-free QueryPlan deterministically from user message."""
    msg_lower = (message or "").lower().strip()
    clean_q = extract_search_keywords(message)
    expanded_q = expand_search_query(clean_q)
    intent, local_id, pdf_urls = _classify_intent(message, clean_q)
    task_type, modality = _detect_task_and_modality(msg_lower)
    constraints, date_from = _extract_constraints(message, msg_lower)
    if local_id:
        constraints["local_dataset_id"] = local_id
    if pdf_urls:
        constraints["pdf_urls"] = pdf_urls

    tokens = clean_q.split()
    concepts: List[QueryConcept] = []
    seen_terms = set()
    for tok in tokens:
        if tok in seen_terms:
            continue
        seen_terms.add(tok)
        syns: List[str] = []
        if tok in DOMAIN_SYNONYM_ONTOLOGY:
            for s in DOMAIN_SYNONYM_ONTOLOGY[tok]:
                if s.lower() != tok.lower() and s.lower() not in syns:
                    syns.append(s)
        concepts.append(QueryConcept(term=tok, synonyms=syns[:3]))

    # Explicit arXiv category hints
    categories: List[str] = []
    for cat in re.findall(r"\b(?:cs|stat|q-bio|physics|math)\.[a-zA-Z-]+\b", message or ""):
        if cat not in categories:
            categories.append(cat)
    for tok in tokens:
        for c in _ARXIV_CATEGORY_HINTS.get(tok, []):
            if c not in categories:
                categories.append(c)
    categories = categories[:3]

    # Build 2-3 diverse, deduplicated query variants
    variants: List[str] = []
    for cand in (clean_q, expanded_q):
        norm_c = normalize_query_text(cand)
        if norm_c and norm_c not in variants:
            variants.append(norm_c)
    # Compact core variant when expanded/clean query has >= 4 words
    if len(tokens) >= 4:
        core_variant = " ".join(tokens[:3])
        if core_variant not in variants:
            variants.append(core_variant)

    return QueryPlan(
        intent=intent,  # type: ignore[arg-type]
        concepts=concepts[:8],
        clean_query=clean_q,
        expanded_query=expanded_q,
        task_type=task_type,
        modality=modality,
        constraints=constraints,
        query_variants=variants[:3],
        categories=categories,
        date_from=date_from,
    )


def plan_query(
    message: str,
    llm_caller: Optional[Callable[[str], str]] = None,
    model_name: str = "deterministic",
    use_cache: bool = True,
) -> QueryPlan:
    """Plans search strategy using deterministic rules and optional cached LLM enhancement [P3.1 / P3.2]."""
    base_plan = build_deterministic_query_plan(message)
    cfg = get_discovery_config()
    if not cfg.ENABLE_LLM_QUERY_PLANNER or base_plan.intent in ("meta", "local", "pdf") or llm_caller is None:
        return base_plan

    norm_msg = normalize_query_text(message)
    prompt = (
        "Return strict JSON matching QueryPlan keys (intent,clean_query,expanded_query,task_type,modality,"
        "query_variants,categories,date_from) for query: "
        + norm_msg[: cfg.MIN_LLM_PLANNER_INPUT_TOKENS * 3]
    )
    prompt_hash = hashlib.md5(prompt.encode("utf-8")).hexdigest()[:12]
    cache_params = {"query": norm_msg, "model": model_name, "prompt_hash": prompt_hash}

    if use_cache:
        cached = global_cache.get("llm_query_planner", cache_params, namespace="planner")
        if isinstance(cached, dict):
            try:
                return QueryPlan.model_validate(cached)
            except Exception:
                pass

    try:
        raw_out = llm_caller(prompt)
        # Respect strict token output budget cleanly
        max_chars = cfg.MIN_LLM_PLANNER_OUTPUT_TOKENS * 6
        if not isinstance(raw_out, str) or len(raw_out) > max_chars:
            return base_plan
        start = raw_out.find("{")
        end = raw_out.rfind("}")
        if start == -1 or end <= start:
            return base_plan
        parsed = json.loads(raw_out[start : end + 1])
        merged = {**base_plan.model_dump(), **{k: v for k, v in parsed.items() if v is not None}}
        validated = QueryPlan.model_validate(merged)
        if use_cache:
            global_cache.set(
                "llm_query_planner",
                cache_params,
                validated.model_dump(),
                ttl_seconds=cfg.LLM_CACHE_TTL,
                namespace="planner",
                source_status="ok",
            )
        return validated
    except Exception:
        return base_plan

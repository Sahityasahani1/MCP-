"""Shared query normalization, stopword stripping, and duplicate-free acronym expansion [P1.3]."""

from __future__ import annotations

import re
from typing import Dict, List, Tuple

QUERY_ACRONYMS: Dict[str, str] = {
    "gnn": "graph neural network",
    "gnns": "graph neural network",
    "llm": "large language model",
    "llms": "large language model",
    "sota": "state of the art",
    "rl": "reinforcement learning",
    "nlp": "natural language processing",
    "cv": "computer vision",
    "vit": "vision transformer",
    "pinn": "physics informed neural network",
    "pinns": "physics informed neural network",
    "dpo": "direct preference optimization",
    "rag": "retrieval augmented generation",
    "ehr": "electronic health records",
    "fraud": "fraud detection",
    "churn": "customer churn",
    "tabular": "tabular dataset classification",
}

STOP_PHRASES: Tuple[str, ...] = (
    "can you find me",
    "find me",
    "can you",
    "please find",
    "show me",
    "give me",
    "search for",
    "look for",
    "i want to find",
    "i need",
    "looking for",
    "recent papers on",
    "academic papers on",
    "papers about",
    "paper about",
    "papers on",
    "paper on",
    "literature on",
    "source datasets for",
    "source dataset for",
    "datasets for",
    "dataset for",
    "datasets on",
    "dataset on",
    "benchmark dataset to",
    "benchmark to test them",
    "benchmark dataset",
    "and clean it",
    "and clean a",
    "and download",
    "to test them",
    "to test it",
)

GENERIC_SEARCH_STOPWORDS = {
    "a", "an", "the", "and", "or", "in", "on", "at", "to", "for", "of", "with",
    "by", "from", "up", "about", "into", "over", "after", "before", "is", "are",
    "was", "were", "be", "been", "being", "have", "has", "had", "do", "does",
    "did", "can", "could", "will", "would", "should", "some", "any", "this",
    "that", "these", "those", "my", "your", "its", "their", "our", "all",
    "both", "each", "few", "more", "most", "other", "such", "only", "own",
    "same", "so", "than", "too", "very", "just", "now", "please", "explain",
    "compare", "methodology", "loss", "function", "paper", "papers", "dataset",
    "datasets", "data", "benchmark", "benchmarks", "clean", "cleaned",
    "cleaning", "recent", "source", "sourced", "find", "search", "verified",
    "matching", "locate", "train", "baseline", "model", "models", "using",
    "based", "vs", "high", "citation", "citations", "high-citation", "top",
    "best", "good", "predict", "predicting", "prediction", "available",
}

SHORT_DOMAIN_TOKENS = {"rl", "cv", "ai", "ml", "qa", "oa", "hf", "3d"}


def _dedupe_tokens_preserve_order(tokens: List[str]) -> List[str]:
    """Deduplicates tokens case-insensitively while preserving sequence order."""
    seen = set()
    out: List[str] = []
    for tok in tokens:
        norm = tok.lower().strip()
        if not norm or norm in seen:
            continue
        seen.add(norm)
        out.append(norm)
    return out


def extract_search_keywords(raw_text: str) -> str:
    """Strips boilerplate & duplicates cleanly; returns '' for empty or stopword-only text."""
    if not raw_text or not raw_text.strip():
        return ""
    cleaned = raw_text.lower()
    for phrase in STOP_PHRASES:
        cleaned = cleaned.replace(phrase, " ")
    # Remove punctuation except internal hyphens, dots in arXiv categories (cs.lg), and alphanumeric chars
    cleaned = re.sub(r"[^\w\s.-]", " ", cleaned)
    tokens: List[str] = []
    for raw_tok in cleaned.split():
        tok = raw_tok.strip(".-")
        if not tok:
            continue
        if tok in GENERIC_SEARCH_STOPWORDS:
            continue
        if len(tok) > 2 or tok in SHORT_DOMAIN_TOKENS or tok in QUERY_ACRONYMS:
            tokens.append(tok)
    deduped = _dedupe_tokens_preserve_order(tokens)
    return " ".join(deduped).strip()


def expand_search_query(raw_query: str) -> str:
    """Expands domain abbreviations without duplicating existing tokens or consecutive terms."""
    if not raw_query or not raw_query.strip():
        return ""
    raw_tokens = [
        re.sub(r"[^\w.-]", "", t).strip(".-").lower()
        for t in raw_query.split()
    ]
    raw_tokens = [t for t in raw_tokens if t]
    if not raw_tokens:
        return ""

    # Pre-scan all raw content tokens so expanding 'churn' -> 'customer churn' does not repeat adjacent 'customer'
    existing_set = set(raw_tokens)
    expanded: List[str] = []
    seen_expanded = set()

    for idx, tok in enumerate(raw_tokens):
        if tok in QUERY_ACRONYMS:
            phrase_tokens = QUERY_ACRONYMS[tok].split()
            for p_tok in phrase_tokens:
                # If the token is already present later in raw_tokens (e.g. 'fraud detection'), keep original position
                if p_tok in seen_expanded:
                    continue
                if p_tok != tok and p_tok in existing_set and p_tok in raw_tokens[idx:]:
                    continue
                seen_expanded.add(p_tok)
                expanded.append(p_tok)
            if tok not in seen_expanded and tok not in ("gnn", "gnns", "llm", "llms", "sota", "rl", "nlp", "cv", "vit", "pinn", "pinns", "dpo", "rag", "ehr"):
                seen_expanded.add(tok)
                expanded.append(tok)
        else:
            if tok not in seen_expanded:
                seen_expanded.add(tok)
                expanded.append(tok)

    return " ".join(expanded).strip()


def build_canonical_query_pair(raw_text: str) -> Tuple[str, str]:
    """Produces consistent (clean_query, expanded_query) pair for downstream discovery tools."""
    clean = extract_search_keywords(raw_text)
    if not clean:
        return "", ""
    expanded = expand_search_query(clean)
    return clean, expanded

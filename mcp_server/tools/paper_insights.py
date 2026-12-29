"""Structured PaperInsight Extraction & Multi-Paper Comparison Service [P4.4].

Extracts deterministic grounded fields (problem, method, dataset, metrics,
results, limitations, cited excerpts) from verified academic PDFs, with an
optional cached LLM synthesis hook gated by ENABLE_LLM_PAPER_INSIGHTS=false.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable, Dict, List, Optional

from .cache import global_cache, normalize_query_text
from .discovery_config import get_discovery_config
from .discovery_models import PaperExcerpt, PaperInsight
from .pdf_reader_tool import extract_paper_insights

_METRIC_PATTERN = re.compile(
    r"\b(?:AUC|ROC-AUC|PR-AUC|F1(?:-score)?|Recall(?:@\d+)?|Precision|Accuracy|RMSE|MAE|nDCG(?:@\d+)?|MRR)\b",
    re.IGNORECASE,
)
_DATASET_HINT_PATTERN = re.compile(
    r"\b(?:YelpChi|Amazon|Elliptic|CreditCard|MIMIC|eICU|PJM|OpenML|UCI|Kaggle|California Housing|Telco|SQuAD|benchmark\s+datasets?|dataset)\b",
    re.IGNORECASE,
)


def _split_sentences(text: str) -> List[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])", text or "") if len(s.strip()) >= 15]


def _pick_sentence(sentences: List[str], keywords: tuple[str, ...], fallback: str = "") -> str:
    for s in sentences:
        low = s.lower()
        if any(k in low for k in keywords):
            return s[:320]
    return fallback[:320]


def _deterministic_insight_fields(
    cited: List[PaperExcerpt],
    summary_snippet: str,
    title: str = "",
) -> Dict[str, str]:
    by_section: Dict[str, List[str]] = {}
    all_sentences: List[str] = []
    for ex in cited:
        sents = _split_sentences(ex.text)
        by_section.setdefault(ex.section, []).extend(sents)
        all_sentences.extend(sents)
    if summary_snippet:
        all_sentences.extend(_split_sentences(summary_snippet))

    intro_sents = by_section.get("Abstract", []) + by_section.get("Introduction", []) + all_sentences
    method_sents = by_section.get("Methodology", []) + all_sentences
    exp_sents = by_section.get("Experiments", []) + all_sentences
    res_sents = by_section.get("Results", []) + by_section.get("Experiments", []) + all_sentences
    lim_sents = by_section.get("Limitations", []) + by_section.get("Conclusion", []) + all_sentences

    problem = _pick_sentence(
        intro_sents,
        ("problem", "challenge", "camouflage", "imbalanced", "address", "propose", "outperform", "task"),
        fallback=(intro_sents[0] if intro_sents else title),
    )
    method = _pick_sentence(
        method_sents,
        ("method", "architecture", "focal loss", "loss", "sampling", "reinforcement", "attention", "framework", "propose", "tree", "gnn", "gradient"),
        fallback=(method_sents[0] if method_sents else ""),
    )

    ds_matches: List[str] = []
    for s in exp_sents:
        for m in _DATASET_HINT_PATTERN.findall(s):
            if m not in ds_matches:
                ds_matches.append(m)
    dataset = ", ".join(ds_matches[:6]) if ds_matches else _pick_sentence(exp_sents, ("dataset", "benchmark", "evaluate", "evaluated"))

    metric_hits: List[str] = []
    for s in res_sents:
        for m in _METRIC_PATTERN.findall(s):
            if m.upper() not in [x.upper() for x in metric_hits]:
                metric_hits.append(m)
    metrics = ", ".join(metric_hits[:6])

    results = _pick_sentence(
        res_sents,
        ("%", "outperform", "achieve", "auc", "f1", "rmse", "improve", "score", "gain"),
        fallback=(res_sents[0] if res_sents else ""),
    )
    limitations = _pick_sentence(
        lim_sents,
        ("limitation", "future", "caveat", "drawback", "bound", "memory", "latency", "small"),
        fallback="",
    )

    return {
        "problem": problem,
        "method": method,
        "dataset": dataset,
        "metrics": metrics,
        "results": results,
        "limitations": limitations,
    }


def extract_structured_paper_insight(
    pdf_url: str,
    focus_query: str = "",
    title: str = "",
    max_excerpts: int = 6,
    use_cache: bool = True,
    pdf_extractor: Optional[Callable[..., Dict[str, Any]]] = None,
    llm_summarizer: Optional[Callable[[str, List[Dict[str, Any]]], Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """Extracts a validated PaperInsight dictionary grounded in cited PDF chunks [P4.4]."""
    extractor = pdf_extractor or extract_paper_insights
    cfg = get_discovery_config()
    raw = extractor(
        pdf_url=pdf_url,
        focus_query=focus_query,
        max_excerpts=min(max_excerpts, cfg.MIN_LLM_PDF_CHUNKS),
        use_cache=use_cache,
    )

    cited_raw = raw.get("cited_excerpts") or []
    cited: List[PaperExcerpt] = []
    for item in cited_raw:
        if isinstance(item, PaperExcerpt):
            cited.append(item)
        elif isinstance(item, dict) and item.get("text"):
            cited.append(PaperExcerpt(**item))
    if not cited and raw.get("excerpts"):
        for idx, txt in enumerate(raw["excerpts"], start=1):
            if isinstance(txt, str) and txt.strip():
                cited.append(PaperExcerpt(page=idx, section="General", text=txt[:600], score=1.0))

    summary_snippet = str(raw.get("summary_snippet") or "")
    fields = _deterministic_insight_fields(cited, summary_snippet, title=title)

    # Optional strictly capped cached LLM synthesis (disabled by default)
    if cfg.ENABLE_LLM_PAPER_INSIGHTS and llm_summarizer is not None and cited:
        chunk_dicts = [c.model_dump() for c in cited[: cfg.MIN_LLM_PDF_CHUNKS]]
        cache_key = {
            "url": pdf_url,
            "query": normalize_query_text(focus_query),
            "hash": hashlib.md5(json.dumps(chunk_dicts, sort_keys=True).encode("utf-8")).hexdigest()[:12],
        }
        llm_fields: Optional[Dict[str, Any]] = None
        if use_cache:
            cached = global_cache.get("llm_paper_insight", cache_key, namespace="planner")
            if isinstance(cached, dict):
                llm_fields = cached
        if llm_fields is None:
            try:
                res = llm_summarizer(focus_query or title, chunk_dicts)
                if isinstance(res, dict):
                    llm_fields = res
                    if use_cache:
                        global_cache.set(
                            "llm_paper_insight",
                            cache_key,
                            res,
                            ttl_seconds=cfg.LLM_CACHE_TTL,
                            namespace="planner",
                            source_status="ok",
                        )
            except Exception:
                llm_fields = None
        if llm_fields:
            for k in ("problem", "method", "dataset", "metrics", "results", "limitations"):
                if llm_fields.get(k):
                    fields[k] = str(llm_fields[k])[:400]

    insight = PaperInsight(
        pdf_url=str(raw.get("pdf_url") or pdf_url),
        status=raw.get("status", "success") if raw.get("status") in ("success", "partial", "no_match", "error") else "success",
        extraction_method=str(raw.get("extraction_method") or "pypdf"),
        pages_scanned=int(raw.get("pages_scanned") or 0),
        extracted_chars=int(raw.get("extracted_chars") or 0),
        problem=fields["problem"],
        method=fields["method"],
        dataset=fields["dataset"],
        metrics=fields["metrics"],
        results=fields["results"],
        limitations=fields["limitations"],
        excerpts=cited,
        warnings=list(raw.get("warnings") or []),
    )
    return insight.model_dump()


def compare_papers_insights(
    paper_items: List[Dict[str, Any]],
    focus_query: str = "",
    max_papers: int = 3,
    use_cache: bool = True,
    pdf_extractor: Optional[Callable[..., Dict[str, Any]]] = None,
    llm_summarizer: Optional[Callable[[str, List[Dict[str, Any]]], Dict[str, str]]] = None,
) -> List[Dict[str, Any]]:
    """Builds structured side-by-side PaperInsight entries across up to 3 candidate papers."""
    out: List[Dict[str, Any]] = []
    for p in paper_items[: max(1, min(max_papers, 5))]:
        url = str(p.get("pdf_url") or "")
        if not url:
            continue
        try:
            res = extract_structured_paper_insight(
                pdf_url=url,
                focus_query=focus_query,
                title=str(p.get("title") or ""),
                use_cache=use_cache,
                pdf_extractor=pdf_extractor,
                llm_summarizer=llm_summarizer,
            )
            res["title"] = p.get("title", "")
            res["paper_id"] = p.get("id", "")
            out.append(res)
        except Exception as exc:
            out.append(
                PaperInsight(
                    pdf_url=url,
                    status="error",
                    extraction_method="none",
                    warnings=[str(exc)],
                ).model_dump()
            )
    return out

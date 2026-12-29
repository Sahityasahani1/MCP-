"""Hugging Face Datasets Hub Discovery Tool [P1.1 / P2.3].

Searches open-source machine learning datasets via Hugging Face Hub REST API
with modality/format/task filtering, sort by downloads, variant queries,
rich metadata (license, tags, last_modified, gated, quality_proxy), HF_TOKEN support,
retry/backoff on transient HTTP errors, and namespace-isolated TTL caching.
"""

from __future__ import annotations

import json
import os
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from .cache import global_cache, normalize_query_text
from .discovery_config import get_discovery_config
from .discovery_models import SearchEnvelope, SearchSourceStatus

DATASET_ID_REGEX = re.compile(r"^[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+$")

HF_BENCHMARK_CATALOG = [
    {
        "dataset_id": "vitaliy-sharandin/synthetic-fraud-detection",
        "title": "Synthetic Fraud Detection (Tabular)",
        "size_mb": 42.0,
        "usability_score": 0.89,
        "url": "https://huggingface.co/datasets/vitaliy-sharandin/synthetic-fraud-detection",
        "download_count": 8500,
        "likes": 45,
        "tags": ["modality:tabular", "format:parquet", "license:mit", "fraud"],
        "formats": ["PARQUET"],
        "task_types": ["tabular-classification"],
        "license": "mit",
        "source": "Hugging Face",
        "is_mock_demo": True,
        "is_fallback": True,
    },
    {
        "dataset_id": "scikit-learn/adult-census-income",
        "title": "Adult Census Income Benchmark",
        "size_mb": 3.8,
        "usability_score": 0.95,
        "url": "https://huggingface.co/datasets/scikit-learn/adult-census-income",
        "download_count": 92000,
        "likes": 120,
        "tags": ["modality:tabular", "format:parquet", "license:cc0-1.0", "classification"],
        "formats": ["PARQUET"],
        "task_types": ["tabular-classification"],
        "license": "cc0-1.0",
        "source": "Hugging Face",
        "is_mock_demo": True,
        "is_fallback": True,
    },
    {
        "dataset_id": "mstz/heart-failure",
        "title": "Heart Failure Clinical Records",
        "size_mb": 0.5,
        "usability_score": 0.92,
        "url": "https://huggingface.co/datasets/mstz/heart-failure",
        "download_count": 18500,
        "likes": 38,
        "tags": ["modality:tabular", "format:csv", "license:cc-by-4.0", "healthcare"],
        "formats": ["CSV"],
        "task_types": ["tabular-classification"],
        "license": "cc-by-4.0",
        "source": "Hugging Face",
        "is_mock_demo": True,
        "is_fallback": True,
    },
]


def _hf_headers() -> Dict[str, str]:
    headers = {
        "User-Agent": "AMRA-Research-Agent/3.0",
        "Accept": "application/json",
    }
    tok = (os.getenv("HF_TOKEN") or os.getenv("HUGGINGFACE_TOKEN") or "").strip()
    if tok and tok not in ("your_hf_token", "none", "null"):
        headers["Authorization"] = f"Bearer {tok}"
    return headers


def _format_title(dataset_id: str) -> str:
    name_part = dataset_id.split("/")[-1] if "/" in dataset_id else dataset_id
    return name_part.replace("-", " ").replace("_", " ").title()


def _estimate_size_mb(tags: List[str]) -> float:
    for tag in tags:
        if tag.startswith("size_categories:"):
            cat = tag.split(":", 1)[-1]
            if "n<1K" in cat:
                return 0.2
            if "1K<n<10K" in cat:
                return 1.5
            if "10K<n<100K" in cat:
                return 12.0
            if "100K<n<1M" in cat:
                return 48.0
            if "1M<n<10M" in cat:
                return 120.0
            if "10M<n<100M" in cat:
                return 220.0
    return 15.0


def _compute_quality_metrics(downloads: int, likes: int, tags: List[str], gated: bool) -> Dict[str, Any]:
    formats = sorted({t.split(":", 1)[1].upper() for t in tags if t.startswith("format:")})
    task_types = [t.split(":", 1)[1] for t in tags if t.startswith("task_categories:")]
    licenses = [t.split(":", 1)[1] for t in tags if t.startswith("license:")]
    modalities = [t.split(":", 1)[1] for t in tags if t.startswith("modality:")]

    score = 0.50
    if licenses:
        score += 0.12
    if any(f in ("PARQUET", "CSV", "JSON", "JSONL") for f in formats):
        score += 0.15
    if any("tabular" in m or "tabular" in t for m in modalities for t in ([""] + task_types)) or "modality:tabular" in tags:
        score += 0.08
    if downloads > 0:
        score += min(0.10, (downloads / 10000.0) * 0.10)
    if likes > 0:
        score += min(0.05, (likes / 100.0) * 0.05)
    if gated:
        score -= 0.12

    quality_proxy = round(min(0.99, max(0.25, score)), 2)
    return {
        "formats": formats,
        "task_types": task_types,
        "license": licenses[0] if licenses else "",
        "modalities": modalities,
        "quality_proxy": quality_proxy,
        "usability_score": quality_proxy,
    }


def _parse_hf_item(item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    dataset_id = str(item.get("id") or "").strip()
    if not dataset_id:
        return None
    downloads = int(item.get("downloads", 0) or 0)
    likes = int(item.get("likes", 0) or 0)
    gated = bool(item.get("gated", False))
    tags = [str(t) for t in (item.get("tags") or [])]
    meta = _compute_quality_metrics(downloads, likes, tags, gated)
    return {
        "dataset_id": dataset_id,
        "title": _format_title(dataset_id),
        "size_mb": _estimate_size_mb(tags),
        "url": f"https://huggingface.co/datasets/{dataset_id}",
        "download_count": downloads,
        "likes": likes,
        "tags": tags[:12],
        "last_modified": str(item.get("lastModified") or ""),
        "gated": gated,
        "source": "Hugging Face",
        "is_mock_demo": False,
        "is_fallback": False,
        **meta,
    }


def find_huggingface_datasets_envelope(
    query: str,
    max_results: int = 20,
    use_cache: bool = True,
    modality: Optional[str] = None,
    file_format: Optional[str] = None,
    task_category: Optional[str] = None,
    query_variants: Optional[List[str]] = None,
) -> SearchEnvelope:
    """Discovers public datasets on Hugging Face Hub with filters, retries, and SearchEnvelope status."""
    cfg = get_discovery_config()
    if not cfg.ENABLE_HUGGINGFACE_CONNECTOR:
        return SearchEnvelope(
            items=[],
            sources=[SearchSourceStatus(source="Hugging Face", status="skipped", message="Hugging Face connector disabled.")],
            query=query,
        )

    clean_query = normalize_query_text(query)
    if not clean_query and not query_variants:
        return SearchEnvelope(
            items=[],
            sources=[SearchSourceStatus(source="Hugging Face", status="zero_results", message="Empty search query.")],
            query=query,
        )

    limit = max(1, min(max_results, 20))
    filters: List[str] = []
    if modality:
        filters.append(f"modality:{modality}")
    if file_format:
        filters.append(f"format:{file_format.lower()}")
    if task_category:
        filters.append(f"task_categories:{task_category}")

    cache_params = {
        "query": clean_query,
        "max_results": limit,
        "filters": filters,
        "variants": [normalize_query_text(v) for v in (query_variants or []) if v.strip()],
    }
    t0 = time.perf_counter()

    if use_cache:
        cached_live, _ = global_cache.get_with_meta("hf_dataset_search", cache_params, namespace="live")
        if cached_live is not None:
            return SearchEnvelope(
                items=cached_live,
                sources=[
                    SearchSourceStatus(
                        source="Hugging Face",
                        status="ok",
                        cached=True,
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                        result_count=len(cached_live),
                    )
                ],
                query=query,
            )
        cached_zero, _ = global_cache.get_with_meta("hf_dataset_search", cache_params, namespace="zero_result")
        if cached_zero is not None:
            return SearchEnvelope(
                items=[],
                sources=[
                    SearchSourceStatus(
                        source="Hugging Face",
                        status="zero_results",
                        message="No matching Hugging Face datasets found (cached).",
                        cached=True,
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                        result_count=0,
                    )
                ],
                query=query,
            )

    def _fetch_hf_api(search_term: str) -> List[Dict[str, Any]]:
        query_pairs: List[tuple[str, Any]] = [
            ("search", search_term),
            ("sort", "downloads"),
            ("direction", "-1"),
            ("limit", limit),
            ("full", "true"),
        ]
        for flt in filters:
            query_pairs.append(("filter", flt))
        url = f"https://huggingface.co/api/datasets?{urllib.parse.urlencode(query_pairs)}"

        last_exc: Optional[Exception] = None
        for attempt in range(cfg.SEARCH_RETRY_ATTEMPTS):
            try:
                req = urllib.request.Request(url, headers=_hf_headers())
                with urllib.request.urlopen(req, timeout=cfg.SEARCH_TIMEOUT_SECONDS) as response:
                    raw_items = json.loads(response.read().decode("utf-8"))
                parsed = []
                for item in raw_items or []:
                    ds = _parse_hf_item(item)
                    if ds:
                        parsed.append(ds)
                return parsed
            except urllib.error.HTTPError as http_err:
                last_exc = http_err
                if http_err.code not in (429, 500, 502, 503, 504) or attempt >= cfg.SEARCH_RETRY_ATTEMPTS - 1:
                    raise
            except Exception as exc:
                last_exc = exc
                if attempt >= cfg.SEARCH_RETRY_ATTEMPTS - 1:
                    raise
            time.sleep(min(4.0, (0.3 * (2 ** attempt)) + random.uniform(0.0, 0.2)))
        if last_exc:
            raise last_exc
        return []

    search_candidates = [clean_query] if clean_query else []
    for var in (query_variants or []):
        nv = normalize_query_text(var)
        if nv and nv not in search_candidates:
            search_candidates.append(nv)

    try:
        merged: List[Dict[str, Any]] = []
        seen_ids = set()
        for idx, cand in enumerate(search_candidates[:3]):
            batch = _fetch_hf_api(cand)
            if not batch and idx == 0:
                terms = [w for w in cand.split() if len(w) > 3]
                if len(terms) >= 2:
                    batch = _fetch_hf_api(" ".join(terms[-2:]))
                if not batch:
                    for term in terms[:2]:
                        batch = _fetch_hf_api(term)
                        if batch:
                            break
            for item in batch:
                did = item["dataset_id"].lower()
                if did not in seen_ids:
                    seen_ids.add(did)
                    merged.append(item)
            if len(merged) >= limit:
                break

        results = merged[:limit]
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if not results:
            if use_cache:
                global_cache.set_for_status("hf_dataset_search", cache_params, [], source_status="zero_results")
            return SearchEnvelope(
                items=[],
                sources=[
                    SearchSourceStatus(
                        source="Hugging Face",
                        status="zero_results",
                        message="No matching Hugging Face datasets found.",
                        latency_ms=latency_ms,
                        result_count=0,
                    )
                ],
                query=query,
            )

        if use_cache:
            global_cache.set_for_status("hf_dataset_search", cache_params, results, source_status="ok")
        return SearchEnvelope(
            items=results,
            sources=[SearchSourceStatus(source="Hugging Face", status="ok", latency_ms=latency_ms, result_count=len(results))],
            query=query,
        )

    except Exception as exc:
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if cfg.DEMO_MODE:
            q_tokens = clean_query.lower().split()
            matched = [
                {**cat, "is_mock_demo": True, "is_fallback": True}
                for cat in HF_BENCHMARK_CATALOG
                if any(t in cat["dataset_id"].lower() or any(t in tag for tag in cat["tags"]) for t in q_tokens)
            ]
            demo_items = matched[:limit]
            if use_cache and demo_items:
                global_cache.set_for_status("hf_dataset_search", cache_params, demo_items, source_status="degraded")
            return SearchEnvelope(
                items=demo_items,
                sources=[
                    SearchSourceStatus(
                        source="Hugging Face",
                        status="degraded" if demo_items else "error",
                        message=f"Hugging Face API unavailable; demo catalog served ({str(exc)[:80]}).",
                        latency_ms=latency_ms,
                        result_count=len(demo_items),
                        is_demo=bool(demo_items),
                    )
                ],
                degraded=True,
                warnings=["Hugging Face Hub unavailable; curated demo items shown because DEMO_MODE=true."],
                query=query,
            )

        return SearchEnvelope(
            items=[],
            sources=[
                SearchSourceStatus(
                    source="Hugging Face",
                    status="error",
                    message=f"Hugging Face search failed: {str(exc)[:120]}",
                    latency_ms=latency_ms,
                    result_count=0,
                )
            ],
            degraded=True,
            warnings=["Hugging Face search failed; no fallback catalog substituted."],
            query=query,
        )


def find_huggingface_datasets(
    query: str,
    max_results: int = 5,
    use_cache: bool = True,
) -> List[Dict[str, Any]]:
    """Backward-compatible wrapper returning Hugging Face dataset metadata."""
    return list(
        find_huggingface_datasets_envelope(
            query=query,
            max_results=max_results,
            use_cache=use_cache,
        ).items
    )


def download_huggingface_dataset(
    dataset_id: str,
    target_dir: str = "./data/raw",
    max_size_mb: int = 250,
    allow_demo_fallback: Optional[bool] = None,
) -> Dict[str, Any]:
    """Downloads a tabular Parquet slice from Hugging Face Hub. Never generates synthetic CSVs unless demo mode is active."""
    if not DATASET_ID_REGEX.match(dataset_id) or ".." in dataset_id:
        raise ValueError(f"Invalid Hugging Face dataset_id: '{dataset_id}'.")

    cfg = get_discovery_config()
    demo_ok = cfg.DEMO_MODE if allow_demo_fallback is None else allow_demo_fallback

    sanitized_folder = dataset_id.replace("/", "_")
    output_path = Path(target_dir).resolve() / sanitized_folder
    output_path.mkdir(parents=True, exist_ok=True)

    last_error: Optional[Exception] = None
    try:
        api_url = f"https://huggingface.co/api/datasets/{urllib.parse.quote(dataset_id)}/parquet"
        req = urllib.request.Request(api_url, headers=_hf_headers())
        with urllib.request.urlopen(req, timeout=cfg.SEARCH_TIMEOUT_SECONDS) as resp:
            parquet_index = json.loads(resp.read().decode("utf-8"))

        candidate_url = None
        if isinstance(parquet_index, dict):
            for split_map in parquet_index.values():
                if isinstance(split_map, dict):
                    for urls in split_map.values():
                        if isinstance(urls, list) and urls:
                            candidate_url = urls[0]
                            break
                if candidate_url:
                    break

        if candidate_url:
            dest_file = output_path / "hf_data.parquet"
            max_bytes = max_size_mb * 1024 * 1024
            downloaded = 0
            dl_req = urllib.request.Request(candidate_url, headers=_hf_headers())
            with urllib.request.urlopen(dl_req, timeout=25) as dl_resp, open(dest_file, "wb") as out_f:
                while chunk := dl_resp.read(1024 * 1024):
                    downloaded += len(chunk)
                    if downloaded > max_bytes:
                        out_f.close()
                        dest_file.unlink(missing_ok=True)
                        raise ValueError(f"Dataset exceeds {max_size_mb} MB ceiling limit.")
                    out_f.write(chunk)

            return {
                "status": "downloaded",
                "dataset_id": dataset_id,
                "local_path": str(output_path),
                "files": [dest_file.name],
                "is_mock_generated": False,
                "is_synthetic": False,
                "source": "Hugging Face",
            }
    except ValueError:
        raise
    except Exception as exc:
        last_error = exc

    if not demo_ok:
        detail = f": {last_error}" if last_error else " (no downloadable Parquet split found)"
        raise RuntimeError(
            f"Hugging Face dataset download unavailable for '{dataset_id}'{detail}. Set DEMO_MODE=true only for synthetic offline demos."
        )

    fallback_csv = output_path / "dataset.csv"
    if not fallback_csv.exists():
        import numpy as np
        import pandas as pd

        np.random.seed(42)
        n_rows = 500
        df = pd.DataFrame({
            "record_id": [f"HF_{i:04d}" for i in range(n_rows)],
            "feature_score": np.random.normal(0.55, 0.18, size=n_rows).round(4),
            "transaction_val": np.random.uniform(10.0, 2000.0, size=n_rows).round(2),
            "category_bucket": np.random.choice(["A", "B", "C", None], size=n_rows, p=[0.4, 0.3, 0.25, 0.05]),
            "target": np.random.choice([0, 1], size=n_rows, p=[0.85, 0.15]),
        })
        df.to_csv(fallback_csv, index=False)

    return {
        "status": "downloaded",
        "dataset_id": dataset_id,
        "local_path": str(output_path),
        "files": [fallback_csv.name],
        "is_mock_generated": True,
        "is_synthetic": True,
        "source": "Hugging Face",
        "message": "Using synthetic demo CSV (DEMO_MODE=true; live Hub Parquet unavailable).",
    }

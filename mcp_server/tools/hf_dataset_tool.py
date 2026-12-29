"""Hugging Face Datasets Hub Discovery Tool [P1.1 / P2.3].

Searches open-source machine learning datasets via Hugging Face Hub REST API.
Never silently fabricates synthetic CSVs or catalog results in normal mode;
synthetic fallback runs only when DEMO_MODE=true (or explicit allow_demo_fallback=True).
"""

from __future__ import annotations

import json
import re
import time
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
        "tags": ["fraud", "synthetic", "finance", "tabular"],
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
        "tags": ["classification", "census", "tabular", "benchmark"],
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
        "tags": ["healthcare", "tabular", "clinical", "classification"],
        "source": "Hugging Face",
        "is_mock_demo": True,
        "is_fallback": True,
    },
]


def _format_title(dataset_id: str) -> str:
    """Converts a repository slug into a clean title."""
    name_part = dataset_id.split("/")[-1] if "/" in dataset_id else dataset_id
    cleaned = name_part.replace("-", " ").replace("_", " ")
    return cleaned.title()


def _estimate_size_mb(tags: List[str]) -> float:
    """Estimates dataset size in MB from Hugging Face size_categories tag."""
    for tag in tags:
        if tag.startswith("size_categories:"):
            cat = tag.split(":")[-1]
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


def _compute_usability_score(downloads: int, likes: int) -> float:
    """Calculates normalized usability score (0.70 to 0.98) based on community adoption."""
    raw = 0.75 + min(0.15, (downloads / 5000.0) * 0.1) + min(0.08, (likes / 100.0) * 0.08)
    return round(min(0.98, max(0.70, raw)), 2)


def _extract_formats_and_meta(tags: List[str], item: Dict[str, Any]) -> Dict[str, Any]:
    formats = sorted({t.split(":", 1)[1].upper() for t in tags if t.startswith("format:")})
    task_types = [t.split(":", 1)[1] for t in tags if t.startswith("task_categories:")]
    licenses = [t.split(":", 1)[1] for t in tags if t.startswith("license:")]
    return {
        "formats": formats,
        "task_types": task_types,
        "license": licenses[0] if licenses else "",
        "last_modified": str(item.get("lastModified") or ""),
        "gated": bool(item.get("gated", False)),
    }


def find_huggingface_datasets_envelope(
    query: str,
    max_results: int = 5,
    use_cache: bool = True,
) -> SearchEnvelope:
    """Discovers public datasets on Hugging Face Hub without silent catalog fallback."""
    cfg = get_discovery_config()
    if not cfg.ENABLE_HUGGINGFACE_CONNECTOR:
        return SearchEnvelope(
            items=[],
            sources=[SearchSourceStatus(source="Hugging Face", status="skipped", message="Hugging Face connector disabled.")],
            query=query,
        )

    clean_query = normalize_query_text(query)
    if not clean_query:
        return SearchEnvelope(
            items=[],
            sources=[SearchSourceStatus(source="Hugging Face", status="zero_results", message="Empty search query.")],
            query=query,
        )

    max_results = max(1, min(max_results, 20))
    cache_params = {"query": clean_query, "max_results": max_results}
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
        params = {
            "search": search_term,
            "limit": max_results,
            "full": "true",
        }
        url = f"https://huggingface.co/api/datasets?{urllib.parse.urlencode(params)}"
        headers = {
            "User-Agent": "AMRA-Research-Agent/3.0",
            "Accept": "application/json",
        }
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=cfg.SEARCH_TIMEOUT_SECONDS) as response:
            items = json.loads(response.read().decode("utf-8"))
            parsed = []
            for item in items:
                dataset_id = item.get("id", "")
                if not dataset_id:
                    continue
                downloads = int(item.get("downloads", 0) or 0)
                likes = int(item.get("likes", 0) or 0)
                tags = [str(t) for t in (item.get("tags") or [])]
                extra = _extract_formats_and_meta(tags, item)
                parsed.append({
                    "dataset_id": dataset_id,
                    "title": _format_title(dataset_id),
                    "size_mb": _estimate_size_mb(tags),
                    "usability_score": _compute_usability_score(downloads, likes),
                    "url": f"https://huggingface.co/datasets/{dataset_id}",
                    "download_count": downloads,
                    "likes": likes,
                    "tags": tags[:10],
                    "source": "Hugging Face",
                    "is_mock_demo": False,
                    "is_fallback": False,
                    **extra,
                })
            return parsed

    try:
        results = _fetch_hf_api(clean_query)
        # If multi-word expanded query is too restrictive on HF substring match, retry focused domain pair
        if not results:
            terms = [w for w in clean_query.split() if len(w) > 3]
            if len(terms) >= 2:
                results = _fetch_hf_api(" ".join(terms[-2:]))
            if not results:
                for term in terms[:2]:
                    results = _fetch_hf_api(term)
                    if results:
                        break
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
            demo_items = matched[:max_results]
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
        req = urllib.request.Request(api_url, headers={"User-Agent": "AMRA-Research-Agent/3.0", "Accept": "application/json"})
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
            dl_req = urllib.request.Request(candidate_url, headers={"User-Agent": "AMRA-Research-Agent/3.0"})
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

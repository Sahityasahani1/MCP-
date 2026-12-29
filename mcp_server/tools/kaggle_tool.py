"""Kaggle Dataset Discovery and Download Tool [P1.1 / P2.4].

Handles authenticated Kaggle search, paging, file-list metadata inspection,
strict usability/size filtering, and downloads without silent catalog fallback
unless DEMO_MODE=true.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .cache import global_cache, normalize_query_text
from .discovery_config import get_discovery_config
from .discovery_models import SearchEnvelope, SearchSourceStatus

DATASET_ID_REGEX = re.compile(r"^[a-zA-Z0-9_-]+/[a-zA-Z0-9_.-]+$")

BENCHMARK_CATALOG = [
    {
        "dataset_id": "mlg-ulb/creditcardfraud",
        "title": "Credit Card Fraud Detection",
        "size_mb": 66.0,
        "usability_score": 0.85,
        "url": "https://www.kaggle.com/datasets/mlg-ulb/creditcardfraud",
        "download_count": 520000,
        "tags": ["fraud", "finance", "classification", "imbalanced", "tabular"],
        "formats": ["CSV"],
        "source": "Kaggle",
    },
    {
        "dataset_id": "blastchar/telco-customer-churn",
        "title": "Telco Customer Churn",
        "size_mb": 0.95,
        "usability_score": 0.88,
        "url": "https://www.kaggle.com/datasets/blastchar/telco-customer-churn",
        "download_count": 310000,
        "tags": ["churn", "telecom", "classification", "tabular"],
        "formats": ["CSV"],
        "source": "Kaggle",
    },
    {
        "dataset_id": "crawford/emnist",
        "title": "EMNIST Handwritten Characters",
        "size_mb": 210.0,
        "usability_score": 0.82,
        "url": "https://www.kaggle.com/datasets/crawford/emnist",
        "download_count": 180000,
        "tags": ["vision", "ocr", "deep learning", "handwritten"],
        "formats": ["CSV"],
        "source": "Kaggle",
    },
    {
        "dataset_id": "camnugent/california-housing-prices",
        "title": "California Housing Prices",
        "size_mb": 1.4,
        "usability_score": 0.94,
        "url": "https://www.kaggle.com/datasets/camnugent/california-housing-prices",
        "download_count": 290000,
        "tags": ["housing", "regression", "geospatial", "tabular"],
        "formats": ["CSV"],
        "source": "Kaggle",
    },
    {
        "dataset_id": "robikscube/hourly-energy-consumption",
        "title": "Hourly Energy Consumption (PJM)",
        "size_mb": 11.5,
        "usability_score": 0.88,
        "url": "https://www.kaggle.com/datasets/robikscube/hourly-energy-consumption",
        "download_count": 140000,
        "tags": ["time series", "energy", "forecasting", "tabular"],
        "formats": ["CSV"],
        "source": "Kaggle",
    },
]

_PLACEHOLDER_VALUES = {"", "your_kaggle_username", "your_kaggle_key", "none", "null", "changeme"}


def _has_kaggle_credentials() -> bool:
    """Checks whether real (non-placeholder) Kaggle API authentication exists."""
    kaggle_json = Path.home() / ".kaggle" / "kaggle.json"
    if kaggle_json.exists():
        return True
    u = (os.getenv("KAGGLE_USERNAME") or "").strip()
    k = (os.getenv("KAGGLE_KEY") or "").strip()
    return u.lower() not in _PLACEHOLDER_VALUES and k.lower() not in _PLACEHOLDER_VALUES


def _inspect_kaggle_files_with_api(api: Any, dataset_id: str) -> List[str]:
    try:
        files_obj = api.dataset_list_files(dataset_id)
        raw_list = getattr(files_obj, "files", None)
        if raw_list is None and isinstance(files_obj, list):
            raw_list = files_obj
        return [str(getattr(f, "name", f)) for f in (raw_list or [])]
    except Exception:
        return []


def find_kaggle_datasets_envelope(
    query: str,
    max_results: int = 10,
    min_usability_score: float = 0.70,
    max_size_mb: int = 250,
    use_cache: bool = True,
    page: int = 1,
    include_files: bool = False,
) -> SearchEnvelope:
    """Searches Kaggle datasets cleanly with votes/metadata/file inspection and explicit status."""
    cfg = get_discovery_config()
    if not cfg.ENABLE_KAGGLE_CONNECTOR:
        return SearchEnvelope(
            items=[],
            sources=[SearchSourceStatus(source="Kaggle", status="skipped", message="Kaggle connector disabled.")],
            query=query,
        )

    clean_query = normalize_query_text(query)
    if not clean_query:
        return SearchEnvelope(
            items=[],
            sources=[SearchSourceStatus(source="Kaggle", status="zero_results", message="Empty search query.")],
            query=query,
        )

    max_results = max(1, min(max_results, 20))
    page = max(1, page)
    cache_params = {
        "query": clean_query,
        "max_results": max_results,
        "min_usability_score": min_usability_score,
        "max_size_mb": max_size_mb,
        "page": page,
        "include_files": include_files,
    }
    t0 = time.perf_counter()

    if use_cache:
        cached_live, _ = global_cache.get_with_meta("kaggle_search", cache_params, namespace="live")
        if cached_live is not None:
            return SearchEnvelope(
                items=cached_live,
                sources=[
                    SearchSourceStatus(
                        source="Kaggle",
                        status="ok",
                        cached=True,
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                        result_count=len(cached_live),
                    )
                ],
                query=query,
            )

    if not _has_kaggle_credentials():
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if cfg.DEMO_MODE:
            if use_cache:
                cached_fb, _ = global_cache.get_with_meta("kaggle_search", cache_params, namespace="fallback")
                if cached_fb is not None:
                    return SearchEnvelope(
                        items=cached_fb,
                        sources=[
                            SearchSourceStatus(
                                source="Kaggle",
                                status="degraded",
                                message="Demo catalog cached.",
                                cached=True,
                                latency_ms=latency_ms,
                                result_count=len(cached_fb),
                                is_demo=True,
                            )
                        ],
                        degraded=True,
                        warnings=["Kaggle credentials missing; curated demo catalog shown because DEMO_MODE=true."],
                        query=query,
                    )

            q_tokens = [w for w in re.findall(r"\w+", clean_query) if len(w) > 2]
            matches = []
            for item in BENCHMARK_CATALOG:
                item_text = (item["title"] + " " + item["dataset_id"] + " " + " ".join(item["tags"])).lower()
                matched_tokens = [t for t in q_tokens if t in item_text]
                if matched_tokens and item["size_mb"] <= max_size_mb and item["usability_score"] >= min_usability_score:
                    matches.append({
                        **item,
                        "is_mock_demo": True,
                        "is_fallback": True,
                        "_relevance": len(matched_tokens),
                    })
            matches.sort(key=lambda x: x.pop("_relevance", 0), reverse=True)
            demo_res = matches[:max_results]
            if use_cache and demo_res:
                global_cache.set_for_status("kaggle_search", cache_params, demo_res, source_status="degraded")
            return SearchEnvelope(
                items=demo_res,
                sources=[
                    SearchSourceStatus(
                        source="Kaggle",
                        status="degraded" if demo_res else "zero_results",
                        message="Kaggle credentials missing; demo catalog served.",
                        latency_ms=latency_ms,
                        result_count=len(demo_res),
                        is_demo=bool(demo_res),
                    )
                ],
                degraded=bool(demo_res),
                warnings=(["Kaggle credentials missing; curated demo catalog shown because DEMO_MODE=true."] if demo_res else []),
                query=query,
            )

        return SearchEnvelope(
            items=[],
            sources=[
                SearchSourceStatus(
                    source="Kaggle",
                    status="skipped",
                    message="Kaggle API credentials not configured.",
                    latency_ms=latency_ms,
                    result_count=0,
                )
            ],
            degraded=False,
            warnings=["Kaggle search skipped because API credentials are not configured."],
            query=query,
        )

    try:
        from kaggle.api.kaggle_api_extended import KaggleApi

        api = KaggleApi()
        api.authenticate()

        try:
            raw_datasets = api.dataset_list(search=clean_query, sort_by="votes", page=page, max_size=max_size_mb * 1024 * 1024)
        except TypeError:
            raw_datasets = api.dataset_list(search=clean_query, sort_by="votes", max_size=max_size_mb * 1024 * 1024)

        results: List[Dict[str, Any]] = []
        for ds in raw_datasets or []:
            dataset_id = str(getattr(ds, "ref", "") or f"{getattr(ds, 'ownerName', '')}/{getattr(ds, 'name', '')}").strip("/")
            if "/" not in dataset_id:
                continue
            size_mb = round(float(getattr(ds, "totalBytes", 0) or 0) / (1024 * 1024), 2)
            usability = round(float(getattr(ds, "usabilityRating", 0.75) or 0.75), 2)
            if usability < min_usability_score or size_mb > max_size_mb:
                continue

            votes = int(getattr(ds, "voteCount", 0) or 0)
            downloads = int(getattr(ds, "downloadCount", 0) or 0)
            raw_tags = getattr(ds, "tags", []) or []
            tags = [str(getattr(t, "name", t)) for t in raw_tags]
            formats: List[str] = []
            if include_files:
                filenames = _inspect_kaggle_files_with_api(api, dataset_id)
                formats = sorted({f.split(".")[-1].upper() for f in filenames if "." in f})

            results.append({
                "dataset_id": dataset_id,
                "title": str(getattr(ds, "title", dataset_id)),
                "size_mb": size_mb,
                "usability_score": usability,
                "quality_proxy": usability,
                "url": f"https://www.kaggle.com/datasets/{dataset_id}",
                "download_count": downloads,
                "votes": votes,
                "likes": votes,
                "license": str(getattr(ds, "licenseName", "") or ""),
                "last_modified": str(getattr(ds, "lastUpdated", "") or ""),
                "tags": tags[:10],
                "formats": formats,
                "source": "Kaggle",
                "is_mock_demo": False,
                "is_fallback": False,
            })
            if len(results) >= max_results:
                break

        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if not results:
            if use_cache:
                global_cache.set_for_status("kaggle_search", cache_params, [], source_status="zero_results")
            return SearchEnvelope(
                items=[],
                sources=[
                    SearchSourceStatus(
                        source="Kaggle",
                        status="zero_results",
                        message="No matching Kaggle datasets passed usability/size filters.",
                        latency_ms=latency_ms,
                        result_count=0,
                    )
                ],
                query=query,
            )

        if use_cache:
            global_cache.set_for_status("kaggle_search", cache_params, results, source_status="ok")
        return SearchEnvelope(
            items=results,
            sources=[SearchSourceStatus(source="Kaggle", status="ok", latency_ms=latency_ms, result_count=len(results))],
            query=query,
        )

    except Exception as exc:
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if cfg.DEMO_MODE:
            q_tokens = [w for w in re.findall(r"\w+", clean_query) if len(w) > 2]
            matched_fb = [
                {**item, "is_mock_demo": True, "is_fallback": True, "note": f"Fallback: {str(exc)[:60]}"}
                for item in BENCHMARK_CATALOG
                if any(t in (item["title"] + " " + " ".join(item["tags"])).lower() for t in q_tokens)
            ]
            demo_items = matched_fb[:max_results]
            if use_cache and demo_items:
                global_cache.set_for_status("kaggle_search", cache_params, demo_items, source_status="degraded")
            return SearchEnvelope(
                items=demo_items,
                sources=[
                    SearchSourceStatus(
                        source="Kaggle",
                        status="degraded" if demo_items else "error",
                        message=f"Kaggle API failed; demo catalog used ({str(exc)[:80]}).",
                        latency_ms=latency_ms,
                        result_count=len(demo_items),
                        is_demo=bool(demo_items),
                    )
                ],
                degraded=True,
                warnings=[f"Kaggle live search unavailable ({str(exc)[:60]})."],
                query=query,
            )

        return SearchEnvelope(
            items=[],
            sources=[
                SearchSourceStatus(
                    source="Kaggle",
                    status="error",
                    message=f"Kaggle API failed: {str(exc)[:120]}",
                    latency_ms=latency_ms,
                    result_count=0,
                )
            ],
            degraded=True,
            warnings=["Kaggle live search failed; no fallback catalog substituted."],
            query=query,
        )


def find_kaggle_datasets(
    query: str,
    max_results: int = 5,
    min_usability_score: float = 0.70,
    max_size_mb: int = 250,
    use_cache: bool = True,
) -> List[Dict[str, Any]]:
    """Backward-compatible wrapper returning Kaggle dataset records."""
    return list(
        find_kaggle_datasets_envelope(
            query=query,
            max_results=max_results,
            min_usability_score=min_usability_score,
            max_size_mb=max_size_mb,
            use_cache=use_cache,
        ).items
    )


def inspect_dataset(dataset_id: str, allow_demo_fallback: Optional[bool] = None) -> Dict[str, Any]:
    """Inspects dataset metadata and file list prior to download."""
    if not DATASET_ID_REGEX.match(dataset_id):
        raise ValueError(f"Invalid dataset_id format: '{dataset_id}'. Must match 'owner/dataset-name'.")

    cfg = get_discovery_config()
    demo_ok = cfg.DEMO_MODE if allow_demo_fallback is None else allow_demo_fallback

    if not _has_kaggle_credentials():
        if demo_ok:
            return {
                "dataset_id": dataset_id,
                "status": "available",
                "files": ["data.csv", "metadata.json"],
                "formats": ["CSV"],
                "estimated_rows": 10000,
                "demo_mode": True,
            }
        return {
            "dataset_id": dataset_id,
            "status": "unavailable",
            "message": "Kaggle credentials are not configured.",
            "files": [],
            "formats": [],
            "demo_mode": False,
        }

    try:
        from kaggle.api.kaggle_api_extended import KaggleApi

        api = KaggleApi()
        api.authenticate()
        filenames = _inspect_kaggle_files_with_api(api, dataset_id)
        return {
            "dataset_id": dataset_id,
            "status": "available",
            "files": filenames[:20],
            "formats": sorted({f.split(".")[-1].upper() for f in filenames if "." in f}),
            "total_files": len(filenames),
            "demo_mode": False,
        }
    except Exception as e:
        return {
            "dataset_id": dataset_id,
            "status": "error",
            "error_message": str(e),
            "demo_mode": False,
        }


def download_kaggle_dataset(
    dataset_id: str,
    target_dir: str = "./data/raw",
    allow_demo_fallback: Optional[bool] = None,
) -> Dict[str, Any]:
    """Downloads a Kaggle dataset cleanly. Never synthesizes fake CSVs unless demo mode is active."""
    if not DATASET_ID_REGEX.match(dataset_id) or ".." in dataset_id:
        raise ValueError(f"Invalid dataset_id format: '{dataset_id}'. Must match 'owner/dataset-name'.")

    cfg = get_discovery_config()
    demo_ok = cfg.DEMO_MODE if allow_demo_fallback is None else allow_demo_fallback

    sanitized_folder = dataset_id.replace("/", "_")
    output_path = Path(target_dir).resolve() / sanitized_folder

    if not _has_kaggle_credentials():
        if not demo_ok:
            raise RuntimeError(
                f"Kaggle download unavailable for '{dataset_id}': Kaggle API credentials are not configured (set DEMO_MODE=true only for offline demos)."
            )

        output_path.mkdir(parents=True, exist_ok=True)
        sample_csv = output_path / "dataset.csv"
        if not sample_csv.exists():
            import numpy as np
            import pandas as pd

            np.random.seed(42)
            n_rows = 500
            df = pd.DataFrame({
                "User ID": [f"USR_{i:04d}" for i in range(n_rows)],
                " Transaction Amount ($) ": np.random.uniform(5.0, 1500.0, size=n_rows).round(2),
                "Customer_Age": np.random.choice([19, 25, 34, 45, 62, np.nan], size=n_rows, p=[0.2, 0.3, 0.2, 0.15, 0.1, 0.05]),
                "Risk_Score": np.random.normal(0.5, 0.15, size=n_rows),
                "Is_Fraudulent": np.random.choice([0, 1], size=n_rows, p=[0.94, 0.06]),
            })
            df = pd.concat([df, df.iloc[:15]], ignore_index=True)
            df.to_csv(sample_csv, index=False)

        return {
            "status": "downloaded",
            "dataset_id": dataset_id,
            "local_path": str(output_path),
            "files": [f.name for f in output_path.glob("*.csv")],
            "is_mock_generated": True,
            "is_synthetic": True,
            "message": "Generated synthetic benchmark CSV (DEMO_MODE=true; Kaggle credentials not configured).",
        }

    output_path.mkdir(parents=True, exist_ok=True)
    try:
        from kaggle.api.kaggle_api_extended import KaggleApi

        api = KaggleApi()
        api.authenticate()
        api.dataset_download_files(dataset_id, path=str(output_path), unzip=True, quiet=False)
        csv_files = [f.name for f in output_path.glob("*.csv")]
        return {
            "status": "downloaded",
            "dataset_id": dataset_id,
            "local_path": str(output_path),
            "files": [f.name for f in output_path.iterdir()],
            "csv_files": csv_files,
            "is_mock_generated": False,
            "is_synthetic": False,
        }
    except Exception as e:
        raise RuntimeError(f"Kaggle download failed: {str(e)}")

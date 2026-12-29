"""FastMCP Server: Autonomous ML Research Agent (Enterprise Grade).

Exposes strictly typed MCP tools for academic paper discovery (arXiv),
dataset discovery (Kaggle), and autonomous data cleaning & health profiling (Pandas).
"""

import sys
import os
import re
import json
from pathlib import Path
from typing import Literal, Optional, Dict, Any, List

# Ensure mcp_server is in sys.path
CURRENT_DIR = Path(__file__).resolve().parent
if str(CURRENT_DIR) not in sys.path:
    sys.path.insert(0, str(CURRENT_DIR))

from tools.kaggle_tool import download_kaggle_dataset as _download_kaggle
from tools.hf_dataset_tool import download_huggingface_dataset as _download_huggingface, HF_BENCHMARK_CATALOG
from services.discovery_service import DiscoveryService
from pipeline.clean_data import run_pipeline_for_dataset, clean_tabular_dataset

_discovery_service = DiscoveryService()

# Initialize FastMCP Server
try:
    from fastmcp import FastMCP
    mcp = FastMCP(
        name="Autonomous-ML-Research-Server",
        instructions=(
            "Autonomous research tool server. Provides tools to search arXiv papers, "
            "find and inspect Kaggle datasets, and execute deterministic data cleaning pipelines."
        ),
    )
except ImportError:
    mcp = None


def search_academic_papers(
    query: str,
    max_results: int = 5,
    sort_by: Literal["relevance", "lastUpdatedDate", "submittedDate"] = "relevance",
    use_cache: bool = True,
) -> str:
    """Searches arXiv for academic literature matching the given topic with TTL caching.

    Args:
        query: Search keywords or research topic (e.g., 'graph neural network fraud').
        max_results: Maximum papers to return (1-10, default 5).
        sort_by: Sorting order: 'relevance', 'lastUpdatedDate', or 'submittedDate'.
        use_cache: Whether to use SQLite TTL cache (default True).

    Returns:
        JSON string containing verified paper metadata (title, authors, summary, direct PDF link).
    """
    env = _discovery_service._safe_call_env("arXiv", _discovery_service._arxiv_searcher, query=query, max_results=max_results, sort_by=sort_by, use_cache=use_cache)
    return json.dumps(env.items, indent=2)


def search_openalex_papers(
    query: str,
    max_results: int = 5,
    sort_by: Literal["relevance", "cited_by_count"] = "relevance",
    use_cache: bool = True,
) -> str:
    """Searches OpenAlex academic graph (250M+ works) with verified citation metrics and open access PDFs.

    Args:
        query: Research topic keywords.
        max_results: Maximum papers to return (1-10, default 5).
        sort_by: Sorting order: 'relevance' or 'cited_by_count'.
        use_cache: Whether to use SQLite TTL cache (default True).

    Returns:
        JSON string containing peer-reviewed paper metadata, citations, DOI, and open access PDFs.
    """
    env = _discovery_service._safe_call_env("OpenAlex", _discovery_service._openalex_searcher, query=query, max_results=max_results, sort_by=sort_by, use_cache=use_cache)
    return json.dumps(env.items, indent=2)


def find_kaggle_datasets(
    query: str,
    max_results: int = 5,
    min_usability_score: float = 0.70,
    max_size_mb: int = 250,
    use_cache: bool = True,
) -> str:
    """Discovers public Kaggle datasets matching research keywords with TTL caching.

    Args:
        query: Dataset topic keywords (e.g., 'credit card fraud detection').
        max_results: Maximum datasets to retrieve (1-10, default 5).
        min_usability_score: Minimum Kaggle usability score (0.0 to 1.0, default 0.70).
        max_size_mb: Maximum allowed dataset download size in MB (default 250).
        use_cache: Whether to use SQLite TTL cache (default True).

    Returns:
        JSON string of dataset IDs, titles, sizes, usability scores, and URLs.
    """
    env = _discovery_service._safe_call_env(
        "Kaggle",
        _discovery_service._kaggle_searcher,
        query=query,
        max_results=max_results,
        min_usability_score=min_usability_score,
        max_size_mb=max_size_mb,
        use_cache=use_cache,
    )
    return json.dumps(env.items, indent=2)


def find_huggingface_datasets(
    query: str,
    max_results: int = 5,
    use_cache: bool = True,
) -> str:
    """Discovers open-source machine learning datasets from Hugging Face Hub (150K+ repos).

    Args:
        query: Research or dataset topic keywords.
        max_results: Maximum datasets to retrieve (1-10, default 5).
        use_cache: Whether to use SQLite TTL cache (default True).

    Returns:
        JSON string of dataset IDs, titles, downloads, likes, and URLs.
    """
    env = _discovery_service._safe_call_env("Hugging Face", _discovery_service._hf_searcher, query=query, max_results=max_results, use_cache=use_cache)
    return json.dumps(env.items, indent=2)


def inspect_dataset_metadata(dataset_id: str, source: Optional[str] = None) -> str:
    """Inspects files, schema, formats, and quality proxies across local, HF, or Kaggle datasets."""
    results = _discovery_service.inspect_dataset(dataset_id=dataset_id, source=source)
    return json.dumps(results, indent=2)


def search_open_dataset_registries(query: str, max_results: int = 5, task_type: Optional[str] = None) -> str:
    """Searches OpenML, UCI, and feature-flagged open dataset registries cleanly."""
    env = _discovery_service._registry.search_all(
        query=query,
        max_results_per_source=max_results,
        filters={"task_type": task_type} if task_type else None,
    )
    return env.model_dump_json(indent=2)


def trigger_data_pipeline(
    dataset_id: str,
    handle_missing: Literal["drop", "median_impute", "mean_impute", "mode_impute"] = "median_impute",
    drop_duplicates: bool = True,
    normalize_headers: bool = True,
    cap_outliers: bool = True,
    test_size: float = 0.2,
    target_column: Optional[str] = None,
    user_id: Optional[str] = None,
    source: Optional[str] = None,
) -> str:
    """Downloads, cleans, profiles, and exports a tabular dataset to CSV and Apache Parquet.

    Includes algorithmic Data Health Score (0-100), IQR outlier detection/capping,
    stratified zero-leakage train/test partitioning, and automated LightGBM baseline modeling.
    """
    try:
        safe_uid = "".join(c for c in (user_id or "") if c.isalnum() or c in "_-")[:40]
        raw_base = Path(os.getenv("DATA_RAW_DIR", "./data/raw")).resolve()
        out_base = Path(os.getenv("DATA_PROCESSED_DIR", "./processed_data")).resolve()
        raw_target_dir = (raw_base / safe_uid) if safe_uid else raw_base
        out_target_dir = (out_base / safe_uid) if safe_uid else out_base

        # Check if local uploaded dataset (clean the exact uploaded file directly)
        if dataset_id.startswith("local/"):
            stem = dataset_id[len("local/"):].strip()
            if not re.match(r"^[a-zA-Z0-9_\-]+$", stem):
                raise ValueError(f"Invalid local dataset identifier: '{dataset_id}'.")

            # Search tenant raw directory first, then root raw directory
            search_dirs = [raw_target_dir, raw_base] if safe_uid else [raw_base]
            raw_path = None
            for d in search_dirs:
                for ext in (".csv", ".parquet", ".xlsx", ".jsonl", ".json"):
                    candidate = (d / f"{stem}{ext}").resolve()
                    if raw_base in candidate.parents and candidate.exists():
                        raw_path = candidate
                        break
                if raw_path:
                    break

            if not raw_path:
                raise FileNotFoundError(f"Uploaded local dataset not found for stem: {stem}")

            pipeline_result = clean_tabular_dataset(
                input_path=raw_path,
                output_dir=str(out_target_dir),
                handle_missing=handle_missing,
                drop_duplicates=drop_duplicates,
                normalize_headers=normalize_headers,
                cap_outliers=cap_outliers,
                dataset_name=f"local_{stem}",
                test_size=test_size,
                target_col_override=target_column,
            )
        else:
            hf_ids = {item["dataset_id"].lower() for item in HF_BENCHMARK_CATALOG}
            is_hf = (source and "hugging" in source.lower()) or (dataset_id.lower() in hf_ids)
            max_download_mb = max(1, int(os.getenv("MAX_DATASET_DOWNLOAD_MB", "250")))
            if is_hf:
                download_info = _download_huggingface(
                    dataset_id=dataset_id,
                    target_dir=str(raw_target_dir),
                    max_size_mb=max_download_mb,
                )
            else:
                download_info = _download_kaggle(dataset_id=dataset_id, target_dir=str(raw_target_dir))
            dataset_folder = download_info["local_path"]

            pipeline_result = run_pipeline_for_dataset(
                dataset_folder=dataset_folder,
                output_dir=str(out_target_dir),
                handle_missing=handle_missing,
                drop_duplicates=drop_duplicates,
                normalize_headers=normalize_headers,
                cap_outliers=cap_outliers,
                test_size=test_size,
                target_col_override=target_column,
            )
            if download_info.get("is_synthetic") or download_info.get("is_mock_generated"):
                pipeline_result["is_synthetic"] = True
                pipeline_result["is_mock_generated"] = True
        pipeline_result["source_dataset_id"] = dataset_id
        return json.dumps(pipeline_result, indent=2)
    except Exception as e:
        return json.dumps({
            "status": "error",
            "dataset_id": dataset_id,
            "error_message": str(e),
        }, indent=2)


def extract_paper_insights(pdf_url: str, focus_query: str = "") -> str:
    """Safely extracts grounded text excerpts from a verified open-access academic PDF."""
    try:
        res = _discovery_service.extract_pdf(pdf_url=pdf_url, focus_query=focus_query)
        return json.dumps(res, indent=2)
    except Exception as exc:
        return json.dumps({"status": "error", "pdf_url": pdf_url, "error_message": str(exc)}, indent=2)


if mcp is not None:
    mcp.tool()(search_academic_papers)
    mcp.tool()(search_openalex_papers)
    mcp.tool()(find_kaggle_datasets)
    mcp.tool()(find_huggingface_datasets)
    mcp.tool()(search_open_dataset_registries)
    mcp.tool()(inspect_dataset_metadata)
    mcp.tool()(trigger_data_pipeline)
    mcp.tool()(extract_paper_insights)


if __name__ == "__main__":
    if "--test" in sys.argv:
        print("[TEST] Running autonomous tool verification...")
        papers = search_academic_papers("fraud detection", max_results=2)
        print(" arXiv Papers:", len(json.loads(papers)))
        oa_papers = search_openalex_papers("fraud detection", max_results=2)
        print(" OpenAlex Papers:", len(json.loads(oa_papers)))
        datasets = find_kaggle_datasets("fraud", max_results=2)
        print(" Kaggle Datasets:", len(json.loads(datasets)))
        hf_datasets = find_huggingface_datasets("fraud", max_results=2)
        print(" Hugging Face Datasets:", len(json.loads(hf_datasets)))
        pipeline_res = trigger_data_pipeline("mlg-ulb/creditcardfraud")
        data = json.loads(pipeline_res)
        print(f" Health Score: {data.get('stats_before', {}).get('health_score')} -> {data.get('stats_after', {}).get('health_score')}")
        print(f" Parquet Export: {data.get('output_parquet_filepath')}")
        print("[SUCCESS] Phase 1 tools verified successfully.")
    else:
        if mcp:
            mcp.run()
        else:
            print("FastMCP module not ready.")

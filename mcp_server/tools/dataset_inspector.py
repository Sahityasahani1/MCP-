"""Unified Dataset Inspection & Schema Profiling Service [P2.5].

Given a local dataset (CSV/Parquet/JSONL/XLSX) or remote Hugging Face / Kaggle
candidate, returns normalized formats, column schema, preview rows, license,
task-type hints, missing/duplicate/class-balance proxies, target candidates,
and explicit inspection status with separated TTL caching.
"""

from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional
import pandas as pd

from .cache import global_cache
from .discovery_config import get_discovery_config
from .kaggle_tool import inspect_dataset as inspect_kaggle_files

_TARGET_NAME_HINTS = (
    "target",
    "label",
    "class",
    "y",
    "outcome",
    "churn",
    "fraud",
    "is_fraud",
    "is_fraudulent",
    "default",
    "price",
    "median_house_value",
    "survived",
    "diagnosis",
    "status",
)


def _infer_target_candidates_and_task(df: pd.DataFrame) -> tuple[List[str], List[str], Optional[float]]:
    """Infers candidate prediction targets, ML task types, and minority-class balance proxy."""
    if df.empty or len(df.columns) == 0:
        return [], [], None

    cols = [str(c) for c in df.columns]
    scored_cols: List[tuple[int, str]] = []
    for idx, col in enumerate(cols):
        low = col.strip().lower()
        score = 0
        if low in _TARGET_NAME_HINTS or any(h in low for h in ("target", "label", "fraud", "churn", "price", "class")):
            score += 5
        if idx == len(cols) - 1:
            score += 2
        if any(id_tok in low for id_tok in ("_id", "userid", "user_id", "record_id")) or low == "id":
            score -= 5
        if score > 0:
            scored_cols.append((score, col))

    scored_cols.sort(key=lambda x: x[0], reverse=True)
    candidates = [col for _, col in scored_cols[:3]]
    if not candidates and cols:
        candidates = [cols[-1]]

    task_types: List[str] = ["tabular"]
    class_balance_ratio: Optional[float] = None
    primary_target = candidates[0] if candidates else None
    if primary_target and primary_target in df.columns:
        ser = df[primary_target].dropna()
        if len(ser) > 0:
            nunique = int(ser.nunique())
            is_num = pd.api.types.is_numeric_dtype(ser)
            is_bool = pd.api.types.is_bool_dtype(ser)
            if is_bool or (not is_num) or nunique <= min(20, max(2, len(ser) // 3)):
                task_types.append("classification")
                vc = ser.value_counts(normalize=True)
                if len(vc) >= 2:
                    class_balance_ratio = round(float(vc.min() / vc.max()), 3)
            else:
                task_types.append("regression")

    return candidates, task_types, class_balance_ratio


def summarize_dataframe_preview(df: pd.DataFrame, preview_limit: int = 5) -> Dict[str, Any]:
    """Computes column schema, sample rows, missing/duplicate proxies, and target hints cleanly."""
    if df is None or len(df.columns) == 0:
        return {
            "schema": [],
            "preview_rows": [],
            "rows_sampled": 0,
            "cols": 0,
            "missing_ratio": 0.0,
            "duplicate_ratio": 0.0,
            "class_balance_ratio": None,
            "target_candidates": [],
            "task_types": [],
            "quality_proxy": 0.5,
        }

    schema = [{"name": str(col), "dtype": str(df[col].dtype)} for col in df.columns]
    total_cells = max(1, df.shape[0] * df.shape[1])
    missing_cells = int(df.isna().sum().sum())
    missing_ratio = round(missing_cells / total_cells, 4)
    dup_rows = int(df.duplicated().sum()) if len(df) > 0 else 0
    duplicate_ratio = round(dup_rows / max(1, len(df)), 4)

    target_candidates, task_types, class_balance_ratio = _infer_target_candidates_and_task(df)
    preview_df = df.head(max(1, min(preview_limit, 20))).where(pd.notna(df), None)
    preview_rows = preview_df.to_dict(orient="records")

    quality_proxy = round(max(0.1, min(1.0, 1.0 - (missing_ratio * 0.6) - (duplicate_ratio * 0.4))), 2)
    return {
        "schema": schema,
        "preview_rows": preview_rows,
        "rows_sampled": int(len(df)),
        "cols": int(len(df.columns)),
        "missing_ratio": missing_ratio,
        "duplicate_ratio": duplicate_ratio,
        "class_balance_ratio": class_balance_ratio,
        "target_candidates": target_candidates,
        "task_types": task_types,
        "quality_proxy": quality_proxy,
    }


def _find_local_file(stem_or_id: str, raw_dir: str, user_id: Optional[str]) -> Optional[Path]:
    clean_stem = stem_or_id[len("local/"):].strip() if stem_or_id.startswith("local/") else stem_or_id.strip()
    if not re.match(r"^[a-zA-Z0-9_\-]+$", clean_stem):
        raise ValueError(f"Invalid local dataset identifier: '{stem_or_id}'.")

    raw_base = Path(raw_dir).resolve()
    search_dirs: List[Path] = []
    if user_id:
        safe_uid = "".join(c for c in user_id if c.isalnum() or c in "_-")[:40]
        if safe_uid:
            search_dirs.append((raw_base / safe_uid).resolve())
    search_dirs.append(raw_base)

    for d in search_dirs:
        if d != raw_base and raw_base not in d.parents:
            continue
        for ext in (".csv", ".parquet", ".xlsx", ".jsonl", ".json"):
            cand = (d / f"{clean_stem}{ext}").resolve()
            if (cand.parent == raw_base or raw_base in cand.parents) and cand.exists():
                return cand
    return None


def _inspect_hf_preview(dataset_id: str, preview_limit: int) -> Dict[str, Any]:
    cfg = get_discovery_config()
    headers = {"User-Agent": "AMRA-Research-Agent/3.0", "Accept": "application/json"}
    tok = (os.getenv("HF_TOKEN") or os.getenv("HUGGINGFACE_TOKEN") or "").strip()
    if tok and tok not in ("your_hf_token", "none", "null"):
        headers["Authorization"] = f"Bearer {tok}"

    url = f"https://datasets-server.huggingface.co/first-rows?{urllib.parse.urlencode({'dataset': dataset_id, 'config': 'default', 'split': 'train'})}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=cfg.SEARCH_TIMEOUT_SECONDS) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    rows_raw = [r.get("row", r) for r in (payload.get("rows") or [])]
    if not rows_raw:
        return {"status": "unavailable", "message": "No preview rows returned by Hugging Face Datasets Server."}

    df = pd.DataFrame(rows_raw)
    profile = summarize_dataframe_preview(df, preview_limit=preview_limit)
    features = payload.get("features") or []
    if features and not profile["schema"]:
        profile["schema"] = [{"name": str(f.get("name", "")), "dtype": str(f.get("type", ""))} for f in features]

    return {
        "status": "ok",
        "source": "Hugging Face",
        "dataset_id": dataset_id,
        "formats": ["PARQUET"],
        "license": "",
        **profile,
    }


def inspect_dataset_unified(
    dataset_id: str,
    source: Optional[str] = None,
    raw_dir: str = "./data/raw",
    user_id: Optional[str] = None,
    preview_limit: int = 5,
    use_cache: bool = True,
) -> Dict[str, Any]:
    """Unified inspector across local files, Hugging Face Datasets Server, and Kaggle metadata."""
    clean_id = (dataset_id or "").strip()
    if not clean_id or ".." in clean_id:
        raise ValueError(f"Unsafe or empty dataset identifier: '{dataset_id}'.")

    src_norm = (source or ("local" if clean_id.startswith("local/") else "auto")).strip()
    cache_params = {"dataset_id": clean_id, "source": src_norm, "user_id": user_id or ""}

    if use_cache and not clean_id.startswith("local/"):
        cached, _ = global_cache.get_with_meta("dataset_inspector", cache_params, namespace="live")
        if cached is not None:
            return {**cached, "cached": True}

    try:
        if clean_id.startswith("local/") or src_norm.lower() == "local":
            fpath = _find_local_file(clean_id, raw_dir=raw_dir, user_id=user_id)
            if not fpath:
                return {
                    "status": "error",
                    "source": "local",
                    "dataset_id": clean_id,
                    "error_message": f"Local dataset '{clean_id}' not found.",
                    "schema": [],
                    "preview_rows": [],
                }
            ext = fpath.suffix.lower()
            if ext == ".csv":
                df = pd.read_csv(fpath, nrows=200)
            elif ext == ".parquet":
                df = pd.read_parquet(fpath).head(200)
            elif ext == ".xlsx":
                df = pd.read_excel(fpath, nrows=200)
            else:
                df = pd.read_json(fpath, lines=(ext == ".jsonl")).head(200)
            profile = summarize_dataframe_preview(df, preview_limit=preview_limit)
            return {
                "status": "ok",
                "source": "local",
                "dataset_id": clean_id,
                "formats": [ext.lstrip(".").upper()],
                "license": "user-uploaded",
                **profile,
            }

        if "hugging" in src_norm.lower() or src_norm.lower() == "hf":
            res = _inspect_hf_preview(clean_id, preview_limit=preview_limit)
            if use_cache and res.get("status") == "ok":
                global_cache.set_for_status("dataset_inspector", cache_params, res, source_status="ok")
            return res

        # Kaggle inspection path cleanly wraps Kaggle metadata/file discovery
        if "kaggle" in src_norm.lower() or "/" in clean_id:
            k_info = inspect_kaggle_files(clean_id)
            if k_info.get("status") == "available":
                res = {
                    "status": "ok",
                    "source": "Kaggle",
                    "dataset_id": clean_id,
                    "formats": k_info.get("formats", []),
                    "files": k_info.get("files", []),
                    "schema": [],
                    "preview_rows": [],
                    "task_types": ["tabular"],
                    "target_candidates": [],
                    "demo_mode": bool(k_info.get("demo_mode")),
                }
                if use_cache and not res["demo_mode"]:
                    global_cache.set_for_status("dataset_inspector", cache_params, res, source_status="ok")
                return res
            return {
                "status": k_info.get("status", "unavailable"),
                "source": "Kaggle",
                "dataset_id": clean_id,
                "error_message": k_info.get("error_message") or k_info.get("message") or "Inspection unavailable.",
                "formats": [],
                "schema": [],
                "preview_rows": [],
            }

        return {
            "status": "unavailable",
            "source": src_norm,
            "dataset_id": clean_id,
            "error_message": f"Inspection not supported for source '{src_norm}'.",
            "schema": [],
            "preview_rows": [],
        }

    except Exception as exc:
        return {
            "status": "error",
            "source": src_norm,
            "dataset_id": clean_id,
            "error_message": str(exc),
            "schema": [],
            "preview_rows": [],
        }

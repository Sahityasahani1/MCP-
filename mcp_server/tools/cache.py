"""High-performance SQLite-backed TTL Cache for MCP Tool Queries [P1.2].

Provides deterministic query normalization, explicit namespace isolation
(live, planner, fallback, zero_result, error, pdf), configurable TTLs,
and envelope status metadata so fallback/demo results never poison live search caches.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from .discovery_config import get_discovery_config

VALID_NAMESPACES = {"live", "planner", "fallback", "zero_result", "error", "pdf"}


def normalize_query_text(text: str) -> str:
    """Normalizes query strings for deterministic cache keying (lowercase, trimmed, collapsed punctuation/spaces)."""
    if not text:
        return ""
    lowered = text.strip().lower()
    cleaned = re.sub(r"[^\w\s./:-]+", " ", lowered)
    return re.sub(r"\s+", " ", cleaned).strip()


def _normalize_params(params: Any) -> Any:
    """Recursively canonicalizes parameter dicts so equivalent query strings map identically."""
    if isinstance(params, dict):
        out: Dict[str, Any] = {}
        for k in sorted(params.keys()):
            val = params[k]
            if k in ("query", "q", "search", "search_query", "clean_query", "expanded_query") and isinstance(val, str):
                out[k] = normalize_query_text(val)
            else:
                out[k] = _normalize_params(val)
        return out
    if isinstance(params, (list, tuple)):
        return [_normalize_params(v) for v in params]
    if isinstance(params, str):
        return params.strip()
    return params


class QueryCache:
    """Thread-safe, connection-pooled SQLite TTL Cache with namespace separation."""

    def __init__(self, db_path: Optional[str | Path] = None, default_ttl_seconds: int = 86400):
        if db_path is None:
            cache_dir = Path(__file__).resolve().parent.parent.parent / "data" / "cache"
            cache_dir.mkdir(parents=True, exist_ok=True)
            self.db_path = cache_dir / "mcp_query_cache.db"
        else:
            self.db_path = Path(db_path)
            self.db_path.parent.mkdir(parents=True, exist_ok=True)

        self.default_ttl = default_ttl_seconds
        self._local = threading.local()
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        """Retrieves or creates a thread-local SQLite connection."""
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(str(self.db_path), timeout=10.0, check_same_thread=False)
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            self._local.conn = conn
        return conn

    def _init_db(self) -> None:
        conn = self._get_connection()
        with conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS tool_cache (
                    cache_key TEXT PRIMARY KEY,
                    tool_name TEXT NOT NULL,
                    namespace TEXT NOT NULL DEFAULT 'live',
                    source_status TEXT NOT NULL DEFAULT 'ok',
                    query_params TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL
                );
            """)
            # Migrate legacy schemas cleanly if columns do not exist yet
            cols = {row[1] for row in conn.execute("PRAGMA table_info(tool_cache);").fetchall()}
            if "namespace" not in cols:
                conn.execute("ALTER TABLE tool_cache ADD COLUMN namespace TEXT NOT NULL DEFAULT 'live';")
            if "source_status" not in cols:
                conn.execute("ALTER TABLE tool_cache ADD COLUMN source_status TEXT NOT NULL DEFAULT 'ok';")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_expires ON tool_cache(expires_at);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_namespace_tool ON tool_cache(namespace, tool_name);")

    def close(self) -> None:
        """Closes thread-local SQLite connection cleanly (important for Windows cleanup)."""
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            self._local.conn = None

    @staticmethod
    def _validate_namespace(namespace: str) -> str:
        ns = (namespace or "live").strip().lower()
        if ns not in VALID_NAMESPACES:
            raise ValueError(f"Unsupported cache namespace '{namespace}'. Allowed: {sorted(VALID_NAMESPACES)}")
        return ns

    @classmethod
    def generate_key(cls, tool_name: str, params: dict, namespace: str = "live") -> str:
        """Computes deterministic MD5 hash across namespace, tool_name, and normalized params."""
        ns = cls._validate_namespace(namespace)
        normalized = _normalize_params(params or {})
        serialized = json.dumps({"ns": ns, "tool": tool_name, "params": normalized}, sort_keys=True)
        return hashlib.md5(serialized.encode("utf-8")).hexdigest()

    def get(self, tool_name: str, params: dict, namespace: str = "live") -> Optional[Any]:
        """Retrieves cached result for a specific namespace if not expired."""
        value, _meta = self.get_with_meta(tool_name, params, namespace=namespace)
        return value

    def get_with_meta(
        self,
        tool_name: str,
        params: dict,
        namespace: str = "live",
    ) -> Tuple[Optional[Any], Optional[Dict[str, Any]]]:
        """Retrieves cached result together with namespace, status, and timestamps."""
        key = self.generate_key(tool_name, params, namespace=namespace)
        now = time.time()
        conn = self._get_connection()

        cursor = conn.execute(
            "SELECT result_json, expires_at, namespace, source_status, created_at FROM tool_cache WHERE cache_key = ?",
            (key,),
        )
        row = cursor.fetchone()
        if row:
            result_json, expires_at, ns, src_status, created_at = row
            if expires_at > now:
                return json.loads(result_json), {
                    "namespace": ns,
                    "source_status": src_status,
                    "created_at": created_at,
                    "expires_at": expires_at,
                    "cached": True,
                }
            with conn:
                conn.execute("DELETE FROM tool_cache WHERE cache_key = ?", (key,))
        return None, None

    def set(
        self,
        tool_name: str,
        params: dict,
        result: Any,
        ttl_seconds: Optional[int] = None,
        namespace: str = "live",
        source_status: str = "ok",
    ) -> bool:
        """Stores result in the given cache namespace. Skips caching if TTL <= 0."""
        ns = self._validate_namespace(namespace)
        if ns == "fallback" and source_status == "ok":
            source_status = "degraded"

        cfg = get_discovery_config()
        if ttl_seconds is None:
            if ns == "error":
                ttl = cfg.ERROR_CACHE_TTL
            elif ns == "zero_result":
                ttl = cfg.ZERO_RESULT_CACHE_TTL
            elif ns == "fallback":
                ttl = cfg.FALLBACK_CACHE_TTL
            elif ns == "planner":
                ttl = cfg.LLM_CACHE_TTL
            elif ns == "pdf":
                ttl = cfg.PDF_CACHE_TTL
            else:
                ttl = cfg.LIVE_SEARCH_CACHE_TTL if self.default_ttl == 86400 else self.default_ttl
        else:
            ttl = ttl_seconds

        if ttl <= 0:
            return False

        key = self.generate_key(tool_name, params, namespace=ns)
        now = time.time()
        expires_at = now + ttl
        result_json = json.dumps(result)
        params_json = json.dumps(_normalize_params(params or {}), sort_keys=True)
        conn = self._get_connection()

        with conn:
            conn.execute("""
                INSERT OR REPLACE INTO tool_cache
                (cache_key, tool_name, namespace, source_status, query_params, result_json, created_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (key, tool_name, ns, source_status, params_json, result_json, now, expires_at))
        return True

    def set_for_status(
        self,
        tool_name: str,
        params: dict,
        result: Any,
        source_status: str,
        ttl_seconds: Optional[int] = None,
    ) -> bool:
        """Routes cached payloads strictly into the namespace matching their upstream status."""
        if source_status == "error":
            return self.set(tool_name, params, result, ttl_seconds=ttl_seconds, namespace="error", source_status="error")
        if source_status == "zero_results":
            return self.set(tool_name, params, result, ttl_seconds=ttl_seconds, namespace="zero_result", source_status="zero_results")
        if source_status == "degraded":
            return self.set(tool_name, params, result, ttl_seconds=ttl_seconds, namespace="fallback", source_status="degraded")
        return self.set(tool_name, params, result, ttl_seconds=ttl_seconds, namespace="live", source_status="ok")

    def invalidate(
        self,
        tool_name: Optional[str] = None,
        params: Optional[dict] = None,
        namespace: Optional[str] = None,
    ) -> int:
        """Invalidates exact entry, namespace, or tool entries cleanly."""
        conn = self._get_connection()
        with conn:
            if tool_name and params is not None and namespace:
                key = self.generate_key(tool_name, params, namespace=namespace)
                cur = conn.execute("DELETE FROM tool_cache WHERE cache_key = ?", (key,))
                return cur.rowcount
            if namespace and tool_name:
                ns = self._validate_namespace(namespace)
                cur = conn.execute("DELETE FROM tool_cache WHERE namespace = ? AND tool_name = ?", (ns, tool_name))
                return cur.rowcount
            if namespace:
                ns = self._validate_namespace(namespace)
                cur = conn.execute("DELETE FROM tool_cache WHERE namespace = ?", (ns,))
                return cur.rowcount
            if tool_name:
                cur = conn.execute("DELETE FROM tool_cache WHERE tool_name = ?", (tool_name,))
                return cur.rowcount
            cur = conn.execute("DELETE FROM tool_cache;")
            return cur.rowcount

    def clear_expired(self) -> int:
        """Purges all expired entries from cache."""
        now = time.time()
        conn = self._get_connection()
        with conn:
            cursor = conn.execute("DELETE FROM tool_cache WHERE expires_at <= ?", (now,))
            return cursor.rowcount

    def purge_all(self) -> None:
        """Clears entire cache."""
        conn = self._get_connection()
        with conn:
            conn.execute("DELETE FROM tool_cache;")


# Global singleton cache instance
global_cache = QueryCache()

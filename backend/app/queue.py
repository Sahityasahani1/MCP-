"""Distributed State, Rate Limiting & Zero-Burst Concurrency Guardrails.

Supports:
- Redis-backed HITL tokens, OAuth CSRF states, and sliding-window rate limits when REDIS_URL is set
- Lock-free / asyncio in-process fallback when REDIS_URL is unset ($0.00 local dev & CI)
- Global & per-user pipeline concurrency limits to prevent memory/CPU bursts
"""

import json
import time
import asyncio
from collections import defaultdict, deque
from typing import Dict, Any, Optional, Tuple
from .config import settings

try:
    import redis
    HAS_REDIS = True
except ImportError:
    redis = None
    HAS_REDIS = False


class DistributedStateManager:
    """Manages HITL tokens, OAuth states, rate limits, and anti-burst semaphores."""

    def __init__(self):
        self._redis = None
        if HAS_REDIS and settings.REDIS_URL:
            try:
                self._redis = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True, socket_timeout=2.0)
                self._redis.ping()
            except Exception:
                self._redis = None

        # Local fallbacks
        self.pending_approvals: Dict[str, Dict[str, Any]] = {}
        self.oauth_states: Dict[str, Dict[str, Any]] = {}
        self._rate_buckets: Dict[str, deque] = defaultdict(deque)
        self._active_user_jobs: Dict[str, int] = defaultdict(int)
        self._global_semaphore: Optional[asyncio.Semaphore] = None
        self._semaphore_loop_id: Optional[int] = None

    def get_global_semaphore(self) -> asyncio.Semaphore:
        """Returns an asyncio.Semaphore bound to the current running event loop."""
        loop = asyncio.get_running_loop()
        loop_id = id(loop)
        if self._global_semaphore is None or self._semaphore_loop_id != loop_id:
            self._global_semaphore = asyncio.Semaphore(max(1, settings.MAX_CONCURRENT_PIPELINE_JOBS))
            self._semaphore_loop_id = loop_id
        return self._global_semaphore

    # =========================================================================
    # HITL TOKEN STORE (Atomic Single-Use Across Workers)
    # =========================================================================

    def save_hitl_token(self, token: str, data: Dict[str, Any], ttl_seconds: int = 600) -> None:
        self.pending_approvals[token] = data
        if self._redis:
            try:
                self._redis.setex(f"amra:hitl:{token}", ttl_seconds, json.dumps(data))
            except Exception:
                pass

    def peek_hitl_token(self, token: str) -> Optional[Dict[str, Any]]:
        if token in self.pending_approvals:
            return self.pending_approvals.get(token)
        if self._redis:
            try:
                raw = self._redis.get(f"amra:hitl:{token}")
                if raw:
                    return json.loads(raw)
            except Exception:
                pass
        return None

    def pop_hitl_token(self, token: str) -> Optional[Dict[str, Any]]:
        local_val = self.pending_approvals.pop(token, None)
        if self._redis:
            try:
                raw = self._redis.getdel(f"amra:hitl:{token}")
                if raw and local_val is None:
                    return json.loads(raw)
            except Exception:
                pass
        return local_val

    # =========================================================================
    # OAUTH CSRF STATE STORE
    # =========================================================================

    def save_oauth_state(self, state: str, provider: str, ttl_seconds: int = 600) -> None:
        now = time.time()
        payload = {"provider": provider, "expires_at": now + ttl_seconds}
        for k in [k for k, v in self.oauth_states.items() if v["expires_at"] < now]:
            self.oauth_states.pop(k, None)
        self.oauth_states[state] = payload
        if self._redis:
            try:
                self._redis.setex(f"amra:oauth_state:{state}", ttl_seconds, json.dumps(payload))
            except Exception:
                pass

    def pop_oauth_state(self, state: str) -> Optional[Dict[str, Any]]:
        local_val = self.oauth_states.pop(state, None)
        if self._redis:
            try:
                raw = self._redis.getdel(f"amra:oauth_state:{state}")
                if raw and local_val is None:
                    return json.loads(raw)
            except Exception:
                pass
        return local_val

    # =========================================================================
    # RATE LIMITING & ANTI-BURST PIPELINE QUOTAS
    # =========================================================================

    def check_rate_limit(self, scope: str, identifier: str, limit: int, window_seconds: int = 60) -> Tuple[bool, int]:
        """Sliding-window rate limiter. Returns (allowed, remaining)."""
        key = f"amra:rl:{scope}:{identifier}"
        if self._redis:
            try:
                now = time.time()
                pipe = self._redis.pipeline()
                pipe.zremrangebyscore(key, 0, now - window_seconds)
                pipe.zcard(key)
                pipe.zadd(key, {f"{now}": now})
                pipe.expire(key, window_seconds)
                _, current_count, _, _ = pipe.execute()
                if int(current_count) >= limit:
                    return False, 0
                return True, max(0, limit - int(current_count) - 1)
            except Exception:
                pass

        now = time.time()
        bucket = self._rate_buckets[key]
        while bucket and bucket[0] < now - window_seconds:
            bucket.popleft()
        if len(bucket) >= limit:
            return False, 0
        bucket.append(now)
        return True, max(0, limit - len(bucket))

    def try_acquire_user_job(self, user_id: str) -> bool:
        """Enforces MAX_JOBS_PER_USER concurrent pipeline executions."""
        if self._redis:
            try:
                rkey = f"amra:active_jobs:{user_id}"
                count = self._redis.incr(rkey)
                self._redis.expire(rkey, 180)
                if count > settings.MAX_JOBS_PER_USER:
                    self._redis.decr(rkey)
                    return False
                return True
            except Exception:
                pass

        if self._active_user_jobs[user_id] >= settings.MAX_JOBS_PER_USER:
            return False
        self._active_user_jobs[user_id] += 1
        return True

    def release_user_job(self, user_id: str) -> None:
        if self._redis:
            try:
                rkey = f"amra:active_jobs:{user_id}"
                val = self._redis.decr(rkey)
                if val <= 0:
                    self._redis.delete(rkey)
                return
            except Exception:
                pass
        if self._active_user_jobs[user_id] > 0:
            self._active_user_jobs[user_id] -= 1

    def ping(self) -> Dict[str, Any]:
        if settings.REDIS_URL:
            if self._redis:
                try:
                    self._redis.ping()
                    return {"backend": "redis", "healthy": True}
                except Exception as exc:
                    return {"backend": "redis", "healthy": False, "error": str(exc)}
            return {"backend": "redis", "healthy": False, "error": "Redis connection unavailable"}
        return {"backend": "in_memory_fallback", "healthy": True}


state_store = DistributedStateManager()

"""Isolated Pipeline Subprocess & ARQ Worker Runner.

Prevents Pandas / LightGBM memory spikes or hung C-extension calls from crashing
or starving the FastAPI SSE web server. Timeouts terminate the OS child process
directly with SIGKILL / TerminateProcess instead of leaking zombie threads.
"""

import asyncio
import json
import sys
from pathlib import Path
from typing import Optional, Dict, Any

MCP_DIR = Path(__file__).resolve().parent.parent.parent / "mcp_server"


async def run_pipeline_isolated(
    dataset_id: str,
    handle_missing: str = "median_impute",
    drop_duplicates: bool = True,
    normalize_headers: bool = True,
    cap_outliers: bool = True,
    test_size: float = 0.2,
    target_column: Optional[str] = None,
    user_id: Optional[str] = None,
    timeout_seconds: float = 60.0,
) -> Dict[str, Any]:
    """Executes trigger_data_pipeline inside an isolated OS subprocess with hard kill-on-timeout."""
    payload = json.dumps({
        "dataset_id": dataset_id,
        "handle_missing": handle_missing,
        "drop_duplicates": drop_duplicates,
        "normalize_headers": normalize_headers,
        "cap_outliers": cap_outliers,
        "test_size": test_size,
        "target_column": target_column,
        "user_id": user_id,
    })

    runner_code = (
        "import sys, json; "
        f"sys.path.insert(0, {json.dumps(str(MCP_DIR))}); "
        "from ml_research_server import trigger_data_pipeline; "
        "args = json.loads(sys.stdin.read()); "
        "print(trigger_data_pipeline(**args))"
    )

    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        runner_code,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(
            proc.communicate(input=payload.encode("utf-8")),
            timeout=timeout_seconds,
        )
    except asyncio.TimeoutError:
        try:
            proc.kill()
            await proc.wait()
        except ProcessLookupError:
            pass
        raise

    if proc.returncode != 0:
        err = stderr_bytes.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"Isolated pipeline worker exited with code {proc.returncode}: {err[:400]}")

    raw_out = stdout_bytes.decode("utf-8", errors="replace").strip()
    if not raw_out:
        raise RuntimeError("Isolated pipeline worker returned empty output.")

    # Parse last JSON object in stdout (ignoring any upstream library prints)
    start_idx = raw_out.find("{")
    if start_idx == -1:
        raise RuntimeError(f"Unexpected worker output: {raw_out[:200]}")
    return json.loads(raw_out[start_idx:])


async def arq_pipeline_task(ctx: Dict[str, Any], job_payload: Dict[str, Any]) -> Dict[str, Any]:
    """ARQ worker task entrypoint for distributed Redis worker deployments."""
    from .queue import state_store

    job_id = job_payload.pop("job_id", None)
    if job_id:
        state_store.publish_job_event(job_id, {"type": "thought", "content": f"Remote ARQ worker picked up job {job_id}..."})
    try:
        res = await run_pipeline_isolated(**job_payload)
        if job_id:
            state_store.publish_job_event(job_id, {"type": "done", "result": res})
        return res
    except Exception as exc:
        if job_id:
            state_store.publish_job_event(job_id, {"type": "error", "error_message": str(exc)})
        raise


async def _worker_startup(ctx: Dict[str, Any]) -> None:
    """Fail fast on unsafe production configuration before picking up jobs."""
    from .config import settings
    settings.validate_production_security()


class WorkerSettings:
    """ARQ Worker configuration: run via `arq backend.app.worker.WorkerSettings`."""
    functions = [arq_pipeline_task]
    on_startup = _worker_startup
    job_timeout = 120
    max_jobs = 4

    try:
        from arq.connections import RedisSettings
        from .config import settings
        if settings.REDIS_URL:
            redis_settings = RedisSettings.from_dsn(settings.REDIS_URL)
    except Exception:
        pass

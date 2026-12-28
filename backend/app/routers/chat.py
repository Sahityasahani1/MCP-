"""Chat & SSE Streaming Router with Multi-Tenant User Isolation."""

import uuid
from typing import Dict, Any
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from ..schemas.events import ChatRequest, ApprovalRequest
from ..agent.orchestrator import AgentOrchestrator
from ..agent.memory import session_memory
from ..auth import get_current_user
from ..config import settings
from ..queue import state_store
from ..db.database import amra_db

router = APIRouter(prefix="/api/chat", tags=["Chat & Agent"])


@router.post("/stream")
async def stream_chat(
    request: ChatRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Initiates multi-turn SSE streaming agent reasoning isolated by authenticated user."""
    session_id = request.session_id or f"sess_{uuid.uuid4().hex[:12]}"
    user_id = current_user.get("id", "usr_default_dev")

    allowed, _ = state_store.check_rate_limit("chat", user_id, settings.RATE_LIMIT_CHAT_RPM, 60)
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded. Please wait a few seconds before sending another query.",
        )

    return StreamingResponse(
        AgentOrchestrator.stream_chat_turn(
            message=request.message,
            session_id=session_id,
            provider_override=request.provider,
            user_id=user_id,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "X-Session-ID": session_id,
        },
    )


@router.post("/approve")
async def approve_pipeline(
    request: ApprovalRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Executes or rejects the data pipeline after receiving HITL token authorization."""
    user_id = current_user.get("id", "usr_default_dev")
    return StreamingResponse(
        AgentOrchestrator.stream_approval_execution(
            approval_token=request.approval_token,
            session_id=request.session_id,
            action=request.action,
            custom_recipe=request.custom_recipe,
            user_id=user_id,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/sessions")
async def list_sessions(
    limit: int = 30,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Lists historical chat sessions from SQLite store strictly isolated by current user."""
    user_id = current_user.get("id", "usr_default_dev")
    return {
        "sessions": session_memory.list_sessions(user_id=user_id, limit=limit),
    }


@router.get("/history/{session_id}")
async def get_session_history(
    session_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Retrieves conversation history for a given session belonging to the current user."""
    user_id = current_user.get("id", "usr_default_dev")
    return {
        "session_id": session_id,
        "messages": session_memory.get_history(session_id=session_id, user_id=user_id, limit=50),
    }


@router.delete("/sessions/{session_id}")
async def delete_session(
    session_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Deletes a historical chat session owned by the current authenticated user."""
    user_id = current_user.get("id", "usr_default_dev")
    deleted = session_memory.db.delete_user_session(session_id=session_id, user_id=user_id)
    return {
        "status": "deleted" if deleted else "not_found",
        "session_id": session_id,
    }


@router.get("/jobs/{job_id}")
async def get_pipeline_job_status(
    job_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Retrieves the status of a pipeline execution job owned by the current user."""
    user_id = current_user.get("id", "usr_default_dev")
    job = amra_db.get_pipeline_job(job_id)
    if not job or (job.get("user_id") != user_id and current_user.get("role") != "admin"):
        raise HTTPException(status_code=404, detail="Pipeline job not found.")
    return job

"""Autonomous Agent Orchestration Engine with HITL Gatekeeping & SSE Streaming."""

import json
import secrets
import asyncio
import re
import time
import uuid
from typing import AsyncGenerator, Dict, Any, Optional, List
from pathlib import Path
import sys
import pandas as pd

# Ensure mcp_server is reachable
MCP_DIR = Path(__file__).resolve().parent.parent.parent.parent / "mcp_server"
if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

from services.discovery_service import DiscoveryService
from tools.query_utils import (
    QUERY_ACRONYMS,
    STOP_PHRASES,
    GENERIC_SEARCH_STOPWORDS,
    extract_search_keywords as _extract_search_keywords,
    expand_search_query as _expand_search_query,
)
from ml_research_server import trigger_data_pipeline
from .factory import get_model_adapter, AMRA_TOOLS_DECLARATIONS
from .memory import session_memory
from ..config import settings
from ..queue import state_store
from ..worker import run_pipeline_isolated
from ..storage import storage_manager
from ..db.database import amra_db
from ..auth import decrypt_secret
from ..schemas.events import (
    ThoughtEvent,
    ToolStartEvent,
    ToolResultEvent,
    HITLRequiredEvent,
    TextDeltaEvent,
    CostAuditEvent,
    CompleteEvent,
    ErrorEvent,
)

# Active pending approval tokens (shared with distributed state_store)
PENDING_APPROVALS: Dict[str, Dict[str, Any]] = state_store.pending_approvals

# Unified discovery boundary [P3.0 / P3.6]
_default_discovery_service = DiscoveryService()


def _inspect_local_schema(dataset_id: str, user_id: Optional[str]) -> Dict[str, Any]:
    """Quickly inspects header columns of an uploaded local dataset for schema-aware HITL prompts."""
    if not dataset_id.startswith("local/"):
        return {}
    stem = dataset_id[len("local/"):].strip()
    if not re.match(r"^[a-zA-Z0-9_\-]+$", stem):
        return {}
    raw_base = settings.DATA_RAW_DIR.resolve()
    search_dirs: List[Path] = []
    if user_id:
        search_dirs.append(storage_manager.get_user_raw_dir(user_id))
    search_dirs.append(raw_base)
    for d in search_dirs:
        for ext in (".csv", ".parquet", ".xlsx", ".jsonl", ".json"):
            cand = (d / f"{stem}{ext}").resolve()
            if raw_base in cand.parents and cand.exists():
                try:
                    if ext == ".csv":
                        df = pd.read_csv(cand, nrows=20)
                    elif ext == ".parquet":
                        df = pd.read_parquet(cand).head(20)
                    elif ext == ".xlsx":
                        df = pd.read_excel(cand, nrows=20)
                    else:
                        df = pd.read_json(cand, lines=(ext == ".jsonl")).head(20)
                    cols = [str(c) for c in df.columns[:50]]
                    return {"available_columns": cols}
                except Exception:
                    return {}
    return {}

_META_EXACT_PHRASES = (
    "who are you",
    "what can you do",
    "how does amra",
    "how amra works",
    "explain amra",
    "amra architecture",
    "how does the backend work",
    "how does this website",
    "challenge this website",
    "durability of the project",
    "sample input",
    "help me understand amra",
)

_GREETING_WORDS = {"hi", "hello", "hey", "greetings", "help"}


def classify_query_intent(message: str, history_len: int = 0) -> Dict[str, Any]:
    """Deterministic query router separating platform meta inquiries from research/dataset intents [P1.4]."""
    msg_lower = (message or "").lower().strip()
    clean_keywords = _extract_search_keywords(message)
    expanded_q = _expand_search_query(clean_keywords)

    local_match = re.search(r"\blocal/([a-zA-Z0-9_\-]+)\b", message or "")
    local_dataset_id = f"local/{local_match.group(1)}" if local_match else None
    pdf_urls = re.findall(r"https://[^\s)>\"]+\.pdf\b", message or "")

    if local_dataset_id:
        return {
            "route": "local",
            "is_meta": False,
            "is_academic": False,
            "is_dataset": False,
            "local_dataset_id": local_dataset_id,
            "pdf_urls": pdf_urls,
            "clean_keywords": clean_keywords,
            "expanded_query": expanded_q,
        }

    msg_words = set(re.findall(r"[a-z]+", msg_lower))
    is_greeting = bool(msg_words) and msg_words <= _GREETING_WORDS
    is_meta = is_greeting or any(phrase in msg_lower for phrase in _META_EXACT_PHRASES)
    if is_meta:
        return {
            "route": "meta",
            "is_meta": True,
            "is_academic": False,
            "is_dataset": False,
            "local_dataset_id": None,
            "pdf_urls": [],
            "clean_keywords": clean_keywords,
            "expanded_query": expanded_q,
        }

    has_slug = bool(re.search(r"\b[a-zA-Z0-9_-]+/[a-zA-Z0-9_.-]+\b", message or "") and "http" not in msg_lower)
    paper_kw = any(
        re.search(rf"\b{re.escape(w)}\b", msg_lower)
        for w in ("paper", "papers", "arxiv", "openalex", "literature", "research", "survey", "citation", "citations", "methodology", "loss function", "compare", "sota")
    ) or bool(re.search(r"\b(?:cs|stat|q-bio|physics|math)\.[a-zA-Z-]+\b", msg_lower))

    dataset_kw = has_slug or any(
        re.search(rf"\b{re.escape(w)}\b", msg_lower)
        for w in ("data", "dataset", "datasets", "kaggle", "huggingface", "hugging face", "openml", "uci", "csv", "parquet", "table", "tabular", "clean", "download", "train", "ingest", "regression", "classification", "forecasting")
    )

    # Explicit PDF URL without explicit paper/dataset search request routes directly to PDF inspection
    if pdf_urls and not any(w in msg_lower for w in ("search", "find papers", "find dataset", "dataset")):
        return {
            "route": "pdf",
            "is_meta": False,
            "is_academic": False,
            "is_dataset": False,
            "local_dataset_id": None,
            "pdf_urls": pdf_urls,
            "clean_keywords": clean_keywords,
            "expanded_query": expanded_q,
        }

    if paper_kw and not dataset_kw:
        is_academic, is_dataset, route = True, False, "papers"
    elif dataset_kw and not paper_kw:
        is_academic, is_dataset, route = False, True, "datasets"
    elif paper_kw and dataset_kw:
        is_academic, is_dataset, route = True, True, "both"
    elif clean_keywords and (history_len <= 1 or len(clean_keywords.split()) >= 1):
        is_academic, is_dataset, route = True, True, "both"
    else:
        is_academic, is_dataset, route = False, False, "meta"

    return {
        "route": route,
        "is_meta": (route == "meta"),
        "is_academic": is_academic,
        "is_dataset": is_dataset,
        "local_dataset_id": None,
        "pdf_urls": pdf_urls,
        "clean_keywords": clean_keywords,
        "expanded_query": expanded_q,
    }


async def _collect_adapter_stream(adapter: Any, messages: List[Dict[str, str]]) -> tuple[List[str], Optional[Dict[str, Any]]]:
    """Buffers deltas per adapter attempt so mid-stream failures never leave torn chunks before failover [P1.5]."""
    chunks: List[str] = []
    meta: Optional[Dict[str, Any]] = None
    async for ev in adapter.generate_stream(messages=messages, tools_manifest=AMRA_TOOLS_DECLARATIONS):
        if ev.get("type") == "delta" and ev.get("content"):
            chunks.append(ev["content"])
        elif ev.get("type") == "meta":
            meta = ev
    return chunks, meta


class AgentOrchestrator:
    """Orchestrates research discovery, tool dispatch, and streaming events."""

    @staticmethod
    async def stream_chat_turn(
        message: str,
        session_id: str,
        provider_override: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> AsyncGenerator[str, None]:
        """Executes full agent turn and yields formatted SSE data strings."""
        try:
            # 1. Thought Event
            yield f"data: {ThoughtEvent(content='Understanding your request...').model_dump_json()}\n\n"
            await asyncio.sleep(0.05)

            # 2. Add User Message to Memory
            session_memory.add_message(session_id=session_id, role="user", content=message, user_id=user_id)
            history = session_memory.get_history(session_id=session_id, user_id=user_id, limit=6)

            # Convert history to format needed by adapters
            formatted_messages = [{"role": m["role"], "content": m["content"]} for m in history]

            # 3. Deterministic Intent Routing & Clean Keyword Extraction [P1.4]
            msg_lower = message.lower()
            route_info = classify_query_intent(message, history_len=len(history))
            clean_keywords = route_info["clean_keywords"]
            expanded_q = route_info["expanded_query"]
            found_papers = []
            found_datasets = []
            source_statuses: List[Dict[str, Any]] = []
            source_warnings: List[str] = []
            disc_degraded: bool = False

            is_meta_inquiry = route_info["is_meta"]
            local_dataset_id = route_info["local_dataset_id"]
            is_academic = route_info["is_academic"]

            # Dataset discovery strictly respects classify_query_intent (paper-only stays paper-only) [P1.4]
            is_dataset = route_info["is_dataset"]

            if is_academic:
                yield f"data: {ThoughtEvent(content='Searching academic literature...').model_dump_json()}\n\n"
                yield f"data: {ToolStartEvent(tool='search_academic_papers', args={'query': clean_keywords, 'sources': ['arXiv', 'OpenAlex']}).model_dump_json()}\n\n"

            if is_dataset:
                yield f"data: {ThoughtEvent(content='Searching public datasets...').model_dump_json()}\n\n"
                yield f"data: {ToolStartEvent(tool='find_kaggle_datasets', args={'query': clean_keywords, 'sources': ['Kaggle', 'Hugging Face', 'OpenML', 'UCI']}).model_dump_json()}\n\n"

            if is_academic or is_dataset:
                disc_plan = _default_discovery_service.build_plan(message)
                disc_out = await _default_discovery_service.discover_async(
                    message,
                    include_papers=is_academic,
                    include_datasets=is_dataset,
                    use_cache=True,
                    plan=disc_plan,
                )
                source_statuses.extend(disc_out.get("source_statuses", []))
                source_warnings.extend(disc_out.get("warnings", []))
                disc_degraded = bool(disc_out.get("degraded", False))
                p_statuses = [s for s in source_statuses if s.get("source") in ("arXiv", "OpenAlex")]
                d_statuses = [s for s in source_statuses if s.get("source") not in ("arXiv", "OpenAlex")]

                if is_academic:
                    found_papers = disc_out.get("papers", [])[:5]
                    yield f"data: {ToolResultEvent(tool='search_academic_papers', result=found_papers, source_statuses=p_statuses, degraded=any(s.get('status') in ('error', 'degraded') for s in p_statuses), warnings=[w for w in source_warnings if 'arXiv' in w or 'OpenAlex' in w]).model_dump_json()}\n\n"
                    await asyncio.sleep(0.05)

                if is_dataset:
                    found_datasets = disc_out.get("datasets", [])[:4]
                    yield f"data: {ToolResultEvent(tool='find_kaggle_datasets', result=found_datasets, source_statuses=d_statuses, degraded=any(s.get('status') in ('error', 'degraded') for s in d_statuses), warnings=[w for w in source_warnings if 'arXiv' not in w and 'OpenAlex' not in w]).model_dump_json()}\n\n"
                    await asyncio.sleep(0.05)

            # Check for data cleaning / execution intent (HITL Intercept)
            explicit_ds_match = re.search(r"\b([a-zA-Z0-9_-]+/[a-zA-Z0-9_.-]+)\b", message)
            target_ds = local_dataset_id
            target_source = None
            if not target_ds and any(w in msg_lower for w in ["clean", "download", "run pipeline", "ingest", "process data"]):
                if explicit_ds_match and "/" in explicit_ds_match.group(1) and not explicit_ds_match.group(1).startswith("http"):
                    target_ds = explicit_ds_match.group(1)
                    matching_ds = next((d for d in found_datasets if d.get("dataset_id") == target_ds), None)
                    if matching_ds:
                        target_source = matching_ds.get("source")
                elif found_datasets:
                    target_ds = found_datasets[0]["dataset_id"]
                    target_source = found_datasets[0].get("source")

            if target_ds:
                token = f"hitl_tok_{secrets.token_hex(8)}"
                schema_hint = _inspect_local_schema(target_ds, user_id)
                recipe = {
                    "handle_missing": "median_impute",
                    "drop_duplicates": True,
                    "normalize_headers": True,
                    "cap_outliers": True,
                    "train_test_split": "80/20 Stratified",
                    "train_baseline": True,
                    "export_formats": ["CSV", "Parquet", "Train Parquet", "Test Parquet"],
                    **schema_hint,
                }
                now = time.time()
                state_store.save_hitl_token(
                    token,
                    {
                        "session_id": session_id,
                        "user_id": user_id,
                        "dataset_id": target_ds,
                        "source": target_source,
                        "recipe": recipe,
                        "created_at": now,
                        "expires_at": now + 600.0,  # 10-Minute TTL
                    },
                    ttl_seconds=600,
                )

                yield f"data: {HITLRequiredEvent(dataset_id=target_ds, cleaning_recipe=recipe, approval_token=token).model_dump_json()}\n\n"

            # Optional Structured PaperInsight Comparison when user shares PDF URLs or asks for deep comparison [P4.4]
            paper_insights: List[Dict[str, Any]] = []
            target_pdf_urls: List[str] = list(route_info["pdf_urls"])
            if not target_pdf_urls and found_papers and any(k in msg_lower for k in ["compare", "methodology", "loss function", "read pdf", "extract from pdf", "deep dive"]):
                target_pdf_urls = [p["pdf_url"] for p in found_papers[:3] if p.get("pdf_url")]

            if target_pdf_urls:
                yield f"data: {ThoughtEvent(content='Reading research paper PDFs...').model_dump_json()}\n\n"
                target_papers_for_pdf = []
                for u in target_pdf_urls[:3]:
                    match_p = next((p for p in found_papers if p.get("pdf_url") == u), None)
                    target_papers_for_pdf.append(match_p or {"pdf_url": u, "title": "", "id": u})
                insights_res = await asyncio.to_thread(
                    _default_discovery_service.compare_papers,
                    target_papers_for_pdf,
                    clean_keywords,
                    3,
                    True,
                )
                paper_insights = [ins for ins in (insights_res or []) if isinstance(ins, dict) and ins.get("excerpts")]
                if paper_insights:
                    yield f"data: {ToolResultEvent(tool='extract_paper_insights', result=paper_insights).model_dump_json()}\n\n"

            # 4. Synthesize with Sustainable LLM (BYOK support + token-by-token streaming + resilient fallback)
            effective_prov = (provider_override or settings.MODEL_PROVIDER).lower()
            byok_key = None
            if user_id and effective_prov in ("gemini", "groq"):
                try:
                    enc_key = amra_db.get_user_credential(user_id=user_id, provider=effective_prov)
                    if enc_key:
                        byok_key = decrypt_secret(enc_key)
                except Exception:
                    byok_key = None

            def _provider_key_available(prov: str, key: Optional[str]) -> bool:
                if prov == "gemini":
                    return bool(key or settings.GEMINI_API_KEY)
                if prov == "groq":
                    return bool(key or settings.GROQ_API_KEY)
                if prov == "ollama":
                    return True
                if prov == "mock":
                    # Mock is a test/offline adapter only, never a silent production fallback.
                    return not settings.is_production()
                return False

            key_available = _provider_key_available(effective_prov, byok_key)
            # If the requested provider has no key, transparently use the user's other saved BYOK key.
            if not key_available and effective_prov in ("gemini", "groq"):
                alt_prov = "groq" if effective_prov == "gemini" else "gemini"
                alt_key = None
                if user_id:
                    try:
                        enc_alt = amra_db.get_user_credential(user_id=user_id, provider=alt_prov)
                        if enc_alt:
                            alt_key = decrypt_secret(enc_alt)
                    except Exception:
                        alt_key = None
                if alt_key or _provider_key_available(alt_prov, None):
                    effective_prov = alt_prov
                    byok_key = alt_key
                    key_available = True

            if not key_available:
                unique_warnings = list(dict.fromkeys(source_warnings))
                if effective_prov in ("gemini", "groq"):
                    provider_label = "Gemini" if effective_prov == "gemini" else "Groq"
                    missing_msg = (
                        f"No **{provider_label}** API key is configured. "
                        f"Open **Settings** and add your own {provider_label} API key, "
                        "or switch to a provider you have configured, then try again."
                    )
                else:
                    missing_msg = (
                        "The requested LLM provider is not available. "
                        "Open **Settings** and configure your own Gemini or Groq API key, then try again."
                    )
                yield f"data: {TextDeltaEvent(content=missing_msg).model_dump_json()}\n\n"
                session_memory.add_message(
                    session_id=session_id,
                    role="assistant",
                    content=missing_msg,
                    user_id=user_id,
                    metadata={
                        "papers_count": len(found_papers),
                        "datasets_count": len(found_datasets),
                        "papers": found_papers,
                        "datasets": found_datasets,
                        "paper_insights": paper_insights,
                        "source_statuses": source_statuses,
                        "warnings": unique_warnings,
                        "degraded": disc_degraded,
                    },
                )
                yield f"data: {CompleteEvent(session_id=session_id, source_statuses=source_statuses or None, degraded=disc_degraded, warnings=unique_warnings or None, paper_insights=paper_insights or None).model_dump_json()}\n\n"
                return

            adapter = get_model_adapter(effective_prov, api_key_override=byok_key)
            llm_messages = list(formatted_messages)
            if found_papers or found_datasets or target_ds or paper_insights:
                grounded_notes = [
                    "You are AMRA (Autonomous ML Research Agent). Base your answer strictly on these verified tool results (never invent URLs or metrics):"
                ]
                if found_papers:
                    grounded_notes.append(
                        "Papers: " + "; ".join(
                            f"{p.get('title')} ({p.get('source', 'arXiv')}, citations={p.get('citation_count')}, pdf={p.get('pdf_url')})"
                            for p in found_papers[:5]
                        )
                    )
                if paper_insights:
                    for pi in paper_insights:
                        ex_str = " | ".join(
                            f"[p.{ex.get('page')} | {ex.get('section')}] {ex.get('text')}"
                            for ex in (pi.get("excerpts") or [])[:2]
                            if isinstance(ex, dict)
                        )
                        grounded_notes.append(
                            f"PaperInsight ({pi.get('pdf_url')}): method={pi.get('method')} | dataset={pi.get('dataset')} | metrics={pi.get('metrics')} | results={pi.get('results')} | excerpts={ex_str}"
                        )
                if found_datasets:
                    grounded_notes.append(
                        "Datasets: " + "; ".join(
                            f"{d.get('dataset_id')} ({d.get('source', 'Kaggle')}, {d.get('size_mb')}MB, usability={d.get('usability_score')})"
                            for d in found_datasets[:4]
                        )
                    )
                if target_ds:
                    grounded_notes.append(f"HITL Pipeline authorization proposed for dataset: {target_ds}")
                if source_warnings:
                    grounded_notes.append("Source Status Notes: " + "; ".join(dict.fromkeys(source_warnings)))
                llm_messages = [{"role": "system", "content": "\n".join(grounded_notes)}] + llm_messages

            streamed_chunks: List[str] = []
            llm_meta: Optional[Dict[str, Any]] = None
            try:
                streamed_chunks, llm_meta = await _collect_adapter_stream(adapter, llm_messages)
                if not streamed_chunks and not (llm_meta and llm_meta.get("text")):
                    raise RuntimeError("Empty stream from primary LLM adapter")
            except Exception:
                # Seamless auto-failover from Gemini -> Groq without duplicate or torn partial chunks [P1.5]
                failover_ok = False
                streamed_chunks = []
                llm_meta = None
                if effective_prov == "gemini":
                    groq_byok = None
                    if user_id:
                        try:
                            enc_g = amra_db.get_user_credential(user_id=user_id, provider="groq")
                            if enc_g:
                                groq_byok = decrypt_secret(enc_g)
                        except Exception:
                            groq_byok = None
                    if groq_byok or settings.GROQ_API_KEY:
                        try:
                            groq_adapter = get_model_adapter("groq", api_key_override=groq_byok)
                            g_chunks, g_meta = await _collect_adapter_stream(groq_adapter, llm_messages)
                            if g_chunks or (g_meta and g_meta.get("text")):
                                streamed_chunks = g_chunks
                                llm_meta = g_meta
                                failover_ok = True
                        except Exception:
                            streamed_chunks = []
                            llm_meta = None
                            failover_ok = False

                if not failover_ok:
                    clean_parts = []
                    if found_papers:
                        clean_parts.append(f"found **{len(found_papers)} research papers**")
                    if found_datasets:
                        clean_parts.append(f"identified **{len(found_datasets)} relevant datasets**")
                    if target_ds:
                        clean_parts.append(f"prepared a cleaning plan for **{target_ds}** (review and click **Run Data Preparation** below)")
                    friendly_text = (
                        f"I {' and '.join(clean_parts)} for your query."
                        if clean_parts
                        else "Here is what I found for your query."
                    )
                    if source_warnings and not clean_parts:
                        friendly_text += " Note: some upstream sources returned no results or are temporarily unavailable."
                    streamed_chunks = [friendly_text]
                    llm_meta = {
                        "provider": effective_prov,
                        "model": "assistant",
                        "prompt_tokens": 0,
                        "completion_tokens": len(friendly_text) // 4,
                        "cost_usd": 0.00,
                        "text": friendly_text,
                    }

            # Emit final verified chunks cleanly without duplicates
            emitted_parts: List[str] = []
            if streamed_chunks:
                # Split single-chunk fallback strings cleanly into multi-chunk deltas for SSE compatibility
                if len(streamed_chunks) == 1 and len(streamed_chunks[0].split()) >= 4:
                    words = streamed_chunks[0].split(" ")
                    mid = len(words) // 2
                    emit_list = [" ".join(words[:mid]) + " ", " ".join(words[mid:])]
                else:
                    emit_list = streamed_chunks
                for chunk in emit_list:
                    emitted_parts.append(chunk)
                    yield f"data: {TextDeltaEvent(content=chunk).model_dump_json()}\n\n"
            else:
                if llm_meta and llm_meta.get("text"):
                    fallback_str = llm_meta["text"]
                elif found_papers or found_datasets:
                    sources_p = sorted(list({p.get("source", "arXiv") for p in found_papers}))
                    sources_d = sorted(list({d.get("source", "Kaggle") for d in found_datasets}))
                    p_text = f"{len(found_papers)} academic papers ({', '.join(sources_p)})" if found_papers else ""
                    d_text = f"{len(found_datasets)} datasets ({', '.join(sources_d)})" if found_datasets else ""
                    summary_parts = [p for p in [p_text, d_text] if p]
                    fallback_str = f"I discovered and verified {' and '.join(summary_parts)} matching your research hypothesis."
                else:
                    fallback_str = "AMRA completed analysis."
                emitted_parts.append(fallback_str)
                yield f"data: {TextDeltaEvent(content=fallback_str).model_dump_json()}\n\n"

            assistant_text = "".join(emitted_parts).strip()

            llm_result = llm_meta or {
                "provider": effective_prov,
                "model": getattr(adapter, "model_name", "unknown"),
                "prompt_tokens": 0,
                "completion_tokens": len(assistant_text) // 4,
            }

            # 6. Yield Cost Audit Event ($0.00 proof)
            yield f"data: {CostAuditEvent(provider=llm_result['provider'], model=llm_result['model'], prompt_tokens=llm_result['prompt_tokens'], completion_tokens=llm_result['completion_tokens']).model_dump_json()}\n\n"

            # 7. Record Assistant Response in Memory
            unique_warnings = list(dict.fromkeys(source_warnings))
            session_memory.add_message(
                session_id=session_id,
                role="assistant",
                content=assistant_text,
                user_id=user_id,
                metadata={
                    "papers_count": len(found_papers),
                    "datasets_count": len(found_datasets),
                    "papers": found_papers,
                    "datasets": found_datasets,
                    "paper_insights": paper_insights,
                    "source_statuses": source_statuses,
                    "warnings": unique_warnings,
                    "degraded": disc_degraded,
                    "costAudit": {
                        "provider": llm_result["provider"],
                        "model": llm_result["model"],
                        "prompt_tokens": llm_result["prompt_tokens"],
                        "completion_tokens": llm_result["completion_tokens"],
                    },
                },
            )

            # 8. Complete Event
            yield f"data: {CompleteEvent(session_id=session_id, source_statuses=source_statuses or None, degraded=disc_degraded, warnings=unique_warnings or None, paper_insights=paper_insights or None).model_dump_json()}\n\n"

        except Exception as e:
            yield f"data: {ErrorEvent(error_message=str(e)).model_dump_json()}\n\n"

    @staticmethod
    async def stream_approval_execution(
        approval_token: str,
        session_id: str,
        action: str = "approve",
        custom_recipe: Optional[Dict[str, Any]] = None,
        user_id: Optional[str] = None,
    ) -> AsyncGenerator[str, None]:
        """Executes or cancels the approved data cleaning pipeline in an isolated subprocess worker."""
        acquired_user_slot = False
        job_id = None
        token_owner = None
        pipeline_timeout = max(1.0, float(settings.PIPELINE_JOB_TIMEOUT_SECONDS))
        try:
            task_info = state_store.peek_hitl_token(approval_token)
            if not task_info:
                yield f"data: {ErrorEvent(error_message='Invalid or expired approval token.').model_dump_json()}\n\n"
                return

            # 1. Validate User Ownership (Prevent Cross-User HITL IDOR)
            token_owner = task_info.get("user_id")
            if token_owner and user_id and token_owner != user_id:
                yield f"data: {ErrorEvent(error_message='Unauthorized: approval token belongs to another user.').model_dump_json()}\n\n"
                return

            # 2. Validate Expiration (10-minute TTL)
            now = time.time()
            if task_info.get("expires_at") and now > task_info["expires_at"]:
                state_store.pop_hitl_token(approval_token)
                yield f"data: {ErrorEvent(error_message='Approval token expired: the 10-minute authorization window has lapsed.').model_dump_json()}\n\n"
                return

            # 3. Validate Session Binding
            if task_info.get("session_id") and task_info["session_id"] != session_id:
                yield f"data: {ErrorEvent(error_message='Session mismatch: approval token does not belong to this session.').model_dump_json()}\n\n"
                return

            # Pop token atomically to prevent replay attacks
            state_store.pop_hitl_token(approval_token)

            # 4. Explicitly handle user rejection
            if action == "reject":
                yield f"data: {ThoughtEvent(content='Data preparation cancelled.').model_dump_json()}\n\n"
                summary_msg = f"Data preparation for **{task_info['dataset_id']}** was cancelled. No files were modified."
                yield f"data: {TextDeltaEvent(content=summary_msg).model_dump_json()}\n\n"
                session_memory.add_message(
                    session_id=session_id,
                    role="assistant",
                    content=summary_msg,
                    user_id=token_owner,
                )
                yield f"data: {CompleteEvent(session_id=session_id).model_dump_json()}\n\n"
                return

            effective_uid = user_id or token_owner or "usr_default_dev"
            if not state_store.try_acquire_user_job(effective_uid):
                yield f"data: {ErrorEvent(error_message='Concurrent pipeline limit reached for your account. Please wait for your active job to finish.').model_dump_json()}\n\n"
                return
            acquired_user_slot = True

            dataset_id = task_info["dataset_id"]
            source = task_info.get("source")
            recipe = task_info["recipe"]
            if custom_recipe:
                recipe = {**recipe, **custom_recipe}

            job_id = f"job_{uuid.uuid4().hex[:12]}"
            amra_db.create_pipeline_job(job_id=job_id, user_id=effective_uid, session_id=session_id, dataset_id=dataset_id)
            amra_db.update_pipeline_job(job_id=job_id, status="running")

            yield f"data: {ThoughtEvent(content=f'Preparing and cleaning dataset {dataset_id}...').model_dump_json()}\n\n"
            yield f"data: {ToolStartEvent(tool='trigger_data_pipeline', args={'dataset_id': dataset_id, 'job_id': job_id, **recipe}).model_dump_json()}\n\n"
            yield ": keepalive\n\n"

            # Run cleaning pipeline in isolated OS subprocess guarded by global semaphore & configurable killswitch
            worker_user_scope = effective_uid if token_owner else None
            try:
                async with state_store.get_global_semaphore():
                    parsed_result = await asyncio.wait_for(
                        run_pipeline_isolated(
                            dataset_id=dataset_id,
                            handle_missing=recipe.get("handle_missing", "median_impute"),
                            drop_duplicates=recipe.get("drop_duplicates", True),
                            normalize_headers=recipe.get("normalize_headers", True),
                            cap_outliers=recipe.get("cap_outliers", True),
                            test_size=recipe.get("test_size", 0.2),
                            target_column=recipe.get("target_column"),
                            user_id=worker_user_scope,
                            timeout_seconds=pipeline_timeout,
                        ),
                        timeout=pipeline_timeout,
                    )
            except asyncio.TimeoutError:
                limit_label = f"{pipeline_timeout:g}s"
                amra_db.update_pipeline_job(job_id=job_id, status="timeout", error_message=f"Exceeded {limit_label} execution limit")
                yield f"data: {ErrorEvent(error_message=f'Execution watchdog triggered: data pipeline for {dataset_id} exceeded {limit_label} timeout limit.').model_dump_json()}\n\n"
                return

            if parsed_result.get("status") == "error":
                amra_db.update_pipeline_job(job_id=job_id, status="failed", error_message=parsed_result.get("error_message"))
                yield f"data: {ErrorEvent(error_message=parsed_result.get('error_message', 'Pipeline execution failed.')).model_dump_json()}\n\n"
                return

            # Register generated artifacts for tenant ownership & optional Cloudflare R2 upload
            for path_key in ("output_csv_filepath", "output_parquet_filepath", "train_parquet_filepath", "test_parquet_filepath"):
                fp = parsed_result.get(path_key)
                if fp and Path(fp).exists():
                    p = Path(fp)
                    r2_key = f"processed/{effective_uid}/{p.name}"
                    storage_manager.upload_to_r2(p, r2_key)
                    amra_db.register_artifact(
                        user_id=effective_uid,
                        filename=p.name,
                        fmt=p.suffix[1:].upper(),
                        storage_key=r2_key,
                        size_bytes=p.stat().st_size,
                        dataset_id=dataset_id,
                    )

            amra_db.update_pipeline_job(job_id=job_id, status="completed", result=parsed_result)
            yield f"data: {ToolResultEvent(tool='trigger_data_pipeline', result=parsed_result).model_dump_json()}\n\n"

            # Text summary of cleaning
            delta = parsed_result.get("health_score_delta", 0.0)
            score_after = parsed_result.get("stats_after", {}).get("health_score", 100.0)
            baseline_info = parsed_result.get("baseline_benchmark", {})
            metrics_str = ""
            if baseline_info and baseline_info.get("status") == "success":
                m = baseline_info.get("metrics", {})
                algo = m.get("algorithm", "Baseline Model")
                auc = f", ROC-AUC: `{m.get('roc_auc')}`" if "roc_auc" in m else ""
                acc = f", Accuracy: `{m.get('accuracy')}`" if "accuracy" in m else ""
                metrics_str = f"\n* **Baseline ML Benchmark ({algo}):**{acc}{auc}"

            summary_msg = (
                f"Your dataset **{dataset_id}** is cleaned and ready!\n\n"
                f"- **Data Quality Score:** {score_after}/100 (+{delta})\n"
                f"- **Results & Downloads:** Inspect the preview table and model metrics below.{metrics_str}"
            )
            yield f"data: {TextDeltaEvent(content=summary_msg).model_dump_json()}\n\n"

            session_memory.add_message(
                session_id=session_id,
                role="assistant",
                content=summary_msg,
                user_id=token_owner,
                metadata={"pipelineResult": parsed_result},
            )
            yield f"data: {CompleteEvent(session_id=session_id).model_dump_json()}\n\n"

        except Exception as e:
            if job_id:
                amra_db.update_pipeline_job(job_id=job_id, status="failed", error_message=str(e))
            yield f"data: {ErrorEvent(error_message=str(e)).model_dump_json()}\n\n"
        finally:
            if acquired_user_slot:
                state_store.release_user_job(user_id or token_owner or "usr_default_dev")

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

from tools.arxiv_tool import search_academic_papers
from tools.openalex_tool import search_openalex_papers
from tools.kaggle_tool import find_kaggle_datasets
from tools.hf_dataset_tool import find_huggingface_datasets
from tools.pdf_reader_tool import extract_paper_insights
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

QUERY_ACRONYMS: Dict[str, str] = {
    "gnn": "graph neural network",
    "llm": "large language model",
    "sota": "state of the art",
    "rl": "reinforcement learning",
    "nlp": "natural language processing",
    "cv": "computer vision",
    "fraud": "fraud detection",
    "churn": "customer churn",
    "tabular": "tabular dataset classification",
}

STOP_PHRASES = [
    "can you find me", "find me", "can you", "please find", "show me", "give me",
    "search for", "look for", "i want to find", "i need", "looking for",
    "recent papers on", "papers on", "papers about", "paper on", "paper about",
    "academic papers on", "literature on", "source datasets for", "source dataset for",
    "datasets for", "dataset for", "datasets on", "dataset on",
    "benchmark dataset to", "benchmark dataset", "benchmark to test them",
    "and clean it", "and clean a", "and download", "to test them", "to test it",
    "check the durability of the project", "challenge this website",
    "how does the backend work", "how it works", "what tech is used"
]

GENERIC_SEARCH_STOPWORDS = {
    "a", "an", "the", "and", "or", "in", "on", "at", "to", "for", "of", "with",
    "by", "from", "up", "about", "into", "over", "after", "is", "are", "was",
    "were", "be", "been", "being", "have", "has", "had", "do", "does", "did",
    "can", "could", "will", "would", "should", "some", "any", "this", "that",
    "these", "those", "my", "your", "its", "their", "our", "all", "both",
    "each", "few", "more", "most", "other", "such", "only", "own", "same",
    "so", "than", "too", "very", "just", "now", "paper", "papers",
    "dataset", "datasets", "data", "benchmark", "benchmarks", "clean",
    "cleaned", "cleaning", "recent", "sota", "source", "find", "search"
}


def _extract_search_keywords(raw_text: str) -> str:
    """Strips conversational boilerplate and isolates the actual research domain/subject."""
    cleaned = raw_text.lower()
    for phrase in STOP_PHRASES:
        cleaned = cleaned.replace(phrase, " ")
    cleaned = re.sub(r"[^\w\s-]", " ", cleaned)
    words = [w for w in cleaned.split() if w not in GENERIC_SEARCH_STOPWORDS and len(w) > 2]
    keywords = " ".join(words).strip()
    return keywords if keywords else raw_text.strip()


def _expand_search_query(raw_query: str) -> str:
    """Expands domain abbreviations to maximize search recall across repositories."""
    tokens = raw_query.lower().split()
    expanded = []
    for t in tokens:
        clean_t = re.sub(r"[^\w]", "", t)
        if clean_t in QUERY_ACRONYMS:
            expanded.append(QUERY_ACRONYMS[clean_t])
        else:
            expanded.append(t)
    return " ".join(expanded)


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

            # 3. Intent Routing & Clean Keyword Extraction
            msg_lower = message.lower()
            clean_keywords = _extract_search_keywords(message)
            expanded_q = _expand_search_query(clean_keywords)
            found_papers = []
            found_datasets = []

            # Check if this is a meta inquiry about AMRA itself (architecture, how it works, sample inputs, durability)
            is_meta_inquiry = any(
                q in msg_lower for q in [
                    "how does", "how it works", "how it fetch", "what tech", "architecture",
                    "explain", "what are the gap", "sample input", "durability", "challenge this",
                    "who are you", "what can you do", "help me understand"
                ]
            )

            # Check if user explicitly referenced an uploaded local dataset (e.g., local/my_file)
            local_match = re.search(r"\blocal/([a-zA-Z0-9_\-]+)\b", message)
            local_dataset_id = f"local/{local_match.group(1)}" if local_match else None

            # Check for academic literature intent (only if not a pure meta inquiry or pure local CSV clean)
            is_academic = not is_meta_inquiry and not local_dataset_id and (
                any(w in msg_lower for w in ["paper", "arxiv", "openalex", "literature", "algorithm", "research", "recent", "sota", "citation"])
                or (len(history) <= 1 and len(clean_keywords.split()) >= 1 and not any(w in msg_lower for w in ["hi", "hello", "hey", "test"]))
            )

            if is_academic:
                yield f"data: {ThoughtEvent(content='Searching academic literature...').model_dump_json()}\n\n"
                yield f"data: {ToolStartEvent(tool='search_academic_papers', args={'query': clean_keywords, 'sources': ['arXiv', 'OpenAlex']}).model_dump_json()}\n\n"

                arxiv_future = asyncio.to_thread(search_academic_papers, query=clean_keywords, max_results=3)
                openalex_future = asyncio.to_thread(search_openalex_papers, query=expanded_q, max_results=3)

                results_pair = await asyncio.gather(arxiv_future, openalex_future, return_exceptions=True)
                arxiv_papers = results_pair[0] if isinstance(results_pair[0], list) else []
                openalex_papers = results_pair[1] if isinstance(results_pair[1], list) else []

                for p in arxiv_papers:
                    p.setdefault("source", "arXiv")
                    p.setdefault("citation_count", None)

                # Merge & deduplicate by normalized title
                all_papers = []
                seen_titles = set()
                for p in (openalex_papers + arxiv_papers):
                    norm_t = re.sub(r"[^a-z0-9]", "", p.get("title", "").lower())[:40]
                    if norm_t and norm_t not in seen_titles:
                        seen_titles.add(norm_t)
                        all_papers.append(p)

                # Sort by verified citation count descending (nulls last)
                all_papers.sort(key=lambda x: (x.get("citation_count") or 0), reverse=True)
                found_papers = all_papers[:5]

                yield f"data: {ToolResultEvent(tool='search_academic_papers', result=found_papers).model_dump_json()}\n\n"
                await asyncio.sleep(0.05)

            # Check for dataset sourcing intent (skip if user supplied an exact local/ upload)
            is_dataset = not is_meta_inquiry and not local_dataset_id and (
                any(w in msg_lower for w in ["data", "dataset", "kaggle", "huggingface", "hf", "csv", "table", "benchmark"])
                or len(found_papers) > 0
            )

            if is_dataset:
                yield f"data: {ThoughtEvent(content='Searching public datasets...').model_dump_json()}\n\n"
                yield f"data: {ToolStartEvent(tool='find_kaggle_datasets', args={'query': clean_keywords, 'sources': ['Kaggle', 'Hugging Face']}).model_dump_json()}\n\n"

                kaggle_future = asyncio.to_thread(find_kaggle_datasets, query=clean_keywords, max_results=2)
                hf_future = asyncio.to_thread(find_huggingface_datasets, query=expanded_q, max_results=2)

                results_ds = await asyncio.gather(kaggle_future, hf_future, return_exceptions=True)
                kaggle_ds = results_ds[0] if isinstance(results_ds[0], list) else []
                hf_ds = results_ds[1] if isinstance(results_ds[1], list) else []

                for d in kaggle_ds:
                    d.setdefault("source", "Kaggle")

                all_datasets = []
                seen_ids = set()
                kw_tokens = set(re.findall(r"\w+", clean_keywords.lower()))

                for d in (kaggle_ds + hf_ds):
                    ds_id = d.get("dataset_id", "").lower()
                    if ds_id and ds_id not in seen_ids:
                        seen_ids.add(ds_id)
                        # Compute relevance score against research keywords
                        search_corpus = (d.get("title", "") + " " + ds_id + " " + " ".join(d.get("tags", []))).lower()
                        overlap_score = sum(1 for kw in kw_tokens if kw in search_corpus)
                        d["_relevance_score"] = overlap_score
                        all_datasets.append(d)

                # Sort by keyword relevance first, then download count & usability
                all_datasets.sort(
                    key=lambda x: (
                        x.get("_relevance_score", 0),
                        (x.get("download_count") or 0),
                        x.get("usability_score", 0.0),
                    ),
                    reverse=True,
                )
                for d in all_datasets:
                    d.pop("_relevance_score", None)

                found_datasets = all_datasets[:4]

                yield f"data: {ToolResultEvent(tool='find_kaggle_datasets', result=found_datasets).model_dump_json()}\n\n"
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

            # Optional PDF Insights extraction when user shares an academic PDF URL or requests paper deep-dive
            pdf_excerpts: List[Dict[str, Any]] = []
            pdf_url_match = re.search(r"https://[^\s)>\"]+\.pdf\b", message)
            target_pdf_urls: List[str] = []
            if pdf_url_match:
                target_pdf_urls.append(pdf_url_match.group(0))
            elif found_papers and any(k in msg_lower for k in ["compare", "methodology", "loss function", "read pdf", "extract from pdf", "deep dive"]):
                target_pdf_urls = [p["pdf_url"] for p in found_papers[:2] if p.get("pdf_url")]

            if target_pdf_urls:
                yield f"data: {ThoughtEvent(content='Reading research paper PDFs...').model_dump_json()}\n\n"
                pdf_tasks = [asyncio.to_thread(extract_paper_insights, pdf_url=u, focus_query=clean_keywords) for u in target_pdf_urls]
                pdf_results = await asyncio.gather(*pdf_tasks, return_exceptions=True)
                for res in pdf_results:
                    if isinstance(res, dict) and res.get("excerpts"):
                        pdf_excerpts.append(res)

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

            adapter = get_model_adapter(provider_override, api_key_override=byok_key)
            llm_messages = list(formatted_messages)
            if found_papers or found_datasets or target_ds or pdf_excerpts:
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
                if pdf_excerpts:
                    for pe in pdf_excerpts:
                        grounded_notes.append(f"PDF Excerpts ({pe.get('pdf_url')}): " + " | ".join(pe.get("excerpts", [])[:2]))
                if found_datasets:
                    grounded_notes.append(
                        "Datasets: " + "; ".join(
                            f"{d.get('dataset_id')} ({d.get('source', 'Kaggle')}, {d.get('size_mb')}MB, usability={d.get('usability_score')})"
                            for d in found_datasets[:4]
                        )
                    )
                if target_ds:
                    grounded_notes.append(f"HITL Pipeline authorization proposed for dataset: {target_ds}")
                llm_messages = [{"role": "system", "content": "\n".join(grounded_notes)}] + llm_messages

            streamed_chunks: List[str] = []
            llm_meta: Optional[Dict[str, Any]] = None
            try:
                async for ev in adapter.generate_stream(messages=llm_messages, tools_manifest=AMRA_TOOLS_DECLARATIONS):
                    if ev.get("type") == "delta" and ev.get("content"):
                        chunk = ev["content"]
                        streamed_chunks.append(chunk)
                        yield f"data: {TextDeltaEvent(content=chunk).model_dump_json()}\n\n"
                    elif ev.get("type") == "meta":
                        llm_meta = ev
            except Exception:
                # Seamless auto-failover from Gemini -> Groq so real end users never see API errors
                failover_ok = False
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
                            streamed_chunks.clear()
                            async for ev in groq_adapter.generate_stream(messages=llm_messages, tools_manifest=AMRA_TOOLS_DECLARATIONS):
                                if ev.get("type") == "delta" and ev.get("content"):
                                    chunk = ev["content"]
                                    streamed_chunks.append(chunk)
                                    yield f"data: {TextDeltaEvent(content=chunk).model_dump_json()}\n\n"
                                elif ev.get("type") == "meta":
                                    llm_meta = ev
                            if streamed_chunks or (llm_meta and llm_meta.get("text")):
                                failover_ok = True
                        except Exception:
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
                    llm_meta = {
                        "provider": effective_prov,
                        "model": "assistant",
                        "prompt_tokens": 0,
                        "completion_tokens": len(friendly_text) // 4,
                        "cost_usd": 0.00,
                        "text": friendly_text,
                    }

            assistant_text = "".join(streamed_chunks).strip()
            if not assistant_text:
                if llm_meta and llm_meta.get("text"):
                    assistant_text = llm_meta["text"]
                elif found_papers or found_datasets:
                    sources_p = sorted(list({p.get("source", "arXiv") for p in found_papers}))
                    sources_d = sorted(list({d.get("source", "Kaggle") for d in found_datasets}))
                    p_text = f"{len(found_papers)} academic papers ({', '.join(sources_p)})" if found_papers else ""
                    d_text = f"{len(found_datasets)} datasets ({', '.join(sources_d)})" if found_datasets else ""
                    summary_parts = [p for p in [p_text, d_text] if p]
                    assistant_text = f"I discovered and verified {' and '.join(summary_parts)} matching your research hypothesis."
                else:
                    assistant_text = "AMRA completed analysis."
                yield f"data: {TextDeltaEvent(content=assistant_text).model_dump_json()}\n\n"

            llm_result = llm_meta or {
                "provider": provider_override or settings.MODEL_PROVIDER,
                "model": getattr(adapter, "model_name", "unknown"),
                "prompt_tokens": 0,
                "completion_tokens": len(assistant_text) // 4,
            }

            # 6. Yield Cost Audit Event ($0.00 proof)
            yield f"data: {CostAuditEvent(provider=llm_result['provider'], model=llm_result['model'], prompt_tokens=llm_result['prompt_tokens'], completion_tokens=llm_result['completion_tokens']).model_dump_json()}\n\n"

            # 7. Record Assistant Response in Memory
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
                    "costAudit": {
                        "provider": llm_result["provider"],
                        "model": llm_result["model"],
                        "prompt_tokens": llm_result["prompt_tokens"],
                        "completion_tokens": llm_result["completion_tokens"],
                    },
                },
            )

            # 8. Complete Event
            yield f"data: {CompleteEvent(session_id=session_id).model_dump_json()}\n\n"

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

            # Run cleaning pipeline in isolated OS subprocess guarded by global semaphore & 60s killswitch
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
                            timeout_seconds=60.0,
                        ),
                        timeout=60.0,
                    )
            except asyncio.TimeoutError:
                amra_db.update_pipeline_job(job_id=job_id, status="timeout", error_message="Exceeded 60s execution limit")
                yield f"data: {ErrorEvent(error_message=f'Execution watchdog triggered: data pipeline for {dataset_id} exceeded 60s timeout limit.').model_dump_json()}\n\n"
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

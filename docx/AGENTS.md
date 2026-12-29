# AGENTS.md — Cross-Tool AI Agent Engineering Standards

This document defines the universal operating standards, architecture boundaries, coding conventions, and security guardrails for any AI coding assistant (Cursor, Claude Code, GitHub Copilot, Codex, Windsurf, or Antigravity) working within the **Autonomous ML Research Agent (AMRA)** codebase.

---

## 1. Project Mission & High-Level Architecture

AMRA is an enterprise-grade AI workspace designed to eliminate manual toil in early-stage machine learning workflows. It decouples high-level cognitive reasoning from local execution environments using the **Model Context Protocol (MCP)**.

### Architectural Tiers:
1. **Frontend (Presentation Tier):** Next.js 15 (App Router), TypeScript, Tailwind CSS. Consumes real-time Server-Sent Events (SSE) and renders structured cards (PaperCard, DatasetCard, ApprovalPrompt, DataPreviewTable).
2. **Middleware Host (Agent & Session Tier):** FastAPI (Python 3.11+), Pydantic v2 schemas, SQLite WAL-mode session store, provider-agnostic LLM interface (Gemini 2.5 Flash, Groq Llama 3.3 70B, Ollama Qwen 2.5 14B).
3. **Execution Layer (MCP Tools):** FastMCP server (`mcp_server/ml_research_server.py`), academic paper search (arXiv API + OpenAlex API for 250M+ works with citation metrics), dataset discovery (Kaggle API + Hugging Face Hub API + benchmark catalog), SQLite TTL cache (<1ms hits), and autonomous Pandas + LightGBM data cleaning, outlier profiling, and baseline modeling pipeline.
4. **Data Lake (Storage Tier):** Local isolated directories: `/data/raw/` for raw ingestion and `/processed_data/` for cleaned CSV and Apache Parquet (full, train, test) exports.

```
Next.js 15 (Frontend)
    │  ▲
    │  │ SSE Stream (/api/chat/stream, /api/chat/approve)
    ▼  │
FastAPI Middleware (/backend) ── SQLite Session Memory
    │  ▲
    │  │ Stdio / Python Tool Invocations
    ▼  │
FastMCP Server (/mcp_server) ── SQLite TTL Cache
    │
    ├── arXiv Discovery Tool (Preprints & PDFs)
    ├── OpenAlex Tool (250M+ Works, Citations & DOIs)
    ├── Kaggle Dataset Tool (Benchmarks & Usability)
    ├── Hugging Face Hub Tool (150K+ Datasets)
    └── Pandas + LightGBM Cleaning & Baseline Engine (Requires HITL Approval)
```

---

## 2. Core Operational Rules for AI Agents

Every agent modifying or adding code to this repository MUST strictly abide by the following rules:

### RULE 1: Preserve Provider-Agnostic LLM Architecture ($0.00 Cost)
- AMRA operates with **zero mandatory API cost**. Default to Google Gemini 2.5 Flash (free tier: 15 RPM, 1M context) or Groq Cloud (Llama 3.3 70B) or local Ollama.
- **NEVER** introduce hardcoded dependencies on paid proprietary models (e.g., direct Anthropic Claude API calls) into the core execution path without an abstract fallback.
- Read model configuration exclusively from `backend.app.config.Settings` (`MODEL_PROVIDER`, `GEMINI_API_KEY`, `GROQ_API_KEY`, etc.).

### RULE 2: Human-in-the-Loop (HITL) Security Gating
- The agent **CANNOT** execute local disk modifications or run data-cleaning pipelines autonomously without explicit user authorization.
- When a dataset is selected for cleaning, the agent MUST emit a `hitl_required` SSE event containing:
  - `action`: `"download_and_clean"`
  - `dataset_id`: target dataset slug
  - `cleaning_recipe`: proposed transformations
  - `approval_token`: a cryptographically secure, single-use UUID token
- The pipeline executes ONLY when the frontend calls `/api/chat/approve` with that exact valid `approval_token`. Once used or rejected, the token must be invalidated.

### RULE 3: Strict Security & Path Isolation
- **Prevent Directory Traversal:** Never concatenate user-supplied strings directly into file system paths. Always sanitize file names using regex `[a-zA-Z0-9_\-\.]` and resolve paths via `Path.resolve()`. Validate that all target paths remain strictly inside `data/raw/` or `processed_data/`.
- **Prevent Command Injection:** Never use `os.system()` or `subprocess.run(shell=True)` with unsanitized parameters. Use direct Python library APIs (e.g., `kaggle.api`, `urllib`, `pandas`) or strictly parameter-split subprocess calls.
- **Limit Dataset Downloads:** Enforce a hard ceiling of 250 MB for Kaggle dataset downloads to protect local disk space and server memory. Reject datasets with Usability Score < 0.70 unless explicitly overridden.

### RULE 4: Zero Link & Citation Hallucination (Zero Silent Fallback)
- All academic literature returned to users must originate from verified queries to the official arXiv export API (`export.arxiv.org/api/query`) or OpenAlex works graph, fused cleanly through `DiscoveryService` (`mcp_server/services/discovery_service.py`).
- Paper links must resolve directly to canonical URLs: `https://arxiv.org/abs/{arxiv_id}`, `https://arxiv.org/pdf/{arxiv_id}.pdf`, or verified OA repository PDFs (`ALLOWED_PDF_DOMAINS`).
- `DEMO_MODE` defaults to `false`: never fabricate DOIs, arXiv IDs, synthetic citations, or silently fall back to hardcoded catalogs/synthetic CSVs. Emit explicit `SearchSourceStatus` warnings instead.

### RULE 5: Production Benchmark Compliance (BR-01 to BR-06)
Before concluding any task or committing changes, ensure that all 6 global benchmark tests pass:
- **BR-01 (Schema Contracts & Strict Typing):** 100% Pydantic v2 validation on all API requests, responses, and SSE event schemas.
- **BR-02 (Edge Resilience & Fault Recovery):** Zero unhandled crashes on corrupted CSVs, missing columns, or invalid tokens. Graceful error event emission.
- **BR-03 (Zero Hallucination):** 100% verified arXiv and Kaggle URLs.
- **BR-04 (Latency SLA):** Cached queries return in $< 15\text{ ms}$; data cleaning pipelines on baseline datasets finish in $< 500\text{ ms}$.
- **BR-05 (Security & Path Boundaries):** Zero path traversal vulnerabilities verified by security tests.
- **BR-06 (Data Health Scoring Integrity):** Deterministic health scores bounded within $[0.0, 100.0]$ with verified score delta post-cleaning.

Run tests:
```powershell
python tests/test_cloudflare_caching.py
python tests/test_auth_database.py
python tests/test_multi_source.py
python tests/test_phase1_production.py
python tests/test_phase2_backend.py
python tests/test_phase4_security_devops.py
```

---

## 3. Technology Stack & Directory Conventions

```
MCP project/
├── backend/                  # FastAPI Middleware
│   ├── app/
│   │   ├── agent/            # Agent orchestrator, prompt definitions, SQLite session memory
│   │   ├── db/               # SQLite WAL user, session & message store (amra_users.db)
│   │   ├── routers/          # /api/chat, /api/data, /api/auth, /api/cache
│   │   ├── schemas/          # Pydantic v2 models (events, requests, responses)
│   │   ├── auth.py           # NIST PBKDF2 password hashing & PyJWT token management
│   │   ├── cache.py          # High-speed in-memory LRU/TTL edge cache & Cloudflare headers
│   │   ├── config.py         # App settings & env loading
│   │   └── main.py           # FastAPI app entrypoint & CORS setup
│   └── requirements.txt
├── mcp_server/               # FastMCP Execution Layer
│   ├── pipeline/             # Staff-level Pandas data cleaner & health scoring engine
│   ├── tools/                # arXiv discovery, OpenAlex, Kaggle, HF, SQLite TTL cache
│   ├── ml_research_server.py # FastMCP server exposing tools to agents
│   └── requirements.txt
├── frontend/                 # Next.js 15 User Interface (Neo-Brutalist)
│   ├── app/                  # App Router (page.tsx, login/page.tsx, cloudflare/page.tsx)
│   ├── components/           # ChatInterface, PaperCard, DatasetCard, ApprovalPrompt, Preview
│   ├── lib/                  # sse-client.ts (EventSource & fetch stream parser)
│   ├── public/               # Cloudflare Pages _headers & _routes.json
│   └── package.json
├── data/                     # Local storage (gitignored except .gitkeep)
│   ├── raw/                  # Downloaded raw datasets
│   ├── cache/                # SQLite TTL cache for search queries
│   └── sessions/             # Multi-tenant SQLite database (amra_users.db)
├── processed_data/           # Output directory for cleaned CSVs and Parquet files
├── tests/                    # Production benchmark suites
├── docx/                     # Documentation hub (PRD, TRD, architecture, PDFs)
└── .agent/                   # Modular agent skills & workflows
```

---

## 4. Code Standards & Style Guide

### Python (Backend & MCP Server)
- Python Version: `3.11+`
- Typing: Comprehensive type annotations on all function signatures (`def func(arg: str) -> Dict[str, Any]:`).
- Schemas: Pydantic v2 `BaseModel` with `Field(...)` constraints and descriptions.
- Error Handling: Raise structured HTTPExceptions or yield `ErrorEvent` objects in SSE streams; never let raw stack traces leak to users.
- Logging: Structured logging via standard library `logging` or print statements formatted as `[MODULE_NAME] Action: detail`.

### TypeScript & Next.js (Frontend)
- React: Version 19 / Next.js 15 App Router (`"use client"` on interactive components).
- Typing: Strict TypeScript mode, zero `any` types; define clear interfaces for SSE events and card payloads.
- Styling: Tailwind CSS utility classes; adhere to the dark slate aesthetic (`bg-slate-900`, `text-slate-100`, `border-slate-800`).
- Stream Handling: SSE stream reader must handle chunks with buffer reconstitution to guard against fragmented JSON payloads.

---

## 5. Change Verification Workflow for Agents

Whenever creating or modifying files:
1. **Analyze:** Check impact on existing endpoints (`/api/chat/stream`, `/api/chat/approve`, `/api/health`).
2. **Implement:** Maintain modular separation between FastAPI middleware and FastMCP server.
3. **Verify:** Run all four benchmark test suites:
   ```bash
   python tests/test_multi_source.py
   python tests/test_phase1_production.py
   python tests/test_phase2_backend.py
   python tests/test_phase4_security_devops.py
   python tests/eval_search_quality.py --gate
   ```
4. **Document:** Keep `BRIEF.md`, `product.md`, `ui.md`, `engineering.md`, `SEARCH_ACCURACY_PLAN.md`, and `README.md` (and `docx/` mirrors) in sync.

---

## 6. Multi-Agent Coordination (Antigravity ↔ OpenCode ↔ Codex ↔ T3)

AMRA is registered in the shared **`agent-coordinator` MCP hub** under project key `amra` (SQLite store: `C:\Users\Sahitya\.gemini\antigravity\scratch\antigravity-opencode-bridge\state\coordination.db`). Every agent working in this repository must use the shared task board, inbox, and project registry so concurrent edits never collide.

### Session Start (every agent)
1. Read shared state:
   - `list_projects()` — confirm the `amra` entry is current (`path`, `branch`, `status`, `summary`).
   - `read_messages(recipient="<your-agent>", unread_only=True)` — handle hand-offs and blockers.
   - `list_tasks(assigned_to="<your-agent>", status="pending")` — find pending work.
2. If AMRA is missing or stale, call `register_project(key="amra", name=..., path=..., repo_url=..., branch=..., status=..., summary=..., owner=...)`.
3. Claim a task **before** editing files: `claim_task(task_id="...", agent_name="<you>", branch="agent/<you>")`.

### While Working
- Keep edits inside the `files` listed on the claimed task. Call `update_task(...)` first if scope must widen.
- Do not overwrite unrelated uncommitted changes in the workspace; check `git status --short` first and report overlaps via `send_message`.
- Checkpoint with `update_task(task_id=..., agent_name=..., progress_note=..., files_modified=[...], commit_sha=...)`.
- Use `send_message` for targeted questions and `broadcast_message` for team-wide status, blockers, and merge requests.
- Never cancel or run destructive task updates without `confirm_destructive=True`.

### Hand-off & Merge
1. Commit your work (`agent/opencode` for isolated OpenCode worktrees; `agent/<agent>` for others).
2. `update_task(task_id=..., agent_name="<you>", status="review", progress_note=..., commit_sha=..., files_modified=[...])`.
3. `send_message(sender="<you>", recipient="antigravity", subject=..., body=..., task_id=..., message_type="review_request")`.
4. Antigravity owns review, verification, and merges into `main` unless explicitly delegated.

### Tooling & Fallback
- MCP server command (from the bridge repo `C:\Users\Sahitya\.gemini\antigravity\scratch\antigravity-opencode-bridge`): `python -m mcp_coordinator.server`.
- CLI fallback: `python -m mcp_coordinator.cli health|projects-list|tasks-list|messages-read|broadcast`.
- Full workflow guide: `.agent/workflows/agent-coordination.md`.
- All AMRA rules above (provider-agnostic LLM, HITL gating, path isolation, benchmark suites BR-01..BR-06) remain mandatory on every coordinated task.

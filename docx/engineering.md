# engineering.md — Technical Architecture, Implementation & Testing Plan

> **Project:** Autonomous ML Research Agent (AMRA)  
> **Version:** 2.0.0  
> **Architecture:** Decoupled 3-Tier Model Context Protocol (MCP)  
> **Target Cost:** $0.00 / month (Free Tier Compliant)  

---

## 1. System Architecture Deep Dive

AMRA employs a decoupled, asynchronous, 3-tier architecture with real-time Server-Sent Events (SSE) streaming and Human-in-the-Loop (HITL) gatekeeping.

```mermaid
flowchart TD
    subgraph Client ["Frontend: Next.js 15 (App Router)"]
        UI["Chat Interface & Markdown Renderer"]
        Cards["Action Cards (HITL Approval / Dataset Preview)"]
        SSEListener["SSE Stream Listener (sse-client.ts)"]
    end

    subgraph Backend ["Middleware: FastAPI (Python 3.11+)"]
        Router["FastAPI SSE Endpoints (/api/chat)"]
        AgentEngine["Agent Orchestrator Loop"]
        ModelSwitch["Provider-Agnostic LLM Adapter"]
        SessionMgr[("SQLite Session Store (WAL Mode)")]
    end

    subgraph LLMProviders ["Sustainable LLM Options (Free Tier)"]
        Gemini["Google Gemini 2.5 Flash (Default Cloud - 1M Context)"]
        Groq["Groq Cloud - Llama 3.3 70B (300 tok/sec)"]
        Ollama["Ollama - Qwen 2.5 14B (100% Offline Local)"]
    end

    subgraph ExecutionLayer ["Execution Layer: FastMCP"]
        FastMCPServer["FastMCP Tool Server (ml_research_server.py)"]
        ArxivTool["arXiv API Tool (Preprints & PDFs)"]
        OpenAlexTool["OpenAlex Tool (250M+ Works & Citations)"]
        KaggleTool["Kaggle REST API Tool + Benchmark Catalog"]
        HFTool["Hugging Face Hub API Tool (150K+ Datasets)"]
        Cache[("SQLite TTL Cache (<1ms hits)")]
        PipelineTool["Pandas Cleaning & Profiling Engine"]
    end

    subgraph Storage ["Local Workspace & Data Lake"]
        RawData["/data/raw/ (Raw Ingestion)"]
        CleanData["/processed_data/ (CSV + Apache Parquet)"]
    end

    UI -->|1. Prompt| Router
    Router --> AgentEngine
    AgentEngine <--> ModelSwitch
    ModelSwitch <--> Gemini
    ModelSwitch <--> Groq
    ModelSwitch <--> Ollama
    AgentEngine -->|2. Tool Invocation| FastMCPServer
    FastMCPServer <--> Cache
    FastMCPServer --> ArxivTool
    FastMCPServer --> KaggleTool
    FastMCPServer -->|Requires HITL Token| PipelineTool
    PipelineTool --> RawData
    PipelineTool --> CleanData
    AgentEngine -->|3. Streaming SSE Events| SSEListener
    SSEListener --> UI
```

---

## 2. Technology Stack Matrix

| Layer | Component | Version | Rationale & Selection Criteria |
| :--- | :--- | :--- | :--- |
| **Frontend** | Next.js | 15.0+ | Modern App Router, optimized SSR, fast client streaming. |
| **Frontend** | React / TypeScript | 19 / 5.x | Strict type safety, clean component hierarchy. |
| **Frontend** | Tailwind CSS | 3.4+ | Rapid utility styling, high-contrast dark theme. |
| **Middleware** | FastAPI | 0.115+ | High-throughput asynchronous Python ASGI server. |
| **Middleware** | Pydantic | 2.9+ | High-performance schema validation (BR-01 compliance). |
| **Agent / Memory** | SQLite3 (WAL Mode) | 3.x | Zero-latency, serverless persistence for session history. |
| **Tool Protocol** | FastMCP | 0.1+ | Official Model Context Protocol implementation for tools. |
| **Data Engine** | Pandas / NumPy | 2.x / 1.26+ | Fast tabular vectorized transformations. |
| **Storage Format**| PyArrow | 17.0+ | Apache Parquet columnar storage with snappy compression. |
| **Containerization**| Docker & Compose | 24+ | Reproducible multi-service deployment. |

---

## 3. FastMCP Tool Interface Contracts

The FastMCP server (`mcp_server/ml_research_server.py`) defines strictly typed tool contracts:

### 3.1 `search_academic_papers`
```python
def search_academic_papers(
    query: str,
    max_results: int = 5,
    sort_by: Literal["relevance", "lastUpdatedDate", "submittedDate"] = "relevance",
    use_cache: bool = True,
) -> str:
    """Searches arXiv for academic literature matching the given topic with TTL caching.
    Returns: JSON string with title, authors, summary, published date, pdf_url.
    """
```

### 3.2 `find_kaggle_datasets`
```python
def find_kaggle_datasets(
    query: str,
    max_results: int = 5,
    min_usability_score: float = 0.70,
    max_size_mb: int = 250,
    use_cache: bool = True,
) -> str:
    """Discovers public Kaggle datasets matching research keywords with TTL caching.
    Enforces >0.70 usability and <250MB size ceiling.
    """
```

### 3.3 `trigger_data_pipeline` (HITL Gated with Custom Recipe)
```python
def trigger_data_pipeline(
    dataset_id: str,
    handle_missing: Literal["drop", "median_impute", "mean_impute", "mode_impute"] = "median_impute",
    drop_duplicates: bool = True,
    normalize_headers: bool = True,
    cap_outliers: bool = True,
    test_size: float = 0.2,
    target_column: Optional[str] = None,
) -> str:
    """Executes the data cleaning and profiling pipeline after validating the HITL token.
    Supports researcher-calibrated train/test split partitions, custom imputation,
    outlier capping toggles, and target feature overrides.
    Generates cleaned CSV, Apache Parquet, and Data Health Scores.
    """
```

### 3.4 Data Artifacts & Ingestion Endpoints (`backend/app/routers/data.py`)
- `POST /api/data/upload`: Accepts multipart CSV uploads up to 250 MB ceiling, performs regex filename sanitization, enforces directory sandboxing inside `data/raw/`, and returns instant Pandas schema profiling preview.
- `GET /api/data/processed`: Discovers all generated CSV and Parquet partitions with byte size and modification timestamps.
- `GET /api/data/download/{filename}`: Hardened file delivery endpoint with strict path resolution checks and regex defense against directory traversal.

### 3.5 Session Management Endpoints (`backend/app/routers/chat.py`)
- `GET /api/chat/sessions`: Queries SQLite WAL-mode memory database (`SELECT session_id, message_count, last_updated, title ...`), delivering sub-millisecond thread listings for the frontend drawer.
- `POST /api/chat/approve`: Authorizes dataset cleaning using single-use cryptographic approval tokens with optional `custom_recipe` payload overrides.

---

## 4. Tabular Cleaning & Data Health Math Engine

The cleaning engine (`mcp_server/pipeline/clean_data.py`) provides Staff-level automated data engineering:

### 4.1 Data Health Score Mathematical Formula
The Data Health Score $H \in [0.0, 100.0]$ is deterministic and penalizes data quality flaws:

$$H = \max\left(0.0, \, 100.0 - \left(P_{\text{missing}} + P_{\text{duplicates}} + P_{\text{outliers}}\right)\right)$$

Where:
- **Missingness Penalty:**
  $$P_{\text{missing}} = \left(\frac{\text{Total Missing Cells}}{\text{Total Cells}}\right) \times 50.0$$
- **Duplicate Penalty:**
  $$P_{\text{duplicates}} = \left(\frac{\text{Duplicate Rows}}{\text{Total Rows}}\right) \times 30.0$$
- **Outlier Penalty (Interquartile Range):**
  $$P_{\text{outliers}} = \min\left(20.0, \, \left(\frac{\text{Outlier Data Points}}{\text{Numeric Cells}}\right) \times 20.0\right)$$

### 4.2 Cleaning Steps Executed:
1. **Header Sanitization:** Dirty headers $\to$ lowercase `snake_case` using regex `[^\w\s-]`.
2. **Extreme Row Drop:** Rows where missingness $> 60\%$ are removed.
3. **Median Imputation:** Continuous numeric columns filled with column median.
4. **Mode Imputation:** Categorical columns filled with column mode.
5. **Deduplication:** Repeated rows identified via `df.drop_duplicates()` and removed.
6. **Dual Export:** Writes `{filename}_cleaned.csv` and `{filename}_cleaned.parquet`.

---

## 5. Security & Threat Modeling

1. **Authentication & Multi-Tenant User Database Tier:**
   - Dedicated multi-tenant SQLite database (`data/sessions/amra_users.db`) running with `PRAGMA journal_mode=WAL;` and `PRAGMA foreign_keys=ON;`.
   - Structured relational schema: `users`, `sessions`, and `messages` tables with indexed lookups on `email`, `user_id`, `session_id`, and `provider`.
   - **NIST-Compliant PBKDF2 Hashing:** Uses `hashlib.pbkdf2_hmac("sha256", password, salt, 100_000)` with 16-byte cryptographic salts and `secrets.compare_digest` constant-time verification.
   - **PyJWT Token Architecture:** Access tokens signed via HS256 with 7-day expiration, carrying `sub` (user_id), `email`, and `role`.
   - **Multi-Provider OAuth 2.0:** Live authorization code exchange for **Google (Gmail)**, **GitHub**, and **Microsoft (Outlook)**, alongside a zero-friction developer sandbox fallback for instant 1-click local testing.
   - **Multi-Tenant History Isolation:** Strictly prevents Insecure Direct Object References (IDOR). All conversation threads and messages are scoped to the authenticated `user_id`.
   - Backward-compatible access: accepts Developer API key (`settings.API_AUTH_KEY`) for automated benchmarks and developer CLI tooling.
2. **Path Traversal Mitigation (BR-05):**
   - File paths are normalized and resolved with `Path.resolve()`.
   - The resolved path is checked against permissible directories (`DATA_RAW_DIR` and `DATA_PROCESSED_DIR`).
   - Strict regex matching (`^[a-zA-Z0-9_\-]+\.(csv|parquet)$`) is enforced on `/api/data/download/{filename}`, blocking directory separators, parent traversal (`..`), URL encoding (`%2e%2e%2f`), and disallowed file extensions (`.py`, `.env`, `.sh`, `.exe`).
   - Any attempt to escape via `../../` throws a `ValueError` or HTTP 400/404.
3. **Command Injection & DoS Upload Mitigation:**
   - Raw shell executions (`shell=True`) are banned. All external tool calls use dedicated Python APIs.
   - Large file uploads stream in 1 MB chunks with active running byte counters; uploads exceeding 250 MB are immediately truncated and deleted without RAM exhaustion.
   - Upload collisions are mitigated by appending short cryptographic hex tokens to duplicate file stems.
4. **CSV & Spreadsheet Formula Injection Protection:**
   - Exported CSVs undergo cell sanitization prepending `'` (single apostrophe) to strings starting with formula characters (`=`, `+`, `-`, `@`, `\t`, `\r`) to thwart Dynamic Data Exchange (DDE) exploits.
5. **Execution Watchdog & Killswitch:**
   - Subprocess and data cleaning executions are wrapped in `asyncio.wait_for(..., timeout=60.0)`.
   - Malformed data or hanging scripts are automatically killed at 60 seconds, preventing thread pool exhaustion and emitting an `ErrorEvent`.
6. **HITL Cryptographic Authorization & Rejection:**
   - Tokens are 32-character hex UUIDs (`hitl_tok_...`) bound to the requesting `session_id` with a strict 10-minute TTL.
   - Expired or session-mismatched tokens are rejected.
   - Explicit user rejection (`action="reject"`) purges the token and terminates cleanly without disk writes.
7. **Secrets & Communications Hardening:**
   - Gemini API keys are transmitted via the official `x-goog-api-key` header rather than plaintext URL query parameters.
   - ArXiv fallback queries use encrypted `https://export.arxiv.org/api/query`.
   - Frontend components enforce protocol validation (`http://` or `https://`) on all external links, preventing `javascript:` injection.

---

## 6. Comprehensive Testing & Production Benchmark Plan

AMRA enforces **6 Global Benchmark Rules (BR-01 through BR-06)** verified by 4 automated test suites.

### Benchmark Verification Matrix

| Rule | Name | Target Metric | Verification Method |
| :--- | :--- | :--- | :--- |
| **BR-01** | **Schema Contracts & Typing** | 100% Pydantic v2 validation | `tests/test_phase1_production.py::test_br01_schema_contract` |
| **BR-02** | **Edge Resilience & Fault Recovery** | Zero unhandled exceptions on dirty data | `tests/test_phase1_production.py::test_br02_edge_resilience` |
| **BR-03** | **Zero Link Hallucination** | 100% verified arXiv & OpenAlex URLs | `tests/test_phase1_production.py::test_br03_zero_hallucination` |
| **BR-04** | **Latency SLA** | Cache hit $< 15\text{ ms}$; Cleaning $< 500\text{ ms}$ | `tests/test_phase1_production.py::test_br04_latency_sla` |
| **BR-05** | **Security & Path Isolation** | 0 command injections; 0 path traversals | `tests/test_phase4_security_devops.py::test_advanced_path_traversal_fuzzing` |
| **BR-06** | **Data Health Scoring Math** | Deterministic 0.0 to 100.0 score | `tests/test_phase1_production.py::test_br06_data_health_math` |

### Running the Complete Benchmark Suite:
```powershell
# 0. Production Readiness, Zero-Burst Worker & Tenant Isolation Suite
python tests/test_production_readiness.py

# 1. Cloudflare DNS (1.1.1.1 DoH) & Anycast Zone Management Suite
python tests/test_cloudflare_dns.py

# 2. Cloudflare Edge Caching & Multi-Tier Load Burst Suite
python tests/test_cloudflare_caching.py

# 3. Multi-Tenant User Database, PBKDF2 & OAuth Suite
python tests/test_auth_database.py

# 4. Multi-Source Literature (arXiv + OpenAlex) & Datasets (Kaggle + HF)
python tests/test_multi_source.py

# 5. Phase 1: MCP Server, Cleaning Engine, Caching & Security Suite
python tests/test_phase1_production.py

# 6. Phase 2: FastAPI Middleware, SSE Streaming & HITL Router Suite
python tests/test_phase2_backend.py

# 7. Phase 4: DevSecOps, Path Fuzzing, Offline Mode & Watchdog Suite
python tests/test_phase4_security_devops.py
```

---

## 7. CI/CD & Deployment Strategy

### Production Deployment (Docker Compose + HTTPS Reverse Proxy — Recommended)
- **Build context hygiene:** `.dockerignore` excludes `.env*`, `frontend/node_modules`, `frontend/.next`, `data/`, `processed_data/`, `.git`, caches, and local DB files so secrets and host artifacts never enter images.
- **Frontend build:** `Dockerfile.frontend` runs `npm ci` and bakes `API_PROXY_TARGET` (default `http://backend:8000`) at build time; `NEXT_PUBLIC_API_URL` is passed as a build arg. Leave it empty for same-origin `/api/*` proxying behind Compose, or set it to the public API origin.
- **Compose stack (`docker-compose.yml`):** `redis` (internal network only, healthchecked), `backend` (healthchecked), `pipeline-worker`, and `frontend` (healthchecked). Production settings from `.env` / `.env.production` are forwarded explicitly to the relevant services.
- **Production overlay (`docker-compose.prod.yml` + `deploy/Caddyfile`):** Adds a `caddy:2-alpine` TLS edge on ports `80/443` (automatic HTTPS via `AMRA_SITE_ADDRESS`; Caddy internal CA for `localhost`). Routes `/api/*` directly to `backend:8000` for clean SSE streaming and sends all other paths to `frontend:3000`. Uses `!override` to bind backend/frontend ports to `127.0.0.1` only, preventing remote TLS bypass. Launch with `docker compose --env-file .env.production -f docker-compose.yml -f docker-compose.prod.yml up -d --build`. `.env.production` is gitignored.
- **Stateful volumes:** SQLite WAL databases are stored on named Linux volumes (`amra_sessions` for user/session data and `amra_cache` for the query cache), not host bind mounts, to preserve SQLite locking and avoid corruption on Windows/OneDrive filesystems. Datasets (`./data/raw`) and exports (`./processed_data`) remain host bind mounts.
- **CORS & browser security headers:** In production `get_cors_origins()` returns only `APP_BASE_URL` + `CORS_ALLOWED_ORIGINS` (localhost defaults excluded) and the permissive LAN/Pages `allow_origin_regex` is disabled. The backend adds `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, `Permissions-Policy`, and HSTS on HTTPS production requests; Caddy sets the same headers at the edge. The production browser build uses relative same-origin `/api/*` URLs when `NEXT_PUBLIC_API_URL` is empty (no hardcoded `http://127.0.0.1:8000`, no mixed content).
- **Fail-fast config:** `validate_production_security()` rejects production startup with default or template placeholder secrets (`REPLACE_WITH_*`, `your_*`, etc.), `ALLOW_DEV_OAUTH=true`, `AUTH_ENABLED=false`, `DEMO_MODE=true`, or wildcard `*` CORS origins. It runs in both the FastAPI lifespan and the ARQ worker `on_startup` hook.
- **TLS & network:** Use the production overlay's Caddy edge (or Nginx/Cloudflare Tunnel) in front of frontend (`3000`) and backend (`8000`); do not publish Redis (`6379`) on the host. Set real OAuth client IDs/secrets or rely on email/password auth; dev-mock OAuth endpoints are disabled when `ALLOW_DEV_OAUTH=false`.
- **Smoke checks:** `/api/health`, `/api/health/ready`, login, one literature/dataset search, and one HITL approval pipeline. Verify `curl -k https://localhost/api/health` and `https://localhost/` for the local TLS overlay.
- **Backups & restore (`scripts/amra_backup.py`):** Online backup uses `sqlite3.Connection.backup` inside the running backend container (WAL-safe), archives `amra_users.db` + `processed_data/` + `data/raw/` with `manifest.json` into gitignored `backups/`, verifies `PRAGMA integrity_check`, and rotates archives (`--keep`, default 7). `restore` re-verifies the zip, stops backend/worker, replaces the volume DB (clearing `-wal`/`-shm`), overwrites data files present in the archive, and restarts the stack. Backups exclude `.env.production` secrets; store separately. Offline guard tests live in `tests/test_backup_tool.py`; live backup + restore drill verified on the production overlay.
- **Scheduled backups:** Windows Task Scheduler installer `scripts/amra_backup_schedule.ps1` (`-Action install|status|run|uninstall`, default daily 02:00, `-Keep 7`, log `backups/scheduled_backup.log`) resolves Docker/Python and runs `scripts/amra_backup.py backup --keep N`; Linux/macOS cron sample in `scripts/amra_backup_cron.example`. CI runs `tests/test_backup_tool.py` alongside the offline discovery suite.
- **Own-domain/OAuth cutover:** point DNS at the server, set `AMRA_SITE_ADDRESS`/`APP_BASE_URL`/`BACKEND_BASE_URL`/`CORS_ALLOWED_ORIGINS` to `https://app.yourdomain.com`, restart with the production overlay (Caddy auto-TLS), and optionally add real OAuth client IDs/secrets with callbacks at `https://app.yourdomain.com/api/auth/oauth/callback/{provider}`.
- **BYOK / zero-cost LLM mode:** Server `GEMINI_API_KEY` and `GROQ_API_KEY` may be left blank; `/api/auth/credentials` stores per-user Fernet-encrypted keys (`gemini`, `groq`, optional `kaggle_username`, `kaggle_key`, `hf_token`) derived from `JWT_SECRET_KEY`. `ChatInterface` exposes a Gemini/Groq provider selector and auto-selects the user's saved provider; `AgentOrchestrator` uses the selected provider's user key, falls back to the user's other saved provider key if the selected one is missing, and emits explicit "add your API key in Settings" guidance instead of `MockLLMAdapter` when no key exists (mock/unknown providers are rejected in production). Preserve `JWT_SECRET_KEY` across backups/restores so stored BYOK credentials remain decryptable.
- **No-domain deployments:** Set `AMRA_SITE_ADDRESS` to the public IP or a free `sslip.io` hostname and `APP_BASE_URL`/`BACKEND_BASE_URL`/`CORS_ALLOWED_ORIGINS` to `https://<host>` (`NEXT_PUBLIC_API_URL` empty). Direct-IP HTTPS uses Caddy internal CA (one-time browser warning); `sslip.io` can receive a trusted Let's Encrypt certificate when 80/443 are reachable; Cloudflare Tunnel is an alternative with no inbound ports.
- **Oracle Always Free deployment automation:** `scripts/amra_deploy_env.py` generates a validated `.env.production` from `.env.production.example` (normalizes IPv4 to `<ip-dashes>.sslip.io`, enforces production flags, generates strong secrets, supports `--mode byok|shared`, preserves existing secrets/shared key on `--force`, refuses to overwrite the template, writes mode `600`). `deploy/bootstrap_amra_vm.sh` bootstraps Ubuntu 22.04/24.04 (Docker + Compose, swap on low-memory VMs, UFW 22/80/443, env generation, production overlay build/start, `/etc/cron.d/amra-backup` daily 02:00 + logrotate, health checks, initial verified backup). Full runbook and resume/ops checklist: `ORACLE_DEPLOYMENT.md` (mirror `docx/ORACLE_DEPLOYMENT.md`). Tests: `tests/test_deploy_env_generator.py` plus `bash -n` in CI.

### Cloudflare Pages / Edge Note
- Direct Cloudflare Pages deployment of this Next.js app is **not supported as-is** (Next.js server rewrites and the FastAPI backend are required).
- `public/_headers`, `public/_routes.json`, and `wrangler.toml` remain for Cloudflare CDN/DNS/edge caching when Cloudflare fronts the Docker deployment.
- For native Pages/Workers deployment, add an OpenNext or `@cloudflare/next-on-pages` adapter and route `/api/*` to a separately hosted FastAPI backend.

### GitHub Actions CI Workflow (`.github/workflows/ci.yml`):
- Triggers on every push and pull request to `main`.
- Sets up Python 3.11, installs dependencies, and runs `pytest tests/`.
- Builds Next.js frontend to verify TypeScript compilation and zero lint regressions.
- Enforces the offline discovery evaluation gate (`python tests/eval_search_quality.py --gate`) against `tests/fixtures/discovery/baseline_metrics.json` plus optional scheduled `nightly-live-smoke` runs.

---

## 8. DiscoveryService Boundary, Separated Caching & Telemetry
- **Orchestration Boundary (`mcp_server/services/discovery_service.py`):** Decouples `AgentOrchestrator` and `ml_research_server.py` from individual source modules via dependency-injectable connectors (`ConnectorRegistry`), `QueryPlanner`, `paper_ranker`, `dataset_ranker`, `dataset_inspector`, and `paper_insights`.
- **Separated SQLite Cache Namespaces (`mcp_server/tools/cache.py`):** Isolates `live` (24h), `planner` (24h), `fallback` (`DEMO_MODE` 5m), `zero_result` (10m), `error` (`0s` never cached by default), and `pdf` (7d) caches.
- **Non-PII Observability (`backend/app/logging_config.py`):** Emits single-line JSON `DiscoveryTelemetry` (`query_hash`, `source_latencies_ms`, `source_statuses`, `cache_hits`, `candidate_counts`, `returned_counts`, `degraded`) with raw query/email/token keys stripped.
- **Environment Feature Flags (default `false`):** `DEMO_MODE`, `ENABLE_LLM_QUERY_PLANNER`, `ENABLE_LLM_RERANK`, `ENABLE_PDF_OCR`, `ENABLE_PDF_EMBEDDINGS`, `ENABLE_LLM_PAPER_INSIGHTS`, `ENABLE_ZENODO_CONNECTOR`, `ENABLE_DATAGOV_CONNECTOR`, `ENABLE_PWC_CONNECTOR`.

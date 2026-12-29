# AMRA Search, Dataset & PDF Accuracy — Implementation Plan

**Status:** Ready for execution  
**Created:** 2026-12-29  
**Owner:** OpenCode  
**Reviewer / merger:** Antigravity  
**Project key:** `amra` (`agent-coordinator`)  
**Scope:** Fix every trust, relevance, ranking, source-coverage, PDF-extraction, security, UI, documentation, and evaluation issue from the search-accuracy audit — without leaving any task behind.

---

## 0. Objectives & Non-Negotiables

### Objectives
1. Never present off-topic, fallback, or synthetic data as a real live search/download result.
2. Rank papers and datasets by relevance and fitness for the user's topic/task, not raw citation counts or substring overlap.
3. Support arbitrary topics through structured query planning, source filters, and additional dataset registries.
4. Make PDF selection and excerpt extraction verifiable (page + section + canonical URL) and SSRF-safe.
5. Measure retrieval quality continuously with a golden evaluation set and CI gates.
6. Complete all work with **minimal AI token consumption** while preserving full scope.

### Non-negotiables (do not compromise)
- All 6 AMRA benchmark suites (BR-01..BR-06) must pass before every phase exit and final handoff.
- Existing HITL approval gating, path isolation, and zero-hallucination URL rules stay intact.
- Provider-agnostic LLM architecture: free-tier Gemini/Groq/Ollama only; deterministic fallback always available.
- No source or synthetic data is silently substituted.
- Every audit finding maps to at least one task in the traceability matrix (Section 10).
- No task is closed without acceptance evidence (command output / test name / commit SHA recorded in coordinator).

---

## 1. Token-Efficiency Operating Rules

These rules apply to every implementation task in this plan.

| Rule | Practice |
|---|---|
| R1 — Bounded context | Before a task, read only the files listed in that task's row (use `grep`/offset reads). Never re-scan the repo. Keep this plan section as the task spec. |
| R2 — Deterministic first | Implement normalization, query building, filters, dedupe, scoring, caching, retry/backoff, and eval scripts as plain Python. Reserve LLMs only for optional planning/reranking/extraction behind flags. |
| R3 — LLM budget caps | Query planner: ≤350 input tokens, ≤250 JSON output tokens. Reranker: batch ≤10 candidates, top ≤8 preserved. PDF comparison: only top 8 chunks/paper. All LLM outputs strict JSON, schema-validated, cached by normalized query + model + prompt hash. |
| R4 — Cache everything expensive | Search results, normalizations, query plans, rerank scores, PDF text, extracted sections, and LLM outputs. Cache TTLs configurable. Fallback/demo results never share live cache keys. |
| R5 — Fixture-driven tests | Record real API payloads once into `tests/fixtures/discovery/`. All new unit tests run offline against fixtures. Live smoke tests are env-gated (`RUN_LIVE_SEARCH_TESTS=1`) and not part of normal runs. |
| R6 — Verification cadence | Per task: targeted new/updated tests only. Per phase: 6 benchmark suites + relevant pytest files. Final: full gate (Section 12). Do not rerun unchanged suites repeatedly. |
| R7 — One pass per task | Implement + targeted test in one focused edit pass; max 2 fix iterations, then post blocker via coordinator `send_message` instead of guessing. |
| R8 — Coordinator hygiene | Before work starts, create/map a coordinator record containing the plan task ID (e.g. `[P0.1]`), then claim it → update progress once at meaningful checkpoint → handoff to `review` with commit SHA + files + test evidence → message Antigravity. |
| R9 — No duplicate code/docs | Shared types/utilities live in one module (`mcp_server/tools/discovery_models.py`). Update only relevant sections of docs; reference task IDs in commit messages. |
| R10 — Batch commands | Group independent checks in one shell invocation; use `pytest -q -k ...` per task; run frontend build only once per phase exit. |

---

## 2. Target Architecture

```
User message
  → Intent + Query Planner (deterministic rules; optional cached LLM)
  → Query Variants + Filters
  → Source connectors (arXiv, OpenAlex, Hugging Face, Kaggle, OpenML, UCI, etc.)
      ├─ each returns normalized items + source_status (ok/degraded/error/zero_results)
      └─ never substitutes unrelated catalog/synthetic data silently
  → Normalize + dedupe (DOI / arXiv ID / fuzzy title; dataset ID / cross-source fuzzy)
  → Fusion (Reciprocal Rank Fusion) + Relevance/Quality Reranker
  → Ranked top results with relevance_score + ranking_reasons + provenance
  → Optional PDF verify/extract (section-aware, page-cited, SSRF-safe)
  → SSE / API response with degraded warnings + scores
  → Frontend status, explanations, and score breakdown
```

Shared contracts live in `mcp_server/tools/discovery_models.py` (new):
- `SearchSourceStatus`: `source`, `status` (`ok|degraded|error|zero_results`), `message`, `cached`
- `PaperResult`: existing fields + `source`, `doi`, `arxiv_id`, `relevance_score`, `ranking_reasons`, `has_oa_pdf`, `provenance`
- `DatasetResult`: existing fields + `source`, `formats`, `license`, `schema`, `preview_rows`, `task_types`, `relevance_score`, `ranking_reasons`, `is_fallback`/`is_synthetic` flags
- `SearchEnvelope`: `items`, `sources: list[SearchSourceStatus]`, `degraded: bool`, `warnings: list[str]`
- `QueryPlan`: `intent`, `concepts[]` (term + synonyms), `task_type`, `modality`, `constraints`, `query_variants[]`, `categories[]`, `date_from`
- `PaperInsight`: `problem`, `method`, `dataset`, `metrics`, `results`, `limitations`, `excerpts[]` (with `page`, `section`, `text`)

---

## 3. Workstreams & Dependency Rules

- **Phase 0** blocks all code changes (contracts + fixtures + golden set).
- **Phase 1** is P0 trust/security and can run in parallel with Phase 2 **only after P0.1 contracts exist**.
- **Phase 2 connectors** block **Phase 3 ranking** (ranking needs metadata/filters).
- **Phase 4 PDF** can run in parallel with Phase 2/3 after **P1.7 SSRF hardening**.
- **Phase 5 UI/docs** depends on **P0.1** contracts; telemetry/eval depends on Phase 3/4 outputs.
- **Phase 6** is final gate and handoff; no phase is done until its tasks are `completed` in coordinator.

### 3.1 Execution Tracking Contract (“No Task Left Behind”)
- Every task ID `P0.1`–`P6.5` must have a matching coordinator task before implementation starts. The plan ID is kept in the coordinator task title or description.
- Task states: `pending` → `in_progress` (claimed, files locked) → `review` (evidence attached) → `completed` (reviewer sign-off / merged). A task with missing evidence cannot move to `review`.
- One focused commit (or small commit series) per task, with the plan ID in the commit message (e.g. `fix(discovery): remove silent fallbacks [P1.1]`). Do not commit unrelated WIP with it.
- If a task reveals new work, add a new task ID to the relevant phase table **and** the traceability matrix before doing the work; never handle it as untracked side work.
- At each phase exit, reconcile the plan tables against coordinator: no task may be skipped, silently merged into another task, or left in `in_progress`. Blocked tasks are reported to Antigravity with the blocker and next action.
- Maximum two active tasks per agent lane; keep files disjoint while parallel lanes run.

---

## 4. Phase 0 — Foundation, Fixtures & Golden Evaluation Harness

| ID | Task | Files | Depends | Acceptance criteria | Token mode |
|---|---|---|---|---|---|
| **P0.1** | Define shared discovery data contracts + config settings (`DEMO_MODE=false`, connector feature flags, `ENABLE_LLM_QUERY_PLANNER=false`, `ENABLE_LLM_RERANK=false`, `ENABLE_PDF_OCR=false`, `LIVE_SEARCH_CACHE_TTL`, `FALLBACK_CACHE_TTL`, `ZERO_RESULT_CACHE_TTL`, `ERROR_CACHE_TTL=0`, `SEARCH_RETRY_ATTEMPTS`, `SEARCH_TIMEOUT_SECONDS`, `MIN_LLM_*` caps). Add Pydantic v2 models with strict typing. MCP layer reads flags from an env-backed config module so it never imports `backend`. | `mcp_server/tools/discovery_models.py` (new), `mcp_server/tools/discovery_config.py` (new), `backend/app/config.py`, `mcp_server/requirements.txt` if needed | None | Models import cleanly; unit tests validate serialization/bounds; defaults preserve current behavior except unsafe fallbacks are disabled by default; same env flags resolve identically in backend and MCP layers. | Deterministic |
| **P0.2** | Record offline fixtures: arXiv Atom/package-like JSON, OpenAlex works (including error/empty), HF search + info/first-rows, Kaggle file list metadata, 2–3 open-access PDFs (or truncated fixture PDFs). Add fixture loader with schema checks. | `tests/fixtures/discovery/*`, `tests/conftest.py` or fixture helper | P0.1 | Tests run with `RUN_LIVE_SEARCH_TESTS` unset and make zero live HTTP calls. | Script/live once |
| **P0.3** | Build golden search-quality dataset: 50–100 queries across domains (fraud/GNN, healthcare, vision, NLP, time series, tabular regression, niche topics). For each query store expected key paper IDs/DOIs, expected dataset IDs, acceptable source types, and notes. Include negative/no-result queries and ambiguous queries. | `tests/fixtures/discovery/golden_queries.json` | P0.2 | ≥50 queries, 10+ domains, 5+ negative/ambiguous queries; JSON schema validated; documented labelling rubric. | Curated + script |
| **P0.4** | Build evaluation runner + baseline report script: metrics Recall@10, nDCG@10, MRR, top-3 dataset relevance hit, OA-PDF availability, duplicate rate, degraded/fallback rate, zero-result accuracy. Persist baseline at `tests/fixtures/discovery/baseline_metrics.json`. | `tests/eval_search_quality.py`, `tests/fixtures/discovery/baseline_metrics.json` | P0.3 | Script runs offline against fixtures; outputs machine-readable JSON + summary; baseline committed. | Deterministic |

**Phase 0 exit gate:** `pytest tests/test_search_contracts.py -q` passes; eval script prints baseline; all 6 benchmark suites still pass.

---

## 5. Phase 1 — P0 Trust, Correctness, Query & Security Fixes

| ID | Task | Files | Depends | Acceptance criteria | Token mode |
|---|---|---|---|---|---|
| **P1.1** | Remove silent fake/off-topic fallbacks. OpenAlex: on exception OR zero results return empty list + `sources` status `error`/`zero_results`, never benchmark catalog unless explicit `DEMO_MODE=true` (then `is_fallback=true`, UI warning, not cached as live). Kaggle: without credentials return explicit unavailability/skip status; never synthesize random CSV in normal flow. HF: no synthetic CSV fallback in normal flow; explicit demo flag only. Ensure `openalex_tool.py` zero-result branch (`if not results`) no longer injects catalog. | `mcp_server/tools/openalex_tool.py`, `kaggle_tool.py`, `hf_dataset_tool.py`, `ml_research_server.py`, `backend/app/agent/orchestrator.py`, relevant tests in `tests/` | P0.1, P0.2 | Tests: query "quantum error correction" with mocked OpenAlex empty/error returns 0 results + degraded status; no benchmark papers; synthetic data never generated unless demo flag true. Existing benchmark catalog tests updated and passing. | Deterministic |
| **P1.2** | Cache separation & normalization. Cache key uses normalized query (strip/lower/collapse spaces/punctuation, sorted params). Separate namespaces: live search, planner/LLM, fallback/demo, zero-result, error. Never cache degraded/fallback under live key; zero results may use a short TTL, upstream errors use `ERROR_CACHE_TTL=0`; configurable TTLs; expose source status in cached envelope. Add cache invalidation test. | `mcp_server/tools/cache.py`, all tool cache calls, `backend/app/config.py` | P1.1 | Tests prove fallback result does not poison live cache; normalized equivalent queries hit same cache key; zero-result vs error TTL behavior verified; TTL respected. | Deterministic |
| **P1.3** | Fix query normalization/expansion duplication (`"customer churn"` → `"customer churn"`, `"fraud detection"` → `"fraud detection"`). Preserve original phrase/token order; dedupe expanded terms case-insensitively; use one canonical `clean_query` + `expanded_query` pair consistently across arXiv/OpenAlex/Kaggle/HF (or per-source variant list from planner). Export helper for reuse. | `backend/app/agent/orchestrator.py` (move helpers to `mcp_server/tools/query_utils.py` if shared) | P1.2 | Unit tests cover churn/fraud acronym cases, uppercase/punctuation, empty/stopword-only input; same query form passed to sources unless planner generates variants. | Deterministic |
| **P1.4** | Fix brittle intent routing. Restrict `is_meta_inquiry` to explicit AMRA/platform meta questions; remove broad tokens like `explain`/`how does`/`architecture` from unconditional skip. Add explicit tests: "explain GNN fraud detection papers" must search papers; "how does AMRA work?" must not search. Make dataset search trigger on dataset intent or explicit request; keep useful combined flow when query asks for both. | `backend/app/agent/orchestrator.py`, `tests/test_orchestrator_routing.py` (new) | P0.1 | Routing tests pass for paper-only, dataset-only, both, meta, local CSV, PDF URL cases. | Deterministic |
| **P1.5** | Harden stream failover boundaries: track whether any text delta was emitted before primary failure; avoid duplicate/partial chunks on Gemini→Groq failover; on Groq mid-stream failure clear partial chunks and emit friendly fallback; add tests with fake adapters simulating pre/post-chunk failures. | `backend/app/agent/orchestrator.py`, `tests/test_orchestrator_stream.py` (new/extended) | P0.1 | Tests assert no duplicate deltas, final assistant text consistent, cost audit present, fallback text emitted on failure. | Deterministic |
| **P1.6** | arXiv query builder + global rate limiter/retry. Build fielded Boolean queries (`(all:"term1" OR all:synonym) AND all:"term2"`), respect arXiv rate limit with shared thread-safe limiter/backoff, no per-call client recreation side effects, return source status on failure. | `mcp_server/tools/arxiv_tool.py`, `tests/test_arxiv_query_builder.py` (new) | P0.1, P1.3 | Unit tests assert encoded query syntax, quoted phrases, deduped terms, retry/backoff behavior with mocked HTTP; fallback HTTP path uses same query builder. | Deterministic |
| **P1.7** | PDF SSRF redirect hardening: disable automatic redirects; follow hop-by-hop, re-validating allowlist/HTTPS on each Location; resolve hostname and block private/loopback/link-local/reserved IPs; validate `Content-Type: application/pdf`; enforce 20 MB and timeouts; tests for redirect to private host/disallowed domain. | `mcp_server/tools/pdf_reader_tool.py`, `tests/test_pdf_security.py` (extend) | P0.1 | Security tests pass for redirect escape, direct private IP, non-https, oversize, wrong content type; normal fixture PDF extracts. | Deterministic |

**Phase 1 exit gate:** targeted Phase 1 tests + 6 benchmark suites pass; coordinator task notes include test names and commit SHA.

---

## 6. Phase 2 — Source Connector Upgrades & Dataset Inspection

| ID | Task | Files | Depends | Acceptance criteria | Token mode |
|---|---|---|---|---|---|
| **P2.1** | Upgrade OpenAlex connector: request `select` fields incl. `relevance_score`, filters (`type:article`, optional `from_publication_date`, `primary_topic.id`/concepts when planner supplies), `per-page` up to 25, configurable timeout, retry/backoff with jitter on 429/5xx, parse canonical `best_oa_location.pdf_url` (fallback landing/DOI only flagged as `oa_pdf_available=false`), keep raw relevance score, status metadata. | `mcp_server/tools/openalex_tool.py`, `tests/test_openalex_tool.py` (new) | P1.1, P1.2, P0.2 | Fixture tests assert params/filters/select, retries on 429 then success, empty payload returns zero_results envelope, HTML landing page never labelled as PDF URL. | Deterministic |
| **P2.2** | Upgrade arXiv connector: fetch up to 20–30 candidates via structured query builder; support category filters and relevance/recency sort; exponential backoff on HTTP 429/503; preserve canonical PDF/id; return envelope with source status. | `mcp_server/tools/arxiv_tool.py`, `tests/test_arxiv_tool.py` (new) | P1.6, P0.2 | Fixture tests assert candidate count cap, canonical URLs, malformed Atom fallback, status on failure. | Deterministic |
| **P2.3** | Upgrade Hugging Face connector: add tabular/format filters (`modality:tabular`, parquet/csv where supported), sort by downloads, limit 20, query variants, capture license/tags/lastModified/gated; fetch metadata/details when available; stop relying only on downloads/likes heuristic. | `mcp_server/tools/hf_dataset_tool.py`, `tests/test_hf_tool.py` (new) | P1.1, P0.2 | Fixture tests assert filter params, no synthetic fallback by default, license/size/tags parsed, zero-result envelope clear. | Deterministic |
| **P2.4** | Upgrade Kaggle connector: credentials status check, search list with size/usability filters applied, capture metadata/file list via `dataset_list_files`, support paging/ranking signal (votes), explicit error status instead of catalog substitution when credentials missing or API fails (demo catalog only under `DEMO_MODE`). | `mcp_server/tools/kaggle_tool.py`, `tests/test_kaggle_tool.py` (new) | P1.1, P0.2 | Mocked Kaggle API tests: filters honored, missing creds returns degraded/unavailable, no synthetic CSV; file formats/size captured. | Deterministic |
| **P2.5** | Unified dataset inspection service: given candidate (Kaggle/HF/local), return formats, row/column schema, sample rows, license, task-type hints, missing/duplicate/class-balance proxies (on preview), target-column candidates, and inspection status. Cache by dataset ID + source. Handle failures gracefully. | `mcp_server/tools/dataset_inspector.py` (new), tests `tests/test_dataset_inspector.py` | P2.3, P2.4 | Fixture tests for CSV/Parquet/JSONL sample, missing-column graceful error, cached second call; schema matches P0.1 models. | Deterministic |
| **P2.6** | Connector plugin interface + OpenML & UCI connectors: common connector protocol returning normalized `DatasetResult` + source status; implement OpenML REST search and UCI catalog search with filters (task, size, format). Register in MCP server and orchestrator planner. | `mcp_server/tools/connectors/` (new), `tests/test_extra_connectors.py` | P0.1, P2.5 | Interface tests with fixtures for OpenML/UCI search; unknown connector error isolated; no regression in existing sources. | Deterministic |
| **P2.7** | Additional registry connectors behind feature flags: implement Zenodo and Data.gov with fixtures; add Papers with Code only if its public API is verified active, otherwise document a stub adapter. Disabled by default; no hardcoded unrelated catalog fallback. | `mcp_server/tools/connectors/`, tests | P2.6 | Feature-flagged connectors return normalized results + source status; disabled by default; tests use fixtures. | Deterministic |

**Phase 2 exit gate:** connector + inspector tests pass; 6 benchmark suites pass; no live network in default test run.

---

## 7. Phase 3 — Query Planning, Fusion, Dedupe & Ranking

| ID | Task | Files | Depends | Acceptance criteria | Token mode |
|---|---|---|---|---|---|
| **P3.0** | Introduce `DiscoveryService` boundary in `mcp_server/services/discovery_service.py`: orchestrator calls service instead of importing each tool directly; FastMCP tools also delegate to service. Document migration path to full MCP protocol transport. | `mcp_server/services/discovery_service.py` (new), `backend/app/agent/orchestrator.py`, `mcp_server/ml_research_server.py` | P0.1 | Unit tests inject fake connectors into service; orchestrator has no direct tool imports; existing SSE/API tests pass. | Deterministic |
| **P3.1** | Deterministic query planner: intent classification (papers/datasets/both/meta/local/pdf/compare), domain acronym/synonym expansion table, task/modality keyword classification (classification/regression/time series/NLP/CV/tabular), constraint extraction (size/citations/date/OA), 2–3 query variants, arXiv categories/OpenAlex topic hints. Replaces one-off orchestration heuristics. | `mcp_server/tools/query_planner.py` (new), `tests/test_query_planner.py` | P0.1, P1.3, P1.4 | ≥15 fixture queries yield expected JSON plan; negative/ambiguous cases covered; deterministic (no network/LLM). | Deterministic |
| **P3.2** | Optional LLM query planner: single call with strict JSON schema ≤350 input / ≤250 output tokens, cached, feature-flagged (`ENABLE_LLM_QUERY_PLANNER=false` default). Deterministic fallback on timeout/error/invalid JSON. Uses provider-agnostic adapter; tests use mock adapter. | `mcp_server/tools/query_planner.py`, backend adapter integration, tests | P3.1 | Tests validate schema gate, fallback on malformed LLM output, cache hit avoids second LLM call, token caps enforced. | Optional LLM (cached) |
| **P3.3** | Normalize, dedupe, and fuse paper results: dedupe by DOI → arXiv ID → fuzzy title (rapidfuzz or normalized token Jaccard); retain source provenance list; Reciprocal Rank Fusion of source ranks; accept 20–30 per connector and cap final candidates to top 20. | `mcp_server/tools/paper_ranker.py` (new), tests | P2.1, P2.2, P3.1 | Tests: same paper from arXiv+OpenAlex collapses to 1 with both sources; RRF favors items ranked high by both; result payload matches `PaperResult`. | Deterministic |
| **P3.4** | Paper relevance scoring + optional LLM rerank: score = lexical/semantic relevance (TF-IDF/BM25 cosine on title+abstract, 40%) + concept coverage (20%) + recency decay (10%) + log citations/citation velocity (15%) + source/venue quality (10%) + OA PDF availability (5%); produce `relevance_score` + `ranking_reasons`; optional LLM/cross-encoder rerank top 10 behind `ENABLE_LLM_RERANK` with deterministic fallback. | `mcp_server/tools/paper_ranker.py`, `tests/test_paper_ranker.py` | P3.3 | Tests: recent relevant paper outranks old unrelated citation giant; deterministic tie-break; reasons populated; LLM rerank failure falls back; no raw citation-only sort remains. | Deterministic + optional |
| **P3.5** | Dataset fusion, dedupe & relevance scoring: cross-source dedupe by canonical ID/name similarity; score = topic match + task/modality match + schema/target suitability + data-quality proxy + size/latency fit + license/recency + popularity; incorporate `DatasetInspector` metadata; return `relevance_score`/`ranking_reasons`; top 3 recommended. | `mcp_server/tools/dataset_ranker.py` (new), tests | P2.3–P2.6, P3.1 | Tests: "house price" does not match "warehouse"; task-matching dataset beats unrelated popular dataset; duplicates across sources collapsed; score breakdown present. | Deterministic |
| **P3.6** | Integrate `DiscoveryService` into orchestrator: planner → connectors → fusion/ranker → HITL recipe; include source status/warnings in SSE turn; ensure dataset target selection uses ranked top dataset; keep approval token/session/user binding unchanged. | `backend/app/agent/orchestrator.py`, `mcp_server/services/discovery_service.py`, backend tests | P3.0, P3.4, P3.5 | Existing backend/phase2 tests pass; new orchestrator tests verify ranked output and degraded warnings; no direct citation sort/substring ranking remains. | Deterministic |

**Phase 3 exit gate:** gold eval script shows Recall@10 / nDCG@10 / MRR improvement over P0.4 baseline (targets set with baseline; minimum no-regression); 6 benchmark suites pass.

---

## 8. Phase 4 — PDF Retrieval, Extraction & Comparison

| ID | Task | Files | Depends | Acceptance criteria | Token mode |
|---|---|---|---|---|---|
| **P4.1** | Dynamic verified PDF URL pipeline: use canonical arXiv PDFs and OpenAlex `best_oa_location.pdf_url`; validate content-type/size/HTTPS/redirects/DNS (from P1.7); maintain configurable allowlist expanded with verified OA domains (PMC, Springer OA, MDPI, Nature, ACL, OpenReview, etc.) but only after URL is returned by OpenAlex/verified source; cache verified URL status briefly. | `mcp_server/tools/pdf_reader_tool.py`, `tests/test_pdf_security.py` | P1.7, P2.1 | Fixture tests: verified OA domain accepted, non-PDF HTML rejected, redirect chain validated, allowlist override config works. | Deterministic |
| **P4.2** | Robust PDF text + section extraction: use `pypdf` first, optional `PyMuPDF` for better layout, optional GROBID adapter behind flag; extract headings/sections (Abstract, Introduction, Methodology/Method, Experiments, Results, Conclusion/References) and page numbers; configurable page limit (default 20) instead of fixed 12; OCR fallback behind `ENABLE_PDF_OCR` for scanned PDFs; retire or harden the weak zlib/text fallback extractor so binary streams are never emitted as prose, and return extraction method + partial status; keep 25k char budget with priority to relevant sections. | `mcp_server/tools/pdf_reader_tool.py`, `tests/fixtures/discovery/*.pdf` | P4.1 | Tests with fixture PDFs verify sections/pages returned, scanned/no-text returns partial with reason, fallback extractor cannot emit binary garbage, size/time limits enforced. | Deterministic (+ optional OCR) |
| **P4.3** | Chunk retrieval for excerpts: split by section/page into ~300–600 char chunks; rank by BM25/TF-IDF (default) or optional embedding cosine (feature flag + cached); prioritize Abstract/Method/Results/Conclusion; return top-k excerpts with `page`, `section`, `text`; return no-match status instead of arbitrary paragraphs when score 0. | `mcp_server/tools/pdf_reader_tool.py`, `tests/test_pdf_ranking.py` (new) | P4.2 | Fixture tests prove method/metric query surfaces result-section passages, page/section metadata correct, no-match case returns empty excerpts + status. | Deterministic |
| **P4.4** | Structured paper comparison/deep-dive: extract per-paper JSON (`problem`, `method`, `dataset`, `metrics`, `results`, `limitations`) from top retrieved chunks; deterministic pattern extraction first; optional LLM extraction behind flag with strict schema, chunk budget (top 8), cache; include source snippets/page refs; orchestrator exposes compare view payload. | `mcp_server/tools/paper_insights.py` (new), `backend/app/agent/orchestrator.py`, tests | P4.3 | Fixture tests validate schema, snippet citations, fallback when LLM unavailable, max-chunk cap; orchestrator emits insights in ToolResultEvent. | Deterministic + optional |
| **P4.5** | PDF test coverage: fixtures for normal PDF, multi-section, scanned/no-text, oversize, wrong content-type, redirect to private IP, disallowed domain, decompression bomb/zip-like stream guards if applicable. | `tests/test_pdf_security.py`, `tests/test_pdf_extraction.py` (new), fixtures | P4.1–P4.4 | All PDF tests deterministic and offline; security assertions explicit. | Deterministic |

**Phase 4 exit gate:** PDF tests + 6 benchmark suites pass; orchestrator deep-dive test passes.

---

## 9. Phase 5 & 6 — API, UI, Docs, Telemetry, Evaluation, Rollout & Handoff

| ID | Task | Files | Depends | Acceptance criteria | Token mode |
|---|---|---|---|---|---|
| **P5.1** | Update API/SSE schemas for discovery metadata: add `source_statuses`, `degraded`, `warnings`, `relevance_score`, `ranking_reasons`, `paper_insights` fields to Pydantic event models with defaults for backward compatibility. | `backend/app/schemas/events.py`, backend tests | P0.1, P3.6 | Pydantic v2 validation tests for old/new payloads; SSE tests pass. | Deterministic |
| **P5.2** | Frontend updates: show degraded/source warnings, "curated sample"/synthetic badges, dataset score breakdown/schema preview, paper relevance badges/reasons, PDF page/section citation chips, paper comparison view; keep existing dark-slate/neuro-brutalist styling and strict TypeScript. | `frontend/components/*`, `frontend/lib/sse-client.ts`, `frontend/app/*` as needed | P5.1 | `npx tsc --noEmit` + `npm run build` pass; render tests / manual verification for warnings + scores. | Deterministic |
| **P5.3** | Sync documentation: update `BRIEF.md`, `product.md`, `ui.md`, `engineering.md`, `README.md` (link this plan), `AGENTS.md`/`GEMINI.md` if env vars/protocol change, and mirror `docx/` copies including this plan; document all new env flags and degraded-mode UX. | docs listed + `docx/` mirrors | P5.1, P5.2 | `Select-String` checks old stale references fixed; root/docx hashes match; README env table updated and links plan. | Docs-only |
| **P5.4** | Telemetry & logging for discovery: structured log/metric per search with source latencies, statuses, cache hit/miss, candidate/result counts, degraded flag, selected top result source (no query PII by default). Optional debug endpoint or metrics file. | `backend/app/logging_config.py`, discovery service, tests | P3.6 | Unit test captures structured event; no secrets/PII logged; metrics read cheaply. | Deterministic |
| **P5.5** | Evaluation CI gate: run `tests/eval_search_quality.py` in CI/offline mode; thresholds from baseline (no regression below baseline; enforce zero off-topic fallback cases, duplicate expansion 0, degraded visibility 100%); nightly live smoke job gated by secret/env. | `.github/workflows/*`, `tests/eval_search_quality.py`, golden JSON | P0.4, P3.4, P3.5, P4.4 | CI fails on metric regression or banned fallback test; nightly job optional and non-blocking locally. | CI script |
| **P6.1** | Full verification gate: 6 benchmark suites, pytest readiness/roadmap + all new discovery/PDF tests, `python -m compileall backend mcp_server`, frontend `tsc --noEmit` + `npm run build`. | Commands in Section 12 | All above | All commands exit 0 (live tests skipped by default); record output in coordinator task note. | Batch once |
| **P6.2** | Rollout & rollback runbook: feature flags default safe (deterministic planner/scorer, fallbacks off, LLM rerank/planner off, OCR off), staged enable order, kill switches, cache purge command, rollback commit procedure. | `SEARCH_ACCURACY_PLAN.md`/README ops section | P5.5, P6.1 | Runbook reviewed; flags tested both off/on where relevant; cache purge verified. | Docs + tests |
| **P6.3** | Final security review: re-check BR-05 path boundaries, PDF SSRF/redirects, download limits, HITL token binding, no secret/synthetic data leaks; update test evidence. | Tests + review note | P6.1 | Security suite + new security tests pass; reviewer sign-off. | Deterministic |
| **P6.4** | Coordinator handoff & cleanup: mark all tasks done/reviewed, verify every plan ID `P0.1`–`P6.5` has a coordinator record in `completed`/`review`, update `amra` project summary (commits, metrics, flags), send Antigravity review request, confirm no leftover WIP except runtime cache DB; ensure no task in traceability matrix open. | `agent-coordinator` calls | P6.1–P6.3 | `list_tasks` shows all plan IDs completed/reviewed; `list_projects` `amra` summary current; final message sent. | Coordinator |
| **P6.5** | Post-rollout maintenance loop: monthly golden-set refresh (add new domains/failed queries), source health review, cache/TTL tuning; documented in README/ops. | Docs + optional automation | P6.4 | Maintenance schedule documented; no code left uncommitted. | Docs |

---

## 10. Traceability Matrix (Audit Finding → Task)

| Audit finding | Task ID(s) |
|---|---|
| OpenAlex returns benchmark catalog on error/zero results and caches it 24h | P1.1, P1.2, P2.1 |
| Kaggle/HF silently generate synthetic CSV or use tiny fallback catalog | P1.1, P2.3, P2.4 |
| Query expansion duplicates terms and sends inconsistent queries to sources | P1.3, P2.2, P2.3 |
| Paper ranking citation-only; no relevance_score; arXiv null citations always lose; only 3/source; weak dedupe | P2.1, P2.2, P3.3, P3.4, P3.6 |
| Dataset ranking substring overlap false positives, download-count dominates, no task/modality/schema checks, no cross-source dedupe, HF no usability/size filter | P2.3–P2.6, P3.5, P3.6 |
| arXiv `all:{query}` unstructured query, ineffective rate limiting, no retry/backoff | P1.6, P2.2 |
| OpenAlex missing filters/select/relevance, low timeout, no retries, landing/DOI treated as PDF | P2.1, P4.1 |
| HF raw search, missing tabular/format filters, weak usability/size heuristics | P2.3, P2.5 |
| PDF static 10-domain allowlist, first 12 pages/25k truncation, naive substring excerpts, weak fallback extractor, no OCR, no page/section citations | P4.1–P4.5 |
| PDF SSRF via automatic redirect follow / private IP | P1.7, P4.1, P4.5 |
| Broad `is_meta_inquiry` skips search for “explain…” queries; `is_dataset` over-triggers | P1.4, P3.1 |
| No structured query planner / synonym ontology / task & modality classification | P3.1, P3.2 |
| Missing dataset sources beyond Kaggle/HF for arbitrary topics | P2.6, P2.7 |
| Orchestrator directly imports tools instead of service/MCP boundary | P3.0 |
| Stream failover partial/duplicate chunks edge case | P1.5 |
| Golden retrieval quality tests missing; tests check only contracts/URLs/latency | P0.3, P0.4, P5.5 |
| Cache key inconsistency / fallback poisoning / no LLM cache | P1.2, P3.2, P4.4 |
| UI hides degraded/sample state and lacks score/reason/schema display | P5.1, P5.2 |
| Docs stale (HealthBadge, provider switcher, new env flags) | P5.3 |
| Observability for source failures/latency/cache missing | P5.4 |
| Rollback/flag runbook, final gate, coordinator handoff, maintenance loop | P6.1–P6.5 |

---

## 11. Suggested Execution Order & Parallel Lanes

1. **Sprint 0 (foundation):** P0.1 → P0.2 → P0.3 → P0.4 (single agent, sequential).
2. **Sprint 1 (trust/security, parallelizable after P0.1):**
   - Lane A: P1.1 → P1.2 → P1.3 → P1.4
   - Lane B: P1.6 (arXiv) and P1.7 (PDF security)
   - Lane C: P1.5 (stream failover)
3. **Sprint 2 (sources + inspection, after P1.1–P1.3):**
   - Lane A: P2.1, P2.2
   - Lane B: P2.3, P2.4 → P2.5
   - Lane C: P2.6 → P2.7
4. **Sprint 3 (intelligence):** P3.0 → P3.1 → P3.2; P3.3 → P3.4; P3.5 → P3.6 (depends on Phase 2).
5. **Sprint 4 (PDF):** P4.1 → P4.2 → P4.3 → P4.4 → P4.5 (parallel with Sprint 3 where files do not overlap).
6. **Sprint 5 (surface + gates):** P5.1 → P5.2/P5.3; P5.4; P5.5.
7. **Sprint 6 (release):** P6.1 → P6.2/P6.3 → P6.4 → P6.5.

**Parallel-safety rule:** do not let two agents edit the same files listed in task rows simultaneously; check coordinator `files` ownership before claiming. Suggested separation:
- OpenCode: backend/MCP Python, ranking, tests, evaluation harness.
- Antigravity: review, frontend/UI, integration, merges into `main`.
- Any task can be reassigned by coordinator if blocked.

---

## 12. Verification Commands & Definition of Done

### Per-task (fast, offline)
```powershell
python -m pytest tests/<targeted_test>.py -q
```

### Phase exit / final gate
```powershell
python tests/test_cloudflare_caching.py
python tests/test_auth_database.py
python tests/test_multi_source.py
python tests/test_phase1_production.py
python tests/test_phase2_backend.py
python tests/test_phase4_security_devops.py
python -m pytest tests/test_production_readiness.py tests/test_roadmap_phases.py -q
python -m compileall -q backend mcp_server
# frontend (from frontend/)
npx tsc --noEmit
npm run build
```

### Definition of Done (all must be true)
- [ ] Every task P0.1–P6.5 has a matching `agent-coordinator` record and is completed/reviewed, with evidence and a linked commit, and is linked in the traceability matrix.
- [ ] Zero silent off-topic/synthetic fallbacks in normal mode; demo mode explicitly labeled and never poisons live cache.
- [ ] Query expansion has no duplicates; all source connectors receive consistent planned variants.
- [ ] Paper ranking includes relevance + concept + recency + citation-velocity + source/PDF signals with `ranking_reasons`.
- [ ] Dataset ranking includes task/modality/schema/quality/size/license/recency/popularity with score breakdown; extra registries wired.
- [ ] PDF pipeline is redirect/private-IP safe, supports verified OA domains, page/section-cited excerpts, optional OCR, structured comparison.
- [ ] Golden evaluation improves over baseline or meets agreed thresholds; CI gate blocks regressions and banned fallback cases.
- [ ] Frontend shows warnings, scores, schema preview, and citations; `tsc` + `build` pass.
- [ ] Docs and `docx/` mirrors updated; env flags/runbook documented.
- [ ] All 6 benchmark suites + readiness/roadmap pytest + compileall pass.
- [ ] Coordinator handoff sent to Antigravity; only runtime `data/cache/mcp_query_cache.db` remains uncommitted; project summary updated with final commit SHA and metrics.

---

## 13. Token-Budget Checklist for the Implementing Agent

- [ ] Read only task-listed files + this task row before editing.
- [ ] Prefer existing utilities/patterns; create shared helper instead of duplicating.
- [ ] Write failing test (fixture-based) once, then implement once.
- [ ] No live API calls in default tests; reuse fixtures.
- [ ] Keep LLM prompts short, JSON-only, cached, feature-flagged; never send whole documents/abstracts beyond token caps.
- [ ] Run targeted tests per task; run full benchmark gate only at phase exits/final.
- [ ] Update coordinator once per task (`progress_note` includes files, tests, commit SHA).
- [ ] Stop after 2 failed attempts and escalate blocker via `send_message` rather than looping.

---

## 14. Risks & Mitigations

| Risk | Mitigation |
|---|---|
| Live API behavior drifts from fixtures | Nightly live smoke job (env-gated); refresh fixtures when smoke fails. |
| Ranking changes reduce perceived quality | Golden set + nDCG/Recall/MRR thresholds; keep deterministic rollback flag; review top queries manually. |
| LLM planner/reranker cost/latency spikes | Disabled by default; strict token caps; caching; batch size limits; deterministic fallback. |
| Extra dataset connectors increase maintenance | Common connector protocol + fixture tests + feature flags. |
| PDF OCR adds heavy dependencies | Optional flag; default pypdf; graceful partial result when OCR unavailable. |
| Coordinator file conflicts | Claim tasks with `files` set; check active file ownership; keep task scope narrow. |
| Token waste during execution | Enforce Section 1 + Section 13; batch verification; no repo-wide reads; reference task IDs in notes. |

---

*End of plan. Every audit finding is mapped in Section 10; no task may be dropped without updating this document and notifying the coordinator.*

---

## 15. Rollout, Rollback Runbook & Monthly Maintenance Cadence [P6.2 / P6.5]

### Rollout Defaults (Zero Cost & Zero Silent Fallback)
- Default environment flags: `DEMO_MODE=false`, `ENABLE_LLM_QUERY_PLANNER=false`, `ENABLE_LLM_RERANK=false`, `ENABLE_PDF_OCR=false`, `ENABLE_PDF_EMBEDDINGS=false`, `ENABLE_LLM_PAPER_INSIGHTS=false`, `ENABLE_ZENODO_CONNECTOR=false`, `ENABLE_DATAGOV_CONNECTOR=false`, `ENABLE_PWC_CONNECTOR=false`.
- Core enabled live registries: `arXiv`, `OpenAlex`, `Kaggle`, `Hugging Face`, `OpenML`, `UCI`.

### Emergency Rollback Steps
1. **Disable optional LLM / OCR / external connectors:** Reset any toggled feature flag (`ENABLE_LLM_*`, `ENABLE_PDF_*`, `ENABLE_ZENODO_CONNECTOR`, `ENABLE_DATAGOV_CONNECTOR`) to `false` in `.env` and restart the backend worker/API process.
2. **Purge stale or bad cache namespaces without flushing auth DB:**
   - Edge/RAM cache: `POST /api/cache/purge` (authenticated request).
   - Disk SQLite query cache: run `python -c "import sys; sys.path.insert(0,'mcp_server'); from tools.cache import global_cache; print(global_cache.invalidate())"` or selectively `invalidate(namespace='fallback')` / `invalidate(namespace='zero_result')`.
3. **Verify post-rollback baseline:** Run `python tests/eval_search_quality.py --gate` and `python tests/test_phase4_security_devops.py`.

### Monthly Maintenance Cadence (`[P6.5]`)
1. Run `RUN_LIVE_SEARCH_TESTS=true python tests/test_multi_source.py` and verify upstream connector schemas (`arXiv`, `OpenAlex`, `Hugging Face`, `OpenML`, `UCI`).
2. Refresh `tests/fixtures/discovery/` snapshots and review `golden_queries.json` whenever upstream payloads shift; re-run `python tests/eval_search_quality.py --gate`.
3. Audit `ALLOWED_PDF_DOMAINS` and run `pytest tests/test_pdf_security.py` to confirm SSRF protections remain intact.

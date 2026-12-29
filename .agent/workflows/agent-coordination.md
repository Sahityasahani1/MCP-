# Multi-Agent Coordination Workflow (Antigravity ↔ OpenCode)

Shared hub: `agent-coordinator` MCP server (SQLite-backed task board, inbox, and project registry)
Hosted at: `C:\Users\Sahitya\.gemini\antigravity\scratch\antigravity-opencode-bridge`
AMRA project key: `amra`

## 1. Session Start

1. `list_projects()` — verify the `amra` entry:
   - path: `C:\Users\Sahitya\OneDrive\Desktop\MCP project`
   - repo: `https://github.com/Sahityasahani1/MCP-.git`
   - branch: `main`
2. `read_messages(recipient="<agent>", unread_only=True)` — handle hand-offs and blockers.
3. `list_tasks(assigned_to="<agent>", status="pending")` — pick up pending work.
4. If project metadata is stale, refresh it with `register_project(key="amra", ...)`.

## 2. Claim & Execute

- Call `claim_task(task_id=..., agent_name=..., branch="agent/<agent>")` **before** editing any file.
- Stay within the `files` listed on the task; call `update_task(...)` to widen scope first.
- Run `git status --short` before edits and never overwrite another agent's uncommitted changes in the shared workspace.
- Checkpoint progress with `update_task(task_id=..., agent_name=..., progress_note=...)`.
- Use `send_message` for targeted questions and `broadcast_message` for team-wide status or blockers.

## 3. Verify (AMRA Benchmarks BR-01..BR-06)

Run all six benchmark suites before hand-off:

```powershell
python tests/test_cloudflare_caching.py
python tests/test_auth_database.py
python tests/test_multi_source.py
python tests/test_phase1_production.py
python tests/test_phase2_backend.py
python tests/test_phase4_security_devops.py
```

## 4. Hand-off

### OpenCode → Antigravity

1. Commit changes on the task branch (`agent/opencode` for isolated worktrees) and record the SHA.
2. `update_task(task_id=..., agent_name="opencode", status="review", progress_note=..., commit_sha=..., files_modified=[...])`.
3. `send_message(sender="opencode", recipient="antigravity", subject=..., body=..., task_id=..., message_type="review_request")`.

### Antigravity Review

1. Review the commit/diff and re-run verification.
2. `update_task(task_id=..., agent_name="antigravity", status="completed", progress_note=...)` and merge into `main`.
3. Reply with `send_message(..., message_type="review_feedback")` or create a follow-up task with `create_task(...)` (including `files` and `depends_on` when relevant).

## 5. Agent Roles

- **antigravity:** architecture, Gemini configuration, integration, review and merges into `main`.
- **opencode:** backend/API, database, debugging, automation, docs.
- **codex:** independent audits and reproducible verification.
- **t3:** UX/QA review, demo verification, cross-provider orchestration threads.

## 6. CLI Fallback

If the MCP client has not reloaded the server, run from the bridge directory:

```powershell
$env:PYTHONPATH = "C:\Users\Sahitya\.gemini\antigravity\scratch\antigravity-opencode-bridge"
$env:COORDINATOR_PROJECT_ROOT = "C:\Users\Sahitya\.gemini\antigravity\scratch\antigravity-opencode-bridge"
$env:COORDINATOR_DB_PATH = "$env:COORDINATOR_PROJECT_ROOT\state\coordination.db"
python -m mcp_coordinator.cli health
python -m mcp_coordinator.cli projects-list
python -m mcp_coordinator.cli tasks-list --assigned-to antigravity
python -m mcp_coordinator.cli messages-read --recipient opencode --unread-only
```

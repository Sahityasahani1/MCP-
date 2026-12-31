# Deploy AMRA on Hugging Face Spaces (Simplest $0 Public Deployment)

Deploy AMRA publicly in a few clicks with **zero SSH, zero firewall rules, zero credit card, and 16 GB RAM free** on Hugging Face Spaces using the single-container root `Dockerfile`.

> Mirrored at [`docx/HF_SPACE_DEPLOYMENT.md`](./docx/HF_SPACE_DEPLOYMENT.md).

---

## 1. How It Works

```
Visitor browser
   │ HTTPS (automatic on https://<user>-<space>.hf.space)
   ▼
Next.js Frontend (:7860, PORT env var)
   ├── /api/* ──▶ FastAPI Backend (127.0.0.1:8000)
   │                 ├── SQLite users/sessions + query cache (/app/data)
   │                 ├── Isolated Pandas/LightGBM subprocess pipelines
   │                 └── Multi-source academic & dataset connectors
   └── UI Pages (/, /login, /settings, /cloudflare)
```

- Root [`Dockerfile`](./Dockerfile) packages Next.js (Node 20) + FastAPI + FastMCP (Python 3.11) into a single UID-`1000`-compatible container exposing port `7860`.
- [`deploy/start_single_container.sh`](./deploy/start_single_container.sh) automatically detects `SPACE_HOST`, sets `ENVIRONMENT=production`, `ALLOW_DEV_OAUTH=false`, `APP_BASE_URL`, `BACKEND_BASE_URL`, and `CORS_ALLOWED_ORIGINS`, and generates strong persistent `JWT_SECRET_KEY` / `API_AUTH_KEY` values inside `/app/data/sessions/` if omitted from Space Secrets.

---

## 2. 3-Step Public Deploy

### Step 1: Create a Docker Space on Hugging Face
1. Open https://huggingface.co/new-space
2. **Space name:** e.g. `amra-research-agent`
3. **Select the Space SDK:** Choose **Docker** -> **Blank**
4. **Space hardware:** **CPU basic · 2 vCPU · 16 GB RAM · Free**
5. Click **Create Space**.

### Step 2: Push This Repository to the Space
Run in your local `MCP project` folder (or sync from GitHub):

```powershell
git remote add hf https://huggingface.co/spaces/<YOUR_HF_USERNAME>/amra-research-agent
git push hf main
```

*(When prompted for password, paste a Hugging Face **Write** access token from https://huggingface.co/settings/tokens.)*

### Step 3: Add Your Free LLM Key in Space Settings
1. Open your Space → **Settings** → **Variables and secrets**.
2. Click **New secret** and add at least one free-tier LLM key:
   - `GEMINI_API_KEY` (from https://aistudio.google.com/api-keys), **or**
   - `GROQ_API_KEY` (from https://console.groq.com/keys) + Variable `MODEL_PROVIDER=groq`.
3. Optional: also set fixed `JWT_SECRET_KEY` (64+ hex chars) and `API_AUTH_KEY` in **Variables and secrets** so login tokens survive Space container rebuilds.
4. Optional for permanent user history across Space restarts/rebuilds: set `DATABASE_URL` to a free PostgreSQL database URL (e.g., Neon or Supabase).

Hugging Face builds the container and serves your live public HTTPS app at:

```text
https://<YOUR_HF_USERNAME>-amra-research-agent.hf.space
```

---

## 3. Also Works on Render / Railway

The same root [`Dockerfile`](./Dockerfile) and [`deploy/start_single_container.sh`](./deploy/start_single_container.sh) work directly as a single Docker Web Service on **Render** or **Railway** (automatic `$PORT` detection plus `RENDER_EXTERNAL_URL` / `RAILWAY_PUBLIC_DOMAIN`).

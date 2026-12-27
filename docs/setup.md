# Local development and integration

## Local Setup Instructions

### 1. Prerequisites

- Python 3.12+ (CI and the API/worker images use Python 3.12)
- Node.js 22 (CI uses 22.23.5) and npm
- Git, Docker for actual worker sandbox execution, and a GitHub token with the necessary repository and workflow permissions.
- Groq API credentials and a publicly reachable API callback URL for hosted GitHub Actions workers.

**Required Tools Installation:**
Install Docker and Git on a machine that runs the worker. The worker workflow pulls the pinned sandbox image from GitHub Container Registry; the image includes Python, Node.js, Go, Rust with Cargo and Clippy, Java, Maven, Gradle and scanners. Local API/frontend development does not require installing repository scanners directly on the API host. For local sandbox work, use the image and verification workflow in [sandbox/](../sandbox/).

### 2. Clone & Backend Setup

```bash
git clone https://github.com/udarshcodes/codesentinel.git
cd codesentinel/backend

python3.12 -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate
python -m pip install -r requirements.txt
# Worker development/tests additionally require:
python -m pip install -r requirements-worker.txt uv
```

### 3. Frontend Setup

```bash
cd ../frontend
npm ci
```

### 4. Environment Variables

Create a `.env` file in the `backend/` directory (see [`backend/.env.example`](../backend/.env.example)):
```env
# Required for AI analysis: configure one or more unified Groq keys
GROQ_API_KEY_1=gsk_your_key_1
# GROQ_API_KEY_2=...
# GROQ_API_KEY_3=...
# GROQ_API_KEY_4=...
# GROQ_API_KEY_5=...
# GROQ_API_KEY_6=...
# Alternatively GROQ_API_KEY accepts comma-separated keys

# Optional: configured daily token budget per key (default 500000)
# GROQ_TOKENS_PER_KEY=500000
# Optional legacy emergency key, if explicitly configured
# GROQ_EMERGENCY_KEY=gsk_emergency_key

# Required for dispatch; worker also needs appropriate GitHub access
GITHUB_TOKEN=ghp_your_personal_access_token
WORKER_REPO=udarshcodes/codesentinel

# Required for authenticated worker callbacks (match the GitHub secret)
WORKER_WEBHOOK_SECRET=your_worker_secret_here

# A hosted worker cannot reach localhost; use your public callback URL
BACKEND_URL=https://your-public-backend.example

# Required for the admin dashboard
ADMIN_SECRET=your_strong_admin_secret

# Optional storage paths
TEMP_REPO_PATH=/tmp/repos
CHROMA_PERSIST_PATH=./chroma_data
# DB_PATH=./codesentinel.db

# Optional: CORS allowed origins
CORS_ORIGINS=http://localhost:5173,http://localhost:3000

# Optional: key exhaustion alert webhook
# ALERT_WEBHOOK_URL=https://hooks.slack.com/services/your/webhook/url

# Required for signed webhooks in production
GITHUB_WEBHOOK_SECRET=your_github_webhook_secret

# Development defaults to SQLite. Production requires PostgreSQL.
ENVIRONMENT=development
# DATABASE_URL=postgresql://user:password@host:5432/codesentinel
```
1. In the worker repository, configure Actions secrets referenced by [`worker.yml`](../.github/workflows/worker.yml): the Groq keys, `WORKER_GITHUB_TOKEN`, matching `WORKER_WEBHOOK_SECRET`, and PostgreSQL `DATABASE_URL` for the production-mode worker. Set `SONAR_TOKEN` only if configuring the optional Sonar integration.
2. Use the same durable PostgreSQL database for production worker key-state accounting and API job state. Set `ENVIRONMENT=production` on the deployed API and configure its webhook secrets. Use a digest-pinned `SANDBOX_IMAGE` for any production worker execution. Never put real secrets in the repository.
3. For a separately hosted frontend, set its build-time `VITE_API_URL` to the deployed API origin; the local Vite proxy defaults to `http://localhost:8000`.

### 5. Run the Application

**Start the Backend (Terminal 1):**
```bash
cd backend
source venv/bin/activate
python main.py
# Runs Uvicorn on http://localhost:8000
```

**Start the Frontend (Terminal 2):**
```bash
cd frontend
npm run dev
# Runs Vite on http://localhost:5173
```

Navigate to `http://localhost:5173` to use the app. Running these two processes starts the control plane and interface, not a local LangGraph worker. Full analysis requires the configured GitHub Actions worker and a callback URL reachable from it. The API-hosted `/admin` requires its bundled build; during local development use the frontend's `/admin` route.

Run checks from the repository root with the backend virtual environment active: `python -m pytest backend/tests -q` (sandbox integration requires Docker and the configured image). For the frontend: `cd frontend && npm test && npm run lint && npm run build`. The repository contains 136 backend test modules and 14 frontend test files; CI also includes sandbox verification and production smoke/diagnostics workflows.

## CI/CD Integration (GitHub Webhooks)

CodeSentinel supports two integration paths: native GitHub webhooks and a drop-in GitHub Actions workflow. A native webhook to `https://your-api.example/api/v1/webhook/github` uses the matching `GITHUB_WEBHOOK_SECRET` and queues analysis for pushes to main/master and Pull Requests opened or synchronized.

**Setup Instructions:**
1. Navigate to your target repository on GitHub.
2. For a native webhook, go to **Settings** → **Webhooks** → **Add webhook**. Use the full API endpoint above, application/json content type, and the matching secret; select push and pull request events.
3. For the workflow integration instead, go to **Settings** → **Secrets and variables** → **Actions** → **New repository secret**. Set `CODESENTINEL_API_URL` to the public API origin (not the full webhook path).
4. Copy [`ci-cd-template/.github/workflows/codesentinel.yml`](../ci-cd-template/.github/workflows/codesentinel.yml) into the target repository's `.github/workflows/` directory.

The workflow submits analysis through `/api/analyze` and posts a PR submission receipt with the task ID and workflow link. It deliberately does not publish viewer or approval credentials or a live telemetry link; submission does not establish a successful scan or repair. The native webhook returns a task receipt. These are alternative triggers, so avoid configuring both for the same event unless duplicate submissions are intended.

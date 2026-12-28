<div align="center">
  <br />
  <a href="https://github.com/udarshcodes/codesentinel" style="text-decoration: none;">
    <img src="frontend/public/logo.jpg" alt="CodeSentinel Logo" width="120" height="120" style="border-radius: 50%;" />
    <br />
    <img src="https://readme-typing-svg.demolab.com?font=Fira+Code&weight=700&size=45&pause=1500&color=00D2FF&center=true&vCenter=true&width=1000&height=120&lines=CodeSentinel;Autonomous+AI+Code+Remediation;Stop+drowning+in+alerts;Automate+your+remediation" alt="CodeSentinel Typing SVG" />
  </a>
  <br />
  <h3><a href="https://salmon-ground-0362fac00.7.azurestaticapps.net/">Live Demo Available Here</a></h3>
</div>

---

## Problem Statement

### Alert Fatigue Is Killing Your Codebase

Today's modern CI/CD pipelines are exceptional at finding problems and almost useless at solving them. Every commit triggers a fresh wave of SAST warnings, dependency CVEs, and lint failures that pile up faster than any team can review them. Developers stop reading the alerts. Security debt compounds quietly in the background until it becomes a breach.

**This leads to:**
- Backlogs of unresolved vulnerabilities that nobody has time to investigate.
- Critical fixes delayed for weeks because triage requires deep repo context.
- Inconsistent patches when different engineers fix the same class of bug differently.
- Growing distance between detection tooling and the people who can actually act on it.

---

## Solution

> The problem isn't that scanners don't find the bugs.
> It's that finding a bug and fixing it correctly are two completely different jobs.

**CodeSentinel** is an AI-driven repository analysis and remediation pipeline that combines deterministic scanning, repository-wide context, and nine specialized LangGraph agent nodes. It investigates findings, plans repairs, applies patches, runs available builds and tests inside isolated containers, rechecks security, and proposes GitHub pull requests for human review.

CodeSentinel distinguishes successful execution from verified remediation: unsupported or unsafe fixes, failed scans, missing test evidence, unresolved findings, and failed PR creation can lead to `NEEDS_REVIEW`. Repairs are constrained to the authorized finding scope; known manual-review findings are protected from unrelated automatic edits, and a manual security finding is not considered resolved just because a later scan no longer reports it. New finding statuses distinguish a passing mapped test (`Tests Passed`) from a finding whose contributing scans and validation provide current clearance (`Scan Cleared`). A `Deferred Cycle` means a fresh graph detects a structural dependency cycle but no matching eager-import cycle; it still requires review. A `Batch Fallback` means a compatibility-preserving batch repair left a residual diagnostic and also requires review. Material changes with incomplete verification may be submitted as draft PRs; clean repositories or runs without valid patches do not require a PR. High-risk repairs require approval. Nothing is automatically merged.

**Key Feature:** Multi-Repository wildcard execution can discover active repositories for a GitHub organization or user (e.g., `github.com/org/*`). Each repository receives its own task and viewer credential; a request exceeding 10 discovered repositories is rejected. For more details, see [PRODUCT.md](./PRODUCT.md).

---

## Tech Stack & Architecture

> **Note:** For deeper technical specifications, system architectural flows, and a comprehensive feature catalog, please refer to [PRODUCT.md](./PRODUCT.md).

### Architecture Overview (The Orchestrator Model)

**Why We Replaced the Monolithic Backend:**
Packaging language runtimes, compilers and scanners alongside a public API makes deployment and execution isolation more difficult. CodeSentinel separates API orchestration from repository-controlled execution.

**The Solution:**
The API manages durable jobs and dispatches ephemeral GitHub Actions workers; workers run repository-controlled scanners, builds and tests in a separate sandbox.

#### 1. The Lightweight Orchestrator (Backend)

- **Single Source of Truth:** FastAPI manages job state, authenticated callbacks, approval cycles, view credentials, and ordered event records.
- **Database Strategy:** SQLite is the default for local development and tests. PostgreSQL via `DATABASE_URL` is required when `ENVIRONMENT=production`; transactions and row locks protect concurrent transitions, while migrations initialize and evolve the schema.
- **Lightweight API Container:** A multi-stage Docker image uses Python 3.12, includes a built React admin UI and ChromaDB's embedding model, and leaves repository scanners and language toolchains to the worker sandbox. The Azure Container Apps deployment workflow verifies the deployed application revision.
- **Persistent Streams:** SSE reads ordered committed database events using sequence IDs; in-process notifications are bounded wake-ups, and polling recovers cross-process writes. The job snapshot and cursor are read consistently, while the frontend rejects stale snapshots and isolates replay cursors by task.
- **Recovery:** A periodic scheduler recovers stale `STARTING` workers and dispatch claims using heartbeat/lease fencing; delayed dispatch failures cannot overwrite newer attempts. Repository revisions are resolved to a full commit SHA before dispatch, and workers must report the pinned revision. Approval and LLM-capacity pauses persist state for later worker attempts.

#### 2. The Ephemeral Worker (GitHub Actions)

- **Why GitHub Actions Worker?** The API invokes `worker.yml` using workflow dispatch. Each attempt receives a task ID, target repository, commit SHA where available, backend callback URL and attempt ID. The release can pin the application revision; the worker verifies sandbox readiness and reports failures to the API.
- **Agent Mesh (`backend/agents/`):** Nine LangGraph nodes run repository mapping, dependency analysis, static analysis, investigation, planning, generation, validation, security verification and PR authoring. The orchestrator controls conditional retries and resume entry points; recovery reconstructs the workspace and reapplies persisted patches.
- **LangGraph & ChromaDB:** Workers hydrate state and query repository-scoped verified-fix memory through authenticated callbacks. Durable database job snapshots are the source for rehydrating ChromaDB after API replacement.
- **Hardened Sandbox:** Repository-controlled execution uses a digest-pinned Docker image in production, with restricted privileges, bounded resources, offline execution by default, and separately prepared dependencies.

### Frontend

- **React 18.2 & Vite 8:** React UI with a Vite development proxy and static production build; Tailwind CSS 3.4, Lucide icons and a diff viewer.
- **Tailwind CSS:** Responsive landing page, pipeline dashboard, light/dark theme, category-filtered findings, confidence score, diffs, approval modal, LLM waiting state and PR outcome. The landing hero includes an animated 2D fallback when WebGL is unavailable or the 3D scene fails.
- **Context API & Custom Hooks:** SSE replay, hydration, polling fallback, session restoration and task/cycle-scoped credentials in session storage. The admin dashboard is also served on the API origin for first-party session cookies.

### Tooling

- **SAST Runners & Analyzers:** Semgrep, Bandit, Flake8, Pylint, project-aware ESLint, Go Vet, Cargo Clippy and opt-in SonarQube. Custom checks cover N+1 patterns, resource leaks, evidence-gated ReDoS, duplicate code, circular dependencies, long methods, conservative dead-code detection, parsed CSS quality checks, HTML quality, hardcoded secrets and literal credential fallbacks. AST-backed Python credential checks flag literal environment-variable defaults without copying values into findings, and report credential-file paths only when use is limited to direct read/existence checks. Scan-clearance evidence is tracked per finding and requires the relevant scans to have covered the source. CSS unused-class findings are limited to statically analyzable HTML; dynamic frameworks and incomplete coverage disable that heuristic. Bandit B311 sampling findings stay blocking unless narrow local source, consumer and mocked draw-count evidence supports an advisory classification; the finding remains visible and evidence is rechecked after repair. Coverage depends on language, tooling and project configuration; failed or unavailable scans are reported rather than treated as clean.
- **Dependency & Registry Checks:** OSV.dev advisory queries and registry lookups across npm, PyPI, Maven Central, Go Proxy and Crates.io; npm lockfile-aware version resolution, Python pyproject/requirements parsing, and compatibility-checked upgrade candidates. Unsupported upgrades remain advisory-only. Maven timestamp or qualifier versions that cannot be safely ordered are reported as comparison coverage gaps, not assumed to be newer releases.
- **Dependency Repair & Validation:** Read-only baseline tests cover detected Python, Node.js, Go and Rust projects plus detected standalone Java test mains; explicit TypeScript `tsc --noEmit` builds are tracked as compiler evidence, with supported diagnostics mapped to implementation symbols. Independent test suites still run when a project build fails, while the failed build keeps overall validation blocked. Ambiguous failures remain review diagnostics. Test-suite status checks distinguish passing, failing, skipped, empty and missing coverage so an absent or skipped suite is not reported as a clean pass. Test source files, inline contracts and executable test configuration are protected during repair. A missing JavaScript string-method invocation is repaired only for a narrow whitelist with a matching literal Node assertion. Test-backed Python batch repairs use an existing project API and preserve adapter fallback behavior; unsupported imports are rejected. Narrow source/test-backed repairs cover Python, JavaScript, Go, Rust and Java, with guards against weakened tests, scanner suppression and destructive DOM clearing. Resource checks use ownership evidence for Java resources and JavaScript listeners/timers; Go cleanup is credited only on a known success path, while conditional or delayed cleanup remains for review. Corroborating unused-code evidence can be grouped while retaining scanner reports. Narrow contract-backed fixes include percentage arithmetic that preserves existing rounding behavior and a Go file-read repair that preserves partial data returned with an error. On explicit uv resolver conflicts, dependency recovery may retry a bounded batch of 2–4 freshly authorized pins, keep a replayable lock journal, and roll back on infrastructure errors; rejected or unresolved pins remain for review. Role-predicate repairs are restricted, test-mapped and approval-gated. Validation records actual dependency-install and final-lock verification evidence: npm installation runs without lifecycle scripts and checks copied input hashes; uv runs `uv lock --check` against the final sanitized manifest and lock, recording their digests. Python requirements already satisfied by the pinned image are distinguished from wheel-resolution/install evidence. Validation separates code/test, dependency, infrastructure and missing-evidence outcomes. When the applied workspace passes but some repairs remain unresolved, the pipeline can still run security verification and send material changes for review. Repairs invalidate prior security evidence so stale scan results cannot verify new edits.
- **PyGithub & Git:** Permission checks, fork/branch management and draft/regular PR creation using a separate trusted workspace; the PR base follows the analyzed commit (default branch when matching, otherwise exactly one matching live branch), is rechecked before opening, and is recorded in the PR description. A durable exclusive publication reservation is acquired before push; ambiguous pushes are not automatically replayed. Patch text, changed files and required lockfiles are verified before pushing.
- **Pure Python Patch Engine:** Parses the complete Search/Replace protocol before applying any block; malformed or trailing content rejects the proposal atomically. Path checks and structured validation reject unsafe or ambiguous changes, and final plain JavaScript files receive actual Node syntax checks.
- **LLM & Context:** Groq routing across GPT-OSS-20B, GPT-OSS-120B and Qwen 3.6 27B, shared database-backed key budgets, AST import graph, context pruning, prompt/response caching and verified-fix retrieval.

### Observed Infrastructure Cost

The separation of the lightweight API from ephemeral GitHub Actions workers keeps repository execution off the always-available control plane. The following production cost snapshot uses actual Azure Cost Management expenditure and recorded repository analysis jobs, rather than a synthetic pricing estimate.

> **₹34.26 ($0.363) per recorded scan on average** across 116 analysis jobs from October to December 2026, based on the billing and job records available on 28 December 2026.

| Billing period | Recorded scan jobs | Net Azure expenditure | Average Azure cost per job |
|----------------|------------------:|----------------------:|---------------------------:|
| October 2026 | 42 | ₹1,068.35 ($11.13) | ₹25.44 |
| November 2026 | 24 | ₹1,176.06 ($12.35) | ₹49.00 |
| December 2026 (to 28 Dec) | 50 | ₹1,730.21 ($18.62) | ₹34.60 |
| **Total** | **116** | **₹3,974.62 ($42.10)** | **₹34.26** |

**Methodology:** Net Azure expenditure divided by the number of distinct recorded repository analysis jobs in the corresponding month. The December average across the 45 jobs marked `COMPLETED` or `NEEDS_REVIEW` was ₹38.45 per job; those statuses do not necessarily imply that every finding was repaired or verified.

**Scope and limitations:** This is an allocated infrastructure average, including idle hosting and unsuccessful or unfinished jobs, not a measured marginal cost or a per-scan pricing guarantee. It assumes the exported Azure expenditure is attributable to CodeSentinel. Separately billed Groq, Neon and GitHub Actions usage is excluded. July expenditure is excluded because matching scan records were unavailable. December is a partial-month snapshot; future costs depend on workload, platform usage and pricing.

---

## Data Flow

```mermaid
graph TD
    A[User Submits Repo URL] -->|POST /api/v1/analyze| B(FastAPI Orchestrator)
    B -->|Persist task and event state| C[(SQLite local / PostgreSQL production)]
    B -->|GitHub workflow dispatch| D[Ephemeral Python Worker]

    subgraph Ephemeral Worker
    D --> E[LangGraph Execution]
    E --> F[Repo Mapper, Dependency Analyzer and Static Analysis]
    F --> G[Bug Investigator]
    G --> P[Repair Planner]
    P -->|Low risk or approved| H[Code Generator]
    P -->|High risk: persist approval cycle| B
    H --> I[Validator]
    I -->|Retryable failure| H
    I -->|Validation passes| S[Security Verifier]
    S -->|Retryable finding| H
    S -->|Verified or retries exhausted| J[PR Author]
    I -->|Unresolvable or no evidence| J
    end

    J -->|Regular or draft PR when material changes exist| K[GitHub API]
    D -.->|Signed state, events and heartbeats| B
    B -.->|Authorized snapshot and SSE replay| L(Frontend Dashboard)
    L -->|Cycle-scoped approval decision| B
    D -.->|Verified fix memory query| B
    C -->|Verified fix records| M[(ChromaDB)]
    M -.->|Repository-scoped retrieval| B
```

---

## Local Setup Instructions

### 1. Prerequisites

- Python 3.12+ (CI and the API/worker images use Python 3.12)
- Node.js 22 (CI uses 22.23.5) and npm
- Git, Docker for actual worker sandbox execution, and a GitHub token with the necessary repository and workflow permissions.
- Groq API credentials and a publicly reachable API callback URL for hosted GitHub Actions workers.

**Required Tools Installation:**
Install Docker and Git on a machine that runs the worker. The worker workflow pulls the pinned sandbox image from GitHub Container Registry; the image includes Python, Node.js, Go, Rust with Cargo and Clippy, Java, Maven, Gradle and scanners. Local API/frontend development does not require installing repository scanners directly on the API host. For local sandbox work, use the image and verification workflow in [sandbox/](./sandbox/).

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

Create a `.env` file in the `backend/` directory (see [`backend/.env.example`](./backend/.env.example)):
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
1. In the worker repository, configure Actions secrets referenced by [`worker.yml`](./.github/workflows/worker.yml): the Groq keys, `WORKER_GITHUB_TOKEN`, matching `WORKER_WEBHOOK_SECRET`, and PostgreSQL `DATABASE_URL` for the production-mode worker. Set `SONAR_TOKEN` only if configuring the optional Sonar integration.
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

Run checks from the repository root with the backend virtual environment active: `python -m pytest backend/tests -q` (sandbox integration requires Docker and the configured image). For the frontend: `cd frontend && npm test && npm run lint && npm run build`. The repository contains 150 backend test files and 13 frontend test files; CI also includes sandbox verification and production smoke/diagnostics workflows.

---

## API Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/api/analyze` (or `/api/v1/analyze`) | Queues a GitHub repo or wildcard (up to 10 active repos); accepts optional `commit_sha` and returns `task_id`, `view_token` and per-repository `tasks`. Rate limited to 2/minute. |
| `GET` | `/api/v1/job/{task_id}/view` | Authorized job snapshot, agent history and last event sequence; requires Bearer view token. |
| `GET` | `/api/v1/job/{task_id}/stream-capability` | Exchanges Bearer view token for a short-lived, single-use SSE capability. |
| `GET` | `/api/stream` (or `/api/v1/stream`) | Streams ordered events with `task_id`, `capability` and optional `last_event_id` (or Last-Event-ID header). |
| `POST` | `/api/v1/job/{task_id}/issue-approval-token` | Mints a task/fix/cycle-scoped credential for the current pending approval; requires Bearer view token. |
| `POST` | `/api/v1/job/{task_id}/recover-credential` | Recovers a lost approval credential for the active fix/cycle with an authorized viewer. |
| `POST` | `/api/approve/{task_id}` (or `/api/v1/approve/{task_id}`) | Resolves approval with decision, approval token, fix ID and approval cycle ID; approved tasks can be redispatched, rejection ends in review. |
| `POST` | `/api/v1/job/{task_id}/retry-pr` | One-shot authorized retry only for an explicitly safe preflight publication failure on the original pinned commit; ambiguous pushes are not retried automatically. |
| `GET/POST` | `/api/v1/job/{task_id}/state` | Signed worker-only state hydration/persistence using active attempt identity. |
| `POST` | `/api/v1/job/{task_id}/event`, `/heartbeat`, `/llm-exhaustion`, `/fix-memory/query` (same job prefix) | Signed worker-only event, heartbeat, capacity-wait and repository-scoped RAG callbacks. |
| `POST` | `/api/webhook/github` (or `/api/v1/webhook/github`) | Accepts signed GitHub push (main/master) and PR opened/synchronize events; production requires HMAC verification. |
| `GET` | `/health`, `/live`, `/ready`, `/metrics` | Health, liveness, database/configuration readiness and process metrics. |
| `POST` | `/api/v1/admin/login`, `/api/v1/admin/logout` | Creates/revokes database-backed administrator session using trusted origin checks. |
| `GET` | `/api/v1/admin/telemetry` | Protected admin metrics and reported worker token/cache usage (latest 100 job snapshots); requires admin_session cookie. |

The public viewer/approval endpoints and worker endpoints serve different authorization purposes. A task ID alone does not grant access.

---

## CI/CD Integration (GitHub Webhooks)

CodeSentinel supports two integration paths: native GitHub webhooks and a drop-in GitHub Actions workflow. A native webhook to `https://your-api.example/api/v1/webhook/github` uses the matching `GITHUB_WEBHOOK_SECRET` and queues analysis for pushes to main/master and Pull Requests opened or synchronized.

**Setup Instructions:**
1. Navigate to your target repository on GitHub.
2. For a native webhook, go to **Settings** → **Webhooks** → **Add webhook**. Use the full API endpoint above, application/json content type, and the matching secret; select push and pull request events.
3. For the workflow integration instead, go to **Settings** → **Secrets and variables** → **Actions** → **New repository secret**. Set `CODESENTINEL_API_URL` to the public API origin (not the full webhook path).
4. Copy [`ci-cd-template/.github/workflows/codesentinel.yml`](./ci-cd-template/.github/workflows/codesentinel.yml) into the target repository's `.github/workflows/` directory.

The workflow submits analysis through `/api/analyze` and posts a PR submission receipt with the task ID and workflow link. It deliberately does not publish viewer or approval credentials or a live telemetry link; submission does not establish a successful scan or repair. The native webhook returns a task receipt. These are alternative triggers, so avoid configuring both for the same event unless duplicate submissions are intended.

---

## Security Considerations

1. **Deterministic Patching:** Structured Search/Replace checks and safe filesystem operations constrain patch application. Unsupported, invalid or ambiguous changes can be rejected, and dependency changes are rolled back when required lockfile synchronization fails.
2. **Ephemeral Branching & Sandboxing:** In production, repository-controlled scanners, builds and tests use a digest-pinned Docker image with memory/process limits, dropped capabilities, no-new-privileges, a read-only container root and offline execution by default. Docker cleanup is bounded and retried; if removal or process reaping cannot be confirmed, the run reports an error and cannot supply passing test evidence. The temporary repository mount is writable for builds/repairs; restricted dependency preparation uses isolated workspaces. SonarQube is optional and needs operator configuration.
3. **Secret Management & Transport:** Git credentials are injected through isolated subprocess environment configuration (`http.extraHeader`), not tokenized remote URLs. Sandbox commands do not receive worker secrets. Viewer and approval credentials are scoped and stored in session storage; SSE capabilities are single-use and scrubbed from access logs. Admin cookies are HttpOnly and Secure in production.
4. **Input Validation:** GitHub HTTPS URLs and supplied commit SHAs are validated for analysis requests. Safe path traversal and symlink checks limit repository filesystem access; untrusted Git hooks are disabled. PR authoring uses a fresh trusted checkout, replays patches and checks the actual diff/base commit.
5. **Approval State Integrity:** Decisions require a valid, expiring task/fix/cycle-bound approval credential; view tokens may mint/recover current credentials but do not directly approve. Approval and worker state mutations are fenced by persisted job state. Rejection ends the job in review.
6. **Transactional Event Consistency:** Database transactions (SQLite exclusive transaction or PostgreSQL row locking) protect state transitions. Worker HMACs cover method, path, task, timestamp, attempt, commit, repo and body; stale attempts are rejected. Publication uses a durable exclusive reservation before push, and completion must match its reservation ID. Events are persisted before notification; ordered database replay, bounded polling and task-scoped frontend cursors help clients recover from disconnects.
7. **Rate Limiting & Anti-Brute Force:** SlowAPI limits analysis, credential issuance/recovery, PR retries and admin login/telemetry. Explicit CORS/admin-origin checks, database-backed sessions, production webhook secrets, and bounded scanner outputs provide additional defenses. These measures reduce risk, but do not establish complete security or guarantee every repair is correct.

---

## Project Structure

```text
codesentinel/
├── .github/workflows/           # Project deployment & worker workflows
│   ├── azure-static-web-apps-*.yml  # Azure Static Web Apps deployment
│   ├── codesentinel-api-*.yml       # Azure Container Apps API deployment
│   ├── sandbox.yml                  # Docker sandbox image build workflow
│   ├── worker.yml                   # Ephemeral LangGraph worker dispatch
│   ├── ci.yml                       # Backend and frontend application checks
│   ├── production-smoke.yml         # Manual deployed application smoke checks
│   └── production-diagnostics.yml   # Production diagnostic workflow
├── backend/
│   ├── main.py                  # FastAPI entry point & lifespan manager
│   ├── state.py                 # Process metrics and SSE broadcast helpers
│   ├── orchestrator.py          # LangGraph state machine
│   ├── worker.py                # Standalone LangGraph agent worker execution
│   ├── config.py                # Environment & LLM key rotation pool
│   ├── limiter.py               # SlowAPI rate limiter instance
│   ├── Dockerfile               # Backend container image
│   ├── requirements.txt         # Core dependencies
│   ├── requirements-worker.txt  # Worker dependencies
│   ├── .env.example             # Environment variable template
│   ├── api/
│   │   ├── routes.py            # POST endpoints (analysis initiation, approvals, webhooks)
│   │   ├── sse.py               # SSE streaming endpoint for pipeline observability
│   │   ├── job_manager.py       # Database interface for job state persistence
│   │   ├── db.py                # Database abstraction layer (SQLite/PostgreSQL)
│   │   └── worker_auth.py       # Worker-to-Orchestrator HMAC signature verification
│   ├── agents/                  # LangGraph Node Actors
│   │   ├── repo_mapper.py       # Builds LLM architectural map of target repo
│   │   ├── dependency_analyzer.py # Identifies outdated packages and CVEs (PyPI/npm/Maven/Go)
│   │   ├── static_analysis.py   # Multilanguage SAST, quality, security and performance checks
│   │   ├── bug_investigator.py  # LLM RAG root-cause analysis
│   │   ├── repair_planner.py    # Formulates fixes & requests human approval
│   │   ├── code_generator.py    # Generates Search/Replace blocks
│   │   ├── validator.py         # Pre-test build verification & dynamic test suite execution
│   │   ├── security_verifier.py # Re-runs static analysis and relevant dependency checks
│   │   └── pr_author.py         # Trusted Git workspace, material diffs and regular/draft PRs
│   ├── models/
│   │   └── pipeline_state.py    # Strictly typed state schema
│   ├── tests/                   # 150 backend test files (unit, regression and integration)
│   ├── tools/
│   │   ├── llm_router.py        # Multi-tier LLM routing with token budgets
│   │   ├── key_dispatcher.py    # Round-robin API key rotation with daily budgets
│   │   ├── auth.py              # Worker-to-Orchestrator HMAC auth client
│   │   ├── patch_applier.py     # Pure Python search & replace patch engine
│   │   ├── github_client.py     # PyGithub abstraction layer
│   │   ├── vector_store.py      # Repository-scoped ChromaDB retrieval
│   │   ├── osv_client.py        # OSV.dev vulnerability batch query client
│   │   ├── maven_versions.py    # Conservative Maven release comparison
│   │   ├── safe_path.py         # Directory traversal prevention utility
│   │   ├── safe_repo.py         # Safe filesystem operations for repo access
│   │   ├── subprocess_runner.py # Async safe subprocess executor
│   │   ├── sandbox_runner.py    # Docker sandbox execution engine
│   │   ├── test_evidence.py     # Read-only baseline suites and symbol-grounded failure evidence
│   │   ├── css_analysis.py      # Parsed, conservative CSS quality checks
│   │   ├── credential_evidence.py # Literal secret and password fallback checks
│   │   ├── finding_identity.py  # Stable scanner identity and deduplication
│   │   ├── python_batch_evidence.py # Test-backed Python batch loading repairs
│   │   ├── python_import_guard.py # Rejects unsupported new Python imports
│   │   ├── repair_scope.py      # Protects manual-review and unapproved repair scopes
│   │   ├── contract_repairs.py  # Narrow source-backed, contract-preserving repairs
│   │   ├── finding_verification.py # Per-finding post-repair scan evidence
│   │   ├── batch_compatibility.py # Preserves adapter fallback in batch repairs
│   │   ├── go_scan_evidence.py   # Limits Go vet coverage to listed package files
│   │   ├── resource_evidence.py  # Ownership-aware Java and JavaScript cleanup checks
│   │   ├── role_policy.py        # Test-mapped, approval-gated role predicate repair
│   │   ├── test_suite_status.py  # Classifies test results and missing coverage
│   │   ├── verification_report.py # Summarizes residual findings and rejected attempts
│   │   ├── random_context.py    # Narrow local evidence for sampling classifications
│   │   ├── regex_evidence.py    # Evidence-gated literal Python regex checks and repairs
│   │   ├── confidence_calc.py   # Unified 4-part confidence score engine
│   │   ├── knowledge_graph.py   # AST import dependency graph & circular cycle detector
│   │   ├── context_cache.py     # In-memory LRU session cache for repo context
│   │   ├── context_pruner.py    # AST-aware function extraction & diff pruning
│   │   ├── response_cache.py    # LLM response LRU cache with disk persistence
│   │   ├── prompt_cache.py      # Version-controlled system prompts
│   │   ├── fix_memory.py        # Rehydrate verified fix records from job snapshots
│   │   ├── dependency_transaction.py # Dependency repair rollback
│   │   ├── npm_lock_repair.py   # Synchronize npm lockfiles
│   │   ├── uv_lock_repair.py    # Synchronize uv lockfiles
│   │   ├── node_dependencies.py # Restricted npm dependency preparation
│   │   ├── project_dependencies.py # Restricted Python wheel preparation
│   │   ├── python_runtime.py    # Trusted declared Python runtime preparation
│   │   ├── eslint_scan.py       # Project-aware ESLint scanning
│   │   ├── remediations.py      # Deterministic supported code/dependency repairs
│   │   ├── pipeline_outcome.py  # Completion vs review outcome
│   │   ├── worker_usage.py      # Cumulative worker usage snapshots
│   │   ├── release_probe.py     # Deployed revision and admin checks
│   │   └── worker_failure_callback.py # Signed startup/workflow failure reporting
├── ci-cd-template/              # Drop-in automation scripts for target repos
│   └── .github/workflows/       
│       ├── codesentinel.yml     # GitHub webhook CI/CD reference config
│       └── azure-container-apps.yml # Azure Container Apps deployment
├── sandbox/                     # Docker sandbox for untrusted code execution
│   ├── Dockerfile               # Sandbox container image (memory-bounded, capabilities dropped)
│   ├── requirements.in          # Sandbox dependency inputs
│   ├── requirements.txt         # Pinned scanner/runtime dependencies
│   ├── rules/security.yaml      # Bundled Semgrep rules
│   └── scripts/                 # Sandbox capability verification
├── scripts/
│   ├── setup.sh                 # Environment setup helper
│   ├── production_smoke.py      # Browser/API production smoke checks
│   └── test_clean_install.py    # Clean install checks
├── docker-compose.yml           # Multi-container orchestration configuration
├── nginx.conf                   # Reverse proxy routing configuration
└── frontend/
    ├── Dockerfile               # Frontend container image
    ├── index.html               # HTML entry point
    ├── package.json             # Scripts and dependencies
    ├── package-lock.json        # Locked npm dependencies
    ├── staticwebapp.config.json # Azure SPA navigation fallback
    ├── vite.config.js           # API proxy configuration
    ├── tailwind.config.js       # Tailwind CSS configuration
    ├── postcss.config.js        # PostCSS plugin configuration
    ├── eslint.config.js         # ESLint flat configuration
    └── src/
        ├── main.jsx             # React DOM root mount
        ├── index.css            # Global styles & Tailwind directives
        ├── App.jsx              # Main UI Shell
        ├── context/
        │   └── PipelineContext.jsx # Global Reducer for SSE event payloads
        ├── hooks/
        │   ├── usePipeline.js   # SSE connection management & auto-retry
        │   └── useApproval.js   # Async mutation hook for human intervention
        ├── services/
        │   ├── credentialStore.js # Task/cycle-scoped session credentials
        │   ├── analysisSession.js # Restore active session and selected task
        │   └── adminUrl.js      # API-origin admin route
        ├── utils/               # Pipeline progress calculation
        ├── __tests__/           # Frontend regression tests
        ├── pages/
        │   └── admin/
        │       └── AdminDashboard.jsx # System observability dashboard
        └── components/
            ├── dashboard/       # Pipeline UI components
            │   ├── ApprovalModal.jsx   # Human-in-the-loop approval dialog
            │   ├── ConfidenceScore.jsx # Pipeline confidence gauge
            │   ├── DiffViewer.jsx      # Side-by-side patch diff renderer
            │   ├── FindingsPanel.jsx   # SAST findings display panel
            │   ├── LLMWaitingState.jsx # LLM capacity waiting indicator
            │   ├── PRSummary.jsx       # Pull Request summary card
            │   ├── PipelineDashboard.jsx # Top-level dashboard layout
            │   ├── PipelineNav.jsx     # Pipeline navigation
            │   ├── PipelineView.jsx    # Real-time pipeline stage tracker
            │   └── ThemeToggle.jsx     # Dark/light mode switch
            └── landing/         # Landing page components
                ├── LandingPage.jsx     # Landing page layout
                ├── Navbar.jsx          # Navigation bar
                ├── Hero.jsx            # Hero section
                ├── ProblemSection.jsx   # Problem statement section
                ├── FeaturesSection.jsx  # Feature highlights
                ├── WorkflowSection.jsx  # Pipeline workflow visualization
                ├── AgentsSection.jsx    # Agent mesh overview
                ├── ArchitectureSection.jsx # Architecture diagram
                ├── MultiRepoSection.jsx # Multi-repo wildcard feature
                ├── GithubIntegration.jsx # GitHub webhook integration
                ├── SecuritySection.jsx  # Security features
                ├── SupportedLanguages.jsx # Language support grid
                ├── RepositoryAnalyzer.jsx # Repo analysis input
                ├── FinalCTA.jsx         # Call-to-action footer
                └── Footer.jsx          # Page footer
```

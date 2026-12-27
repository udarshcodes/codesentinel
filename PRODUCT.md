# CodeSentinel: Autonomous AI Vulnerability Remediation Pipeline

**Live Demo:** [https://salmon-ground-0362fac00.7.azurestaticapps.net/](https://salmon-ground-0362fac00.7.azurestaticapps.net/)

## 1. Executive Summary
CodeSentinel is an AI-driven vulnerability analysis and code remediation pipeline using nine specialized LangGraph agent nodes, tiered Groq LLMs, deterministic scanners and an isolated execution boundary. The system maps repositories, runs read-only baseline suites where supported, investigates findings using repository-scoped verified-fix retrieval and test evidence, plans and applies repairs, validates builds and available test suites, re-runs static and relevant dependency analysis, and proposes GitHub Pull Requests. Sensitive repairs require human approval, processed in approval cycles before generation resumes. Successful verification, review-required outcomes and infrastructure failures are distinguished explicitly; a finished analysis does not imply a verified fix, and PRs are not automatically merged.

## 2. Problem Statement
Modern CI/CD pipelines are effective at *detecting* issues through static application security testing (SAST), linting and dependency scanning, but remediation still requires understanding repository context, identifying compatible repairs and validating changes. Developers can face alert fatigue, growing technical debt and inconsistent fixes. Traditional AI coding assistants are often reactive, requiring manual prompts and localized context gathering. A repository-level asynchronous pipeline can coordinate those steps while retaining human oversight and evidence-based outcomes.

## 3. Solution Overview
CodeSentinel bridges the gap between detection and remediation. It accepts GitHub repositories or organization/user wildcards (up to 10 active repositories per request), runs a separate job for each target, and uses specialized agents at distinct phases of the remediation lifecycle:
1. **Contextual Mapping:** Clone and map the intended repository revision, including an AST/import dependency graph and LLM-synthesized repository context.
2. **Deep Investigation:** Combine dependency checks, static analyzers, custom detectors and LLM triage with Retrieval-Augmented Generation (RAG) against verified fixes from the same repository.
3. **Repair Planning:** Formulate prioritized fixes, exclude advisory-only findings from automated remediation, and request per-fix human approval for high-risk operations (e.g., authentication, database schema or cryptography changes).
4. **Code Generation:** Apply guarded Search/Replace patches and supported deterministic transformations. Coordinate dependency changes with npm/uv lockfiles and rollback if dependency synchronization fails.
5. **Validation:** Check syntax and material changes, prepare supported target runtimes/dependencies, execute applicable builds and test suites in the sandbox, and record diagnostics. Missing evidence, unavailable tooling or failed tests are not represented as proof of a verified repair.
6. **Security Verification:** Re-run static analysis, check remaining/new findings on modified files and applicable dependency advisories, and retry eligible repairs with structured failure context.
7. **PR Authoring:** Reapply changes in a separate trusted checkout and verify Git diff integrity before creating a regular or draft PR, subject to permissions and material changes. Unverified outcomes require review; no automatic merge occurs.

## 4. System Architecture

### 4.1 Component Breakdown
CodeSentinel uses a decoupled API, durable state store, ephemeral worker and hardened toolchain sandbox.

- **Frontend Visualization Layer (React + Vite + Tailwind):**
  React 18.2, Vite 8 and Tailwind CSS 3.4 provide the public landing page and pipeline dashboard. The UI displays per-repository jobs, agent stages, categorized findings, confidence evidence, source diffs, approval requests, capacity waits and PR outcomes. The landing hero falls back to an animated 2D scene when WebGL is unavailable or the 3D scene fails, with reduced-motion and static-poster handling. Context/reducer state and custom hooks support authorized snapshot hydration, SSE replay, reconnects, polling fallback, and active-analysis restoration using session storage.
  - *Admin Dashboard:* Available through the React app and bundled by the API Dockerfile at `/admin`. The API-origin admin route avoids third-party cookie dependency. Protected telemetry uses database-backed sessions, pipeline health and recent worker snapshots (latest 100 jobs), including per-agent reported calls/tokens and cache counters; unavailable per-key usage details are not fabricated.

- **API & Orchestration Layer (FastAPI + Database):**
  FastAPI is the authoritative control plane for job ingestion, state transitions, worker dispatch, callbacks, approvals and viewer access.
  - *Why the Monolithic Backend was Replaced:* Heavy repository scanners, language runtimes, builds and tests are separated from the API container. The Python 3.12 API Dockerfile bundles the React admin UI and Chroma embedding model, while worker toolchains live in a separate sandbox image.
  - *Why SQLite/PostgreSQL was Selected:* SQLite supports development/testing without a separate database. Production requires PostgreSQL via `DATABASE_URL`; database migrations, exclusive SQLite transactions or PostgreSQL row locks support durable concurrent state. Missing production database configuration is an error, not an automatic SQLite fallback.
  - *Why Backend is the Single Source of Truth:* Ordered events, job snapshots, worker attempts, viewer/approval credentials, admin sessions and shared LLM key state are persisted. SSE replays stored events; in-process notifications provide live updates. The scheduler dispatches eligible jobs and recovers stale attempts. Verified-fix snapshots rehydrate the ChromaDB index if the API filesystem is replaced.

- **Ephemeral Worker Layer (GitHub Actions):**
  - *Why GitHub Actions Worker was Chosen:* The API invokes `worker.yml` via workflow dispatch, passing repository identity, optional target commit, task ID, backend URL, worker attempt ID and release revision when configured. The worker uses signed callbacks and heartbeats; approval or LLM-capacity pauses persist state and exit, allowing later attempts to reconstruct the checkout and resume. Failures in startup/workflow execution have an authenticated reporting path.
  - *Agent Mesh (`backend/agents/`):* Nine specialized LangGraph nodes run in the worker; `orchestrator.py` defines entry points and conditional edges. Production sandbox execution requires an immutable digest and a working Docker daemon.
  - *Repo Mapper:* Clones/checks out the target revision, builds an import/relationship graph and synthesizes an architectural map and localized context.
  - *Dependency Analyzer:* Reads Python requirements/pyproject, npm manifests/lockfiles, Maven/Gradle, Go and Cargo dependency information; queries OSV and registries and marks unsupported or unverified upgrades for manual review.
  - *Static Analysis:* Combines language-specific tooling and custom security, quality, performance and functional checks; records scanner coverage and failure evidence.
  - *Bug Investigator:* Triages findings, preserves their identities, and retrieves verified repair context scoped to the current repository.
  - *Repair Planner:* Selects actionable repairs and classifies risk; approval is handled by persisted fix/cycle identities and the worker lifecycle.
  - *Code Generator:* Generates guarded Search/Replace patches, applies deterministic supported repairs and synchronizes existing npm/uv lockfiles with rollback on failure. Scoped patch guards protect manual-review and unapproved findings; test-backed Python batch fixes reuse existing APIs and unsupported new imports are rejected. Selected source/test-backed Python, JavaScript, Go, Rust and Java repairs preserve behavioral contracts, and scanner-suppression or destructive DOM-clearing changes are rejected. Narrow test-mapped role-predicate repairs require approval; pending high-risk approvals are processed sequentially before generation resumes.
  - *Validator:* Uses project-aware runtime/dependency preparation, syntax checks, applicable build commands and test suites. It attributes dependency preparation failures to relevant repairs where possible, distinguishes code, dependency-resolution and infrastructure failures, and clears stale security evidence after a new repair.
  - *Security Verifier:* Re-runs static analysis and applicable dependency checks. It evaluates security findings across the repository, relevant findings on changed files, scanner coverage, and unresolved manual security evidence; it does not treat disappearance from a scan as approval.
  - *PR Author:* Checks GitHub permissions, uses a fresh trusted workspace at the intended base, reapplies patches and computes actual changed files. Rejects unexpected diffs or stale locks, summarizes rejected attempts and post-repair diagnostics (distinguishing scan sites from unique findings), creates reviewable PR descriptions and marks incompletely verified material changes as draft.

- **Intelligent Tooling & Routing (`backend/tools/`):**
  Groq model tiering, JSON response handling, shared database-backed API-key rotation and budgets, token/caching telemetry, prompt and response cache, localized AST import graphs and context pruning support agent execution. The isolated Git, safe path and sandbox tools enforce repository boundaries. Dedicated runtime and dependency preparation supports ordinary PyPI wheels, compatible Python runtime selection, integrity-checked npm packages from the public registry (without install scripts), lock synchronization and rollback. More complex dependency layouts can require a prepared image or manual review.

## 5. Data Flow (System Telemetry)
Context is preserved in the typed `PipelineState` and durable job snapshots with ordered event sequences.
1. **Ingestion & Triggering:** Analysis requests validate GitHub URLs and optional commit IDs; the API creates a task UUID and view credential for each target and claims an attempt before dispatching `worker.yml`.
2. **Contextual Mapping:** The worker checks the sandbox, clones the intended revision, constructs the repository knowledge graph, and persists node results. Resume attempts reconstruct repository state, including persisted patches.
3. **Analysis Execution:** Dependency analysis queries OSV and registry data; static analysis runs applicable scanners (Semgrep, Bandit, Flake8, Pylint, project-aware ESLint, Go Vet, Cargo Clippy, optional SonarQube) plus custom detectors. Failures, timeouts and unavailable scan coverage are recorded.
4. **LLM Triage & Context Retrieval:** Bug investigation requests verified repair history through a signed, task-scoped API callback. The orchestrator derives repository-scoped ChromaDB context from previously validated durable job snapshots; findings are triaged for repair or manual review.
5. **Planning & Approval:** High-risk fixes enter `WAITING_FOR_APPROVAL` with authoritative fix and approval-cycle IDs. The authorized viewer issues or recovers an expiring credential; the approval mutation validates those identities and the token. Approval changes the task to `WAITING_FOR_DISPATCH` for a new attempt, while rejection ends it in `NEEDS_REVIEW`.
6. **Execution Loop:** Code generation patches files, supported dependency manifests and lockfiles. Validator prepares supported runtimes/dependencies, runs applicable builds and test suites, and distinguishes retryable code errors from infrastructure failures. Validation retries are bounded to three; LLM exhaustion can pause the job in `WAITING_FOR_LLM_CAPACITY` until capacity recovers.
7. **Security Verification Loop:** After successful validation, or when the applied workspace is valid but some repairs remain unresolved, the verifier runs full static analysis and applicable dependency checks. It checks security findings across the repository, other relevant findings on changed files, incomplete scanner coverage, and manual security findings that remain unresolved even if a later scan does not rediscover them. New repair edits invalidate prior verification evidence. Separate retry context and counts send only eligible, attributable failures back to generation (up to three retries); infrastructure or unmapped failures go to review.
8. **Commit & PR:** A fresh trusted checkout replays valid patch text and checks its actual diff, base commit and required lockfiles. Material changes can produce a regular or draft PR; rejected, empty or unsafe changes may not produce one. The terminal outcome records `COMPLETED`, `NEEDS_REVIEW` or `FAILED` rather than conflating execution with proven remediation.

## 6. Agent Pipeline Architecture
The LangGraph implementation uses a directed graph with bounded retry loops and durable resume entry points (nine agent nodes):

```text
[ START / RESUME ]
   │
   ▼
( Repo Mapper ) ──► ( Dependency Analyzer ) ──► ( Static Analysis )
                                                       │
                                                       ▼
                                            ( Bug Investigator )
                                                       │
                                                       ▼
                                             ( Repair Planner ) ──► [ High Risk: Await Approval ]
                                                       │                        │
                                            [Low Risk] │                        │ [Approved: Redispatch]
                                                       ▼                        ▼
                 ┌◄───────────────────────── ( Code Generator ) ◄┐ ◄────────────┘
                 │                                     │         │
           [ Retryable Validation Failure ]            ▼         │
                 │                               ( Validator )   │
                 └─────────────────────────────────────┤         │
                                                       │         │
                                              [ Validation Passed ]
                                                       │         │
                                                       ▼         │
                                            ( Security Verifier )┴─ [ Retryable Findings ]
                                                       │
                                            [ Verified / Retries Exhausted ]
                                                       │
                                                       ▼
                                                ( PR Author )
                                                       │
                                                       ▼
                                                    [ END ]
```

A rejected approval ends in `NEEDS_REVIEW`. Unresolvable validation, absent evidence or infrastructure failures route to review/PR handling without claiming verification. High-risk approvals are processed sequentially, and generation resumes after pending approvals are resolved. If LLM capacity is exhausted, state is persisted and the scheduler can start a fresh attempt; stale worker leases are fenced. The PR author may create a draft for material unverified changes, a regular PR for verified changes, or no PR when changes are absent or unsafe.

## 7. Feature Catalog & Technical Depth

### Dynamic Multi-Tier LLM Routing (`llm_router.py`)
CodeSentinel routes mapping/basic extraction to Tier 1 (`openai/gpt-oss-20b`) and complex reasoning/generation to Tier 2 (`openai/gpt-oss-120b`), with `qwen/qwen3.6-27b` as the configured fallback. It handles structured JSON responses, token accounting and cached responses. Provider errors and exhausted capacity are tracked and can suspend execution rather than endlessly retrying.

### Human-in-the-loop Approval Gate
`repair_planner.py` classifies sensitive repairs through model output and heuristic risk checks. The worker persists pending approval state, the fix and a unique approval-cycle ID, emits an approval event and terminates the attempt. An authorized viewer can issue a 15-minute task/fix/cycle-scoped credential, recover a lost credential with the current identities, and submit a decision. The orchestrator validates token, expiry, identities and state transactionally, invalidates resolved credentials and queues approved work for a fresh worker attempt. Rejected work ends in review. Session storage isolates the frontend credentials by task and cycle; snapshots and SSE restore approval context after reconnects.

### Code Quality & Performance Scans
`static_analysis.py` combines eight named external tools (Semgrep, Bandit, Flake8, Pylint, project-aware ESLint, Go Vet, Cargo Clippy and optional SonarQube) with specialized custom checks, including parsed CSS quality analysis. Sonar scanning is opt-in and requires operator-provided configuration. Findings carry categories such as `security`, `quality`, `performance` and `functional`; coverage is conditional, per-finding scan-clearance evidence is recorded for relevant covered sources, and scanner failure is not interpreted as an empty clean result.
- **Quality & Dead Code:** Long-method and duplicate-body checks, circular imports, hardcoded secrets and literal credential fallbacks, HTML quality and conservative unused-code detection across supported languages. CSS analysis parses rules and reports repeated selectors within the same cascade scope and excessive `!important` use. Unused simple class selectors are advisory and checked only when complete static HTML coverage is available. Literal Python regex checks are syntax-aware, and automatic ReDoS repair is limited to a narrow evidence-backed pattern. Circular-import deferral is limited to cases supported by repository evidence.
- **Performance & Leak Detection:** Heuristics for N+1 patterns in Python/JS/TS/Go/Rust/Java, unclosed resources, uncleaned JavaScript listeners/timers, and potentially inefficient regular expressions. Ownership evidence scopes Java and JavaScript cleanup findings; equivalent unused-code evidence may be grouped while retaining original scanner reports.
- **Dependency Intelligence:** OSV advisory queries and registry/version checks account for selected lockfile resolutions. Automated upgrade recommendations must have compatible verified candidates; unsupported or unresolved advisories remain visible for manual review. Deterministic fixes address selected known patterns; npm and uv lockfile repair and dependency rollback prevent committing incomplete dependency changes.

### Pre-Test Build Verification
`test_evidence.py` first runs detected Python, Node.js, Go and Rust baseline suites and detected standalone Java test mains read-only when the required dependencies/tooling can be prepared. It maps supported failures conservatively to local implementation symbols, enriches related scanner findings or adds functional findings when needed, and leaves ambiguous or unmapped failures as review diagnostics. `test_suite_status.py` classifies suite summaries and flags skipped, empty or missing project coverage so these states cannot appear as a clean pass. Test code and inline contracts are protected from repair changes. `python_batch_evidence.py` permits test-backed Python batch-loading changes using an existing source API while preserving adapter fallbacks; `python_import_guard.py` rejects new imports without source or dependency evidence. `contract_repairs.py` contains narrow source/test-backed Python, JavaScript, Go, Rust and Java repairs and rejects scanner-suppression or destructive DOM-clearing edits. Ownership-aware resource checks cover Java resources and JavaScript listeners/timers; `role_policy.py` limits test-mapped role-predicate fixes and requires human approval. `finding_verification.py` grants per-finding scan clearance only when validation and relevant scan coverage support it; `verification_report.py` reports residual findings, rejected attempts and coverage gaps. Dependency-resolution failures are linked to the repair that introduced them when the failure can be attributed. `validator.py` then checks generated changes and detects applicable project builds (e.g., npm build scripts, Maven, Gradle, Python packaging, Go and Cargo). It prepares supported project Python runtimes and ordinary PyPI wheel dependencies, and uses integrity-checked npm lockfiles to download packages without lifecycle scripts; unavailable or unsupported layouts may require operator-prepared environments. Builds/tests run in the sandbox with network disabled by default. Build failures, per-suite results, suite failures, infrastructure problems, unmapped baseline failures and missing test evidence are tracked separately; only attributable, retryable application-code failures should consume repair retries. Dependency synchronization failures restore the original dependency files.

### Targeted Security Retries
`security_verifier.py` reruns full static analysis after a validated workspace and checks applicable dependency advisories. It evaluates security findings across the repository and relevant non-quality findings on changed files, groups only known equivalent scanner reports, preserves related evidence, and reconciles previously classified manual security findings so scanner disappearance cannot silently clear them. Per-finding `Scan Cleared` status requires successful validation, an eligible repair and relevant scanner coverage; it is distinct from a mapped functional finding's `Tests Passed` status. Go vet clearance is limited to files selected by successful package listing and vet. A positively detected deferred dependency cycle is labeled `Deferred Cycle`. A compatibility-preserving batch repair with residual diagnostics is labeled `Batch Fallback`. Both statuses require review. Incomplete scanner coverage fails closed and routes to review rather than prompting an application-code retry. New repairs invalidate previous security results. Only eligible, attributable findings are sent back to generation, with a separate limit of three security retries; unresolved results can produce review-required outcomes and draft PRs.

### ChromaDB Fix Memory & Confidence Scoring
`confidence_calc.py` computes a weighted 0–100 evidence score: `(tests_ratio * 40) + (static_clean * 30) + (patches_ratio * 20) + (chroma_ratio * 10)`. Passed validation/test evidence, security clearance without failed scanners, latest applied patch attempts and measured retrieval confidence contribute separately. It is not a probability of correctness.

The fix-memory layer admits only material patches with passing executed tests, security verification based on current (not stale) post-repair evidence, no scanner/pipeline failures and a successful PR URL, subject to its record filters. Durable job snapshots are authoritative; the API reconstructs repository-scoped ChromaDB memory on retrieval (up to 20 eligible historical records). The worker requests context through a signed per-task API callback. Failed, unverified or manual-review-only repairs do not qualify as verified history.

### Dynamic API Key Rotation & Token Budgeting (`llm_router.py`)
The router uses a unified Groq credential pool from `GROQ_API_KEY_1` through `GROQ_API_KEY_6` or comma-separated `GROQ_API_KEY`. `key_dispatcher.py` tracks round-robin selection, daily budgets (default 500,000 tokens per key), usage and rate-limit cooldowns in database-backed state; provider headers inform cooldown tracking. The numbered keys form the primary pool; the dispatcher also supports an optional explicitly configured GROQ_EMERGENCY_KEY when primary keys are exhausted (the standard worker workflow does not supply it). The router tries available keys and configured model tiers/fallback while recording usage. When capacity is exhausted, the worker checkpoints and reports `WAITING_FOR_LLM_CAPACITY`; the scheduler checks readiness before dispatching a new attempt.

### Server-Sent Events (SSE) Streaming
The FastAPI API returns task/view credentials immediately and schedules GitHub workflow dispatch separately from the request. The UI uses a Bearer view token to retrieve the authoritative `/api/v1/job/{task_id}/view` snapshot and mint a single-use SSE capability. It connects to `/api/v1/stream`, replays persisted events using monotonically ordered IDs and the `Last-Event-ID` header or `last_event_id` query parameter, and deduplicates sequences. Live notification is backed by the API process; the frontend obtains a fresh capability on reconnect and polls authorized snapshots when streaming is unavailable. Session storage allows the same viewer to restore the selected task without publishing viewer or approval tokens in the URL.

## 8. API Design Decisions
- **Asynchronous Execution:** `POST /api/v1/analyze` queues work and returns a task ID, view token and task list. FastAPI BackgroundTasks dispatch the workflow, not the AI graph itself. GitHub Actions executes the graph.
- **RESTful + Streaming:** REST handles ingestion, snapshots, approvals and recovery; authorized SSE carries event history and live updates, with snapshot polling fallback.
- **Unblocking Mechanisms:** Issue/recover approval token endpoints use Bearer view authorization; `/api/v1/approve/{task_id}` requires decision, token, fix ID and approval-cycle ID. Approved work becomes dispatchable, and terminal jobs can request authorized PR retry.
- **Admin Authentication:** `/api/v1/admin/login` verifies `ADMIN_SECRET` using constant-time comparison and creates a database-backed HttpOnly session cookie (Secure in production, one-hour lifetime); logout revokes the session. Admin mutations check trusted origins. The bundled API-origin dashboard queries `/api/v1/admin/telemetry` for worker reports and health.
- **Worker Authentication:** HMAC SHA-256 signs the HTTP method, path, task ID, timestamp, attempt ID, target commit, repository URL and raw body. It validates the timestamp window and active worker identity. Worker-only state, event, heartbeat, exhaustion and fix-memory endpoints enforce attempt fencing.
- **Transactional Event Consistency:** Database migrations, transaction/row locks, explicit state transition validation, task-scoped credentials and event sequence IDs reduce races. Events are persisted before broadcast; heartbeat and periodic recovery prevent stale workers from continuing authoritative state updates.
- **CI/CD Integration Pipeline:** Native GitHub webhooks use `/api/v1/webhook/github` with HMAC SHA-256 for push to main/master and opened/synchronized PRs. Alternatively the drop-in Actions template calls `/api/analyze`, returning a submission receipt on PRs rather than publishing restricted live telemetry. Neither path automatically merges changes.

## 9. Scalability Strategy
- **Stateless Orchestration & Ephemeral Compute:** The API persists authoritative state in SQLite (local) or PostgreSQL (required in production); independent worker attempts perform the heavy work. The scheduler recovers stale claims and resumes capacity/approval waits. Live SSE notifications remain process-local, so durable replay and polling are important; the code does not establish unlimited throughput or a distributed live event broker.
- **Aggressive Caching (`context_cache.py` / `response_cache.py`):** Repository graph/localized context and model-specific prompt responses are cached, with local disk persistence where configured. These caches are worker-local rather than a shared distributed cache. ChromaDB verified-fix memory is reconstructed from durable repository job snapshots.
- **Dependency Structure:** The API and worker requirements pin LangChain 1.5.0, langchain-core 1.8.0, langchain-openai 1.8.0, langchain-groq 1.1.3 and LangGraph 1.2.21. CI uses Python 3.12 and Node 22.23.5; the current repository contains 137 backend test files and 13 frontend test files, and CI exercises backend and frontend tests, lint and build, and pulls the production sandbox digest. Separate workflows define Azure deployment, production revision checks, deployed browser/API smoke tests and production diagnostics. This is the configured release/check process, not a guarantee of current live availability.

## 10. Security Considerations
- **Execution Environment:** Production workers require Docker and an immutable sandbox image digest. Containers use resource/time/output bounds, dropped capabilities, no-new-privileges, read-only root filesystem, temporary storage and offline execution by default. Only required workspaces and prepared dependencies are mounted; the repository mount can be writable. Restricted dependency preparation may contact registries without executing target lifecycle scripts or exposing worker credentials.
- **Principle of Least Privilege:** Separate API dispatch and worker GitHub credentials should receive only permissions required for workflow dispatch, cloning, branch/fork changes and PR creation. The worker checks token permissions and uses a fresh trusted PR workspace, verifies the base commit and blocks unexpected changes and stale lockfiles.
- **Scoped Telemetry:** Job views require a hashed-at-rest viewer credential, and short-lived one-time stream capabilities authorize SSE. Telemetry includes analysis findings, patch diffs and diagnostics for an authorized viewer; it is not air-gapped or metadata-only. Source excerpts may also be used during LLM investigation/generation.
- **Secret Management & Secure Transport:** Git authentication uses isolated subprocess environment configuration (`http.extraHeader`), not credential-bearing remote URLs. Untrusted sandbox commands do not inherit backend/worker secrets. Session cookies, origin checks, access-log capability scrubbing, production webhook secrets and rate limiting provide additional controls.
- **Strict Input Validation:** Analysis requests validate GitHub HTTPS URLs and optional 7–40 digit hexadecimal commit IDs. Repository tools enforce path/symlink restrictions and disable untrusted Git hooks; structured patch application and trusted-workspace reapplication reject invalid/unexpected modifications.
- **Approval State Integrity:** Pending approval state and active credential, fix and cycle identities are validated transactionally. Generic worker state changes cannot advance a pending approval; expired and stale credentials/attempts are rejected. HMAC callbacks and active worker leases fence retries. These defenses reduce risk but do not prove the absence of vulnerabilities in the pipeline or generated repairs.

## 11. Future Roadmap
1. **Advanced Distributed Tracing:** Explore OpenTelemetry-based runtime vulnerability tracing across microservice boundaries, extending the existing repository-level import graph and bounded multi-repository wildcard execution.
2. **IDE Integration:** Explore exposing the API through a Language Server Protocol (LSP) integration for VS Code/JetBrains environments.
3. **Advanced Self-Healing via MCTS:** Explore Monte Carlo Tree Search (MCTS) in the validation loop to compare alternative repair pathways using test and security evidence. The current system uses bounded sequential retries, not MCTS.

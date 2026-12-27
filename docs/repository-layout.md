# Repository layout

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
├── docs/                     # Setup, API, tooling, security, benchmarks and demo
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
│   ├── tests/                   # 137 backend test files (unit, regression and integration)
│   ├── tools/
│   │   ├── llm_router.py        # Multi-tier LLM routing with token budgets
│   │   ├── key_dispatcher.py    # Round-robin API key rotation with daily budgets
│   │   ├── auth.py              # Worker-to-Orchestrator HMAC auth client
│   │   ├── patch_applier.py     # Pure Python search & replace patch engine
│   │   ├── github_client.py     # PyGithub abstraction layer
│   │   ├── vector_store.py      # Repository-scoped ChromaDB retrieval
│   │   ├── osv_client.py        # OSV.dev vulnerability batch query client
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
        ├── data/
        │   └── sampleRun.js      # Historical, read-only benchmark excerpt
        ├── pages/
        │   ├── SampleRun.jsx     # Local demo walkthrough (no worker calls)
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

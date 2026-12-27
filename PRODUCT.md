# CodeSentinel system design

CodeSentinel is a human-in-the-loop remediation system for GitHub repositories. The objective is to turn evidence-backed findings into reviewable changes without granting untrusted repository execution the authority of the API or GitHub credentials. A successful execution is not necessarily a verified fix.

## Architecture

```mermaid
flowchart TD
    UI["React UI / GitHub webhook"] --> API["FastAPI orchestrator"]
    API <--> DB[("PostgreSQL / development SQLite")]
    API -->|"Dispatch task + fenced attempt"| W["Ephemeral GitHub Actions worker"]
    W -->|"Signed events, checkpoints, heartbeats"| API
    W --> G["LangGraph: map → dependencies → static analysis → investigate → plan"]
    G --> A{"High risk?"}
    A -->|"Persist approval request"| API
    UI -->|"Scoped approval decision"| API
    API -->|"Resume approved attempt"| W
    A -->|"Allowed repair"| R["Generate → validate → security verify"]
    R -->|"Bounded retry"| G
    G --> S["Restricted offline Docker sandbox"]
    R --> S
    G --> L["Budget-aware LLM routing"]
    R --> L
    API <--> M[("Repo-scoped verified-fix memory")]
    R --> P["Trusted separate checkout: replay diff"]
    P --> GH["GitHub PR or draft PR"]
    API -->|"Ordered SSE + authorized snapshot"| UI
```

The graph contains nine agent nodes; the approval, retry and pause transitions are orchestration logic, not additional autonomous agents. The database is authoritative for task and attempt state. The worker reconstructs the repository and reapplies persisted patches when resuming.

## Decision 1 — GitHub Actions as ephemeral workers

**Problem:** Scanning polyglot repositories requires expensive toolchains and untrusted execution; the public API must remain responsive.

**Choice:** A lightweight API persists jobs, dispatches workflow attempts, and accepts attempt-bound HMAC callbacks. Heartbeats, leases and transactional state transitions fence stale attempts. SSE replays persisted events after reconnects.

**Alternative:** A permanent worker fleet and queue, or execute scans directly on the API.

**Trade-off:** GitHub Actions avoids operating a separate fleet, but introduces runner cold starts, workflow limits, external availability and redispatch complexity. Local SQLite is convenient; production PostgreSQL is required for concurrency.

## Decision 2 — Sandbox repository-controlled execution

**Problem:** Build scripts, tests, scanners and symlinks can act on malicious inputs.

**Choice:** Run repository-controlled commands in a digest-pinned production Docker image, with dropped capabilities, no-new-privileges, resource limits, a read-only container root and default network isolation. Prepare dependencies separately. Do not pass worker secrets to sandbox commands. Validate repository paths and replay the proposed changes in a trusted checkout before GitHub writes.

**Alternative:** Execute directly on the runner or use one privileged container per whole job.

**Trade-off:** Isolation reduces exposure and improves reproducibility, but some project integrations require network access or unavailable dependencies. Container isolation is not equivalent to a VM security boundary or a guarantee against host kernel vulnerabilities. See [security controls](docs/security.md).

## Decision 3 — Verification is separate from application

**Problem:** A patch can apply cleanly yet fail tests, introduce vulnerabilities or silently change behavior.

**Choice:** Track attempts, mapped tests, scan coverage and unresolved findings separately. A missing, failed or skipped test suite cannot establish a pass. High-risk fixes are approved with cycle-bound credentials; unrelated repairs cannot silently resolve manual-review findings. Re-run scans after source changes. Incomplete material changes can generate draft PRs, not verified completion. Never automatically merge.

**Alternative:** Treat a successful diff or a model confidence score as sufficient, or refuse to emit any PR unless every finding is resolved.

**Trade-off:** Conservative verification produces more review-required reports and may leave fixable issues untouched. Drafts preserve useful work without misleading the reviewer. Confidence is weighted evidence, not a calibrated correctness probability.

## Decision 4 — Budget-aware LLM calls and durable pauses

**Problem:** Multiple concurrent agent calls can exhaust provider capacity or daily token budgets midway through analysis.

**Choice:** Route Groq requests through configured keys and tracked token budgets, with bounded retries and optional emergency capacity. Persist wait state and resume when capacity returns instead of continuously retrying. Keep repository-specific verified-fix memory separate from model claims.

**Alternative:** Use a single key, retry indefinitely, or assume unlimited provider capacity.

**Trade-off:** More state and configuration to operate; capacity pauses may increase end-to-end time. Provider quota and model behavior remain external constraints.

## Decision 5 — Evidence-based repairs rather than unconstrained rewriting

**Problem:** A model might generate incompatible APIs, weaken tests, or alter unrelated application behavior.

**Choice:** Combine deterministic scanners and narrow contract-backed repairs with model-assisted investigation. Scope edits to accepted findings, protect test contracts, reject ambiguous or unsafe patch text and verify compatible dependency/lockfile changes. Group corroborating findings without losing scanner provenance.

**Alternative:** Generate an unrestricted whole-repository rewrite or apply all scanner suggestions mechanically.

**Trade-off:** Smaller changes are easier to audit but complex multi-file repairs may remain manual. Static evidence alone cannot establish behavioral equivalence.

## Known limitations

- Default Semgrep rules are a baseline, not exhaustive security coverage; SonarQube needs an operator-configured server.
- Missing runtimes, offline dependency availability, absent tests and ambiguous scanner evidence limit what can be verified.
- Dynamic language references and runtime-generated markup make dead-code detection uncertain; advisory findings are not auto-deleted.
- Weak password hashes and hardcoded credentials may require domain knowledge, migration and credential rotation. A batch fallback or deferred circular import may still require review.
- LLM outputs can be nondeterministic, and tests do not establish complete behavioral correctness.
- Public repository input and provider permissions constrain access; wildcard discovery is bounded to ten repositories.
- Historical evidence is available for only three distinct repositories, not a statistically meaningful performance study; see [benchmark methodology](docs/benchmarks.md).

## Operational references

[Setup](docs/setup.md) · [API](docs/api.md) · [Tooling](docs/tooling.md) · [Security](docs/security.md) · [Repository layout](docs/repository-layout.md)

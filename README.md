# CodeSentinel

[![Application checks](https://github.com/udarshcodes/codesentinel/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/udarshcodes/codesentinel/actions/workflows/ci.yml)

Finds bugs and vulnerabilities in a GitHub repository, proposes repairs, tests them in an isolated sandbox, and opens a pull request for human review.

[Live demo](https://salmon-ground-0362fac00.7.azurestaticapps.net/) · [Example PR](https://github.com/udarshcodes/codesentinel-benchmark/pull/25) · [System design](PRODUCT.md)

![Saved run: repository, findings, illustrative approval, real diff and draft PR](docs/demo.gif)

[Try the saved run](https://salmon-ground-0362fac00.7.azurestaticapps.net/?sample=1) (historical result; approval is illustrative).

- Nine-node LangGraph pipeline with bounded repair retries, repository context and high-risk approval gates.
- Untrusted repository commands run in a restricted Docker sandbox, offline by default; dependency preparation is separate.
- Durable job state, heartbeats, attempt leases, signed worker callbacks and resumable event streams.
- Repository-scoped verified-fix memory and budget-aware Groq key routing.
- 600+ backend tests; application CI also checks frontend lint, tests, builds and sandbox integration.
- Human review is required before merging; successful patch application is not equivalent to verified remediation.

## Evidence from real runs

| Repository / generated PR | Findings detected | Patch attempts | Findings verified | Blocking review findings | End-to-end time | Validation outcome |
| --- | ---: | ---: | ---: | ---: | --- | --- |
| [CodeSentinel benchmark #25](https://github.com/udarshcodes/codesentinel-benchmark/pull/25) | 59 | 28 | 24 | 5 | Not recorded | All five language suites passed; draft PR. |
| [Portfolio #7](https://github.com/udarshcodes/portfolio/pull/7) | — | — | — | — | Not recorded | Build and lint passed; no recognized tests; draft PR. |
| [Setu #7](https://github.com/udarshcodes/setu/pull/7) | — | — | — | — | Not recorded | Four Python tests passed; dependency repairs require review; draft PR. |

The benchmark row is drawn from the run report and linked PR: 51 investigated findings, eight grouped duplicate detections, 14 scan-cleared findings, ten mapped test-pass findings, 22 advisories and five blocking review findings. All 28 patch attempts applied; this does **not** mean 28 verified findings. The 24 verified findings have scoped evidence, not a guarantee of correctness. Older benchmark [PR #2](https://github.com/udarshcodes/codesentinel-benchmark/pull/2) had failed Node, Go and Rust validation. Portfolio [PR #8](https://github.com/udarshcodes/portfolio/pull/8) failed lint and skipped tests. These are selected historical runs, not a controlled five-repository benchmark or a success-rate estimate. Missing telemetry is not zero. See [benchmark methodology](docs/benchmarks.md).

## How it works

1. Submit a public GitHub HTTPS URL (or an organization wildcard for up to ten repositories).
2. The API queues a durable job and dispatches an isolated worker.
3. The worker maps the repository, checks dependencies and runs static analysis.
4. Investigation and planning choose candidate repairs. High-risk proposals wait for approval.
5. Generation applies scoped patches; validation and security verification independently check the resulting workspace.
6. A separate trusted checkout replays accepted patches and produces a regular or draft PR, depending on evidence.

Read [PRODUCT.md](PRODUCT.md) for architectural decisions and limitations.

## Supported analysis and verification

Python, JavaScript/TypeScript, Java, Go, Rust, HTML and CSS are covered by a combination of language-specific tools and conservative heuristics. The exact coverage depends on the repository, manifests, installed tooling and discovered tests. CodeSentinel checks dependency advisories, syntax, lint/build/test results and security findings; it does not claim exhaustive scanner coverage. See [tooling](docs/tooling.md).

## Run locally

Use Docker Compose or start the FastAPI backend and Vite frontend independently. Configure GitHub access, worker callback signing and Groq credentials in the backend environment. A hosted worker needs a reachable API callback URL. Production requires PostgreSQL; SQLite is supported for development.

```bash
git clone https://github.com/udarshcodes/codesentinel.git
cd codesentinel
# Follow docs/setup.md before starting services.
docker compose up --build
```

For backend tests install both backend requirements files and run `python -m pytest backend/tests -q`. For the frontend run `npm ci`, `npm run lint`, `npm test` and `npm run build` in `frontend/`. Docker is required for sandbox integration tests. CI is the source of truth for the current test status.

## Documentation

- [Setup, environment variables and CI integration](docs/setup.md)
- [API and authorization reference](docs/api.md)
- [Scanner and validation tooling](docs/tooling.md)
- [Security boundaries](docs/security.md)
- [Repository layout](docs/repository-layout.md)
- [Benchmark evidence and measurement plan](docs/benchmarks.md)

## License

See [LICENSE](LICENSE).

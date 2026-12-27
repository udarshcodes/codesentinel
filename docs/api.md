# API reference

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
| `POST` | `/api/v1/job/{task_id}/retry-pr` | Authorized retry of PR creation for a terminal job. |
| `GET/POST` | `/api/v1/job/{task_id}/state` | Signed worker-only state hydration/persistence using active attempt identity. |
| `POST` | `/api/v1/job/{task_id}/event`, `/heartbeat`, `/llm-exhaustion`, `/fix-memory/query` (same job prefix) | Signed worker-only event, heartbeat, capacity-wait and repository-scoped RAG callbacks. |
| `POST` | `/api/webhook/github` (or `/api/v1/webhook/github`) | Accepts signed GitHub push (main/master) and PR opened/synchronize events; production requires HMAC verification. |
| `GET` | `/health`, `/live`, `/ready`, `/metrics` | Health, liveness, database/configuration readiness and process metrics. |
| `POST` | `/api/v1/admin/login`, `/api/v1/admin/logout` | Creates/revokes database-backed administrator session using trusted origin checks. |
| `GET` | `/api/v1/admin/telemetry` | Protected admin metrics and reported worker token/cache usage (latest 100 job snapshots); requires admin_session cookie. |

The public viewer/approval endpoints and worker endpoints serve different authorization purposes. A task ID alone does not grant access.

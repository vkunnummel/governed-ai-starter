# AI availability and cleanup health

The Notes app starts independently of the AI service. Editors can still create, edit, save and export notes during an AI outage. An unavailable AI service never causes an automatic switch to a different destination.

## Stop new AI requests

Set `AI_BUDGET_DISABLED=1` in the Compose project's `.env` and recreate the AI service. Use `--profile ai` for the provider deployment or `--profile dev-ai` for the bundled mock. For the mock, run the following command.

```bash
docker compose --profile dev-ai up -d --no-deps --force-recreate ai
```

Check every instance. The setting takes effect when the new process starts. Editing the file alone or restarting the existing container leaves the old environment in place. A request already delivered to a provider may still complete. To resume, set `AI_BUDGET_DISABLED=0`, recreate the service again and check readiness.

The AI port is internal. Run this check from the repository root with the active profile.

```bash
docker compose --profile dev-ai exec -T ai python -c '
import httpx
for path in ("/health/live", "/health/ready"):
    response = httpx.get("http://127.0.0.1:8003" + path, timeout=3, trust_env=False)
    print(path, response.status_code, response.json())
'
```

| Probe | Expected result |
| --- | --- |
| AI `GET /health/live` or `GET /health` | HTTP 200 when the process responds. Compose checks liveness so intentionally disabling inference leaves the container healthy. |
| AI `GET /health/ready` | HTTP 200 and `ready=true` when at least one configured adapter passes its health check and the process has capacity under its monthly cap. |
| AI `GET /health/ready` while unavailable | HTTP 503 with `ready=false`, an empty inventory and a reason of `disabled`, `budget_exhausted`, `no_adapters` or `no_healthy_adapters`. |
| Notes `GET /health` | HTTP 200 when the app responds independently of AI or the cleanup schedule. |

Readiness checks the adapter's health endpoint and any required proxy approval. It cannot guarantee that a provider will accept a request. The app polls every five seconds, clears its inventory on failure and expires stale results after 15 seconds. The AI service also checks the emergency switch and budget at execution, even if the app still has a previous inventory.

In Notes, `GET /api/v1/me` returns `assistant_available` based on configured routes, matching fingerprints and sufficient quality. `can_use_assistant` additionally checks the workspace switch and the member's role. Preview and execution still check the specific note and consent. Reload an open tab to refresh its availability message.

## Budget and replay limits

`AI_MONTHLY_REQUEST_CAP` defaults to 10,000 attempts per AI process per UTC calendar month. A value of **0 means unlimited**. The counter advances before the adapter call, so upstream failures can use capacity. The UTC month change resets the counter.

Each process also keeps a bounded replay cache of 10,000 signed request IDs. Entries expire after the envelope lifetime plus permitted clock skew. Capacity pressure can evict entries sooner. **Restarting or recreating a process clears both the counter and the cache.** Replicas have independent state. An unexpired signed request seen by one process can be accepted by a fresh process. The app's single-use preview references are stored separately in PostgreSQL.

For a deployment-wide spending limit, enforce a provider-side budget and coordinate the counters in shared durable storage. Deployments requiring cross-worker replay protection also need shared atomic request registration.

## Monitor cleanup

Run `alembic upgrade heads` as the migration owner before starting the updated app. Migration `core_0004` adds a single aggregate status row in PostgreSQL. All app workers read the same row. The sweep runs on startup and then hourly. A worker that cannot acquire the advisory lock skips its turn without changing the result.

```bash
curl -sS -w '\nHTTP %{http_code}\n' http://127.0.0.1:8000/health/cleanup
```

| Status | Meaning and operator response |
| --- | --- |
| `ok` (200) | The last sweep completed successfully within two hours. |
| `pending` (503) | No sweep has finished yet. Recheck after startup. |
| `degraded` (503) | A system step or at least one workspace failed. Check the app logs, database permissions and retention hooks. |
| `overdue` (503) | Two hours have elapsed since the last complete success or, before the first success, since migration. Check the scheduler and PostgreSQL connectivity. |
| `unavailable` (503) | The app could not read the summary. Check the migration and database connection. |

Configure monitoring to alert on sustained 503 responses, probe timeouts or increases in `failed_sweeps`. `last_finished_at` records the most recent reported sweep. Only a fully successful sweep advances `last_success_at`. Both timestamps use UTC. `last_workspace_failures` and `last_system_failure` describe the latest result. `failed_sweeps` counts reported failed sweeps across restarts. A failure to acquire a database connection or persist the summary can leave the prior result in place. The worker emits a generic error and retries on the next interval.

Each workspace has its own transaction. A failing hook rolls back that workspace's cleanup while others continue. The public probe exposes only aggregate counts, flags and timestamps. Cleanup error logs omit workspace IDs, exception text and record contents.

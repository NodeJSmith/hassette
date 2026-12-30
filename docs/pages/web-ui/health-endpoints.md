# Configure Health Checks

Hassette exposes three HTTP health endpoints and a telemetry-specific status endpoint. Each serves a different consumer.

| Signal | Endpoint | Consumer |
|---|---|---|
| Restart automation | `/api/health/live` (or non-zero exit + restart policy) | Docker healthcheck, systemd, autoheal |
| Traffic routing | `/api/health/ready` | Load balancer, reverse proxy |
| Human inspection | `/api/health` (requires a credential) | Dashboards, `hassette status`, manual checks |
| Telemetry health | `/api/telemetry/status` (requires a credential) | Monitoring whether the telemetry DB is functional |

## Quick Check

Confirm the endpoints are reachable before wiring them into Docker or systemd:

```bash
curl http://localhost:8126/api/health/live
```

A running Hassette instance returns `{"status": "live"}`. A connection error means Hassette is not running or the port is wrong.

## Liveness: `/api/health/live`

The liveness endpoint returns HTTP 200 with `{"status": "live"}` whenever the process is up. It performs no dependency check. Home Assistant being down, the database being unavailable, or the WebSocket being disconnected have no effect on the response.

| Condition | HTTP | Body |
|---|---|---|
| Process is up, event loop responding | 200 | `{"status": "live"}` |
| Event loop wedged / process crashed | — | connection refused or probe timeout |

Container healthchecks and autoheal tools belong at this endpoint. An HA outage keeps the probe green. Only a true process failure makes it fail.

### Docker Compose example

```yaml
--8<-- "pages/web-ui/snippets/healthcheck-live.yml"
```

Docker restarts Hassette only when the process crashes (non-zero exit). HA outages do not trigger a restart.

A failing healthcheck marks the container unhealthy, and `restart: unless-stopped` doesn't act on that. A Hassette that hangs without exiting stays down until something restarts it. Restart it by hand, or run an autoheal tool such as `willfarrell/autoheal`, which restarts unhealthy containers.

## Readiness: `/api/health/ready`

The readiness endpoint returns HTTP 200 when the WebSocket connection is active *and* app bootstrap has released (`ok`). It returns HTTP 503 when the status is `degraded` or `starting` — including the case where the WebSocket is connected but Hassette is still waiting on the initial Home Assistant state snapshot to complete.

| `status` | HTTP | `ready` |
|---|---|---|
| `ok` | 200 | `true` |
| `degraded` | 503 | `false` |
| `starting` | 503 | `false` |

Response body: `{"status": "<status>", "ready": <bool>}`. The 503 carries this same body as `application/json`. It is a status report, not an [error response](api-errors.md), so probes read `ready` the same way on both statuses.

This endpoint serves load-balancer traffic routing, holding traffic until the WebSocket connection is live. It is not suitable for restart automation. It returns 503 during any HA outage, which triggers a restart loop.

## Aggregate status: `/api/health`

Unlike `/api/health/live` and `/api/health/ready`, `/api/health` requires the same bearer token, cookie, or trusted-proxy match as any other `/api/*` route — it is not one of the unauthenticated exemptions, so a monitoring script hitting this endpoint needs a credential the same way `hassette status` does. See [Web UI](index.md) for how the credential works.

The full status endpoint returns HTTP 200 in all states while the process can serve. The response body is the complete `SystemStatusResponse`: uptime, entity count, app count, running services, version, API schema (`api_schema_version`, see [Call the API from Python](python-client.md#an-older-server)), and boot issues. Per-service detail is in the `services` field of the response: each service's status, when it last changed (`changed_at`), and for a failed or crashed one the error behind it (`error`, `exception_type`).

| `status` body field | HTTP | Meaning |
|---|---|---|
| `ok` | 200 | WebSocket connected *and* app bootstrap released |
| `degraded` | 200 | Was connected previously but currently disconnected, **or** currently connected while app bootstrap has not yet released (e.g. still waiting on the initial state snapshot) |
| `starting` | 200 | No connection has ever been established |

The handler never returns 503. This endpoint is not suitable as a restart or routing signal.

The response body also includes `bootstrap_released` (bool): whether `AppBootstrapCoordinator` has released app bootstrap. It is a one-time latch — once `true`, it stays `true` for the rest of the process lifetime even across a later WebSocket disconnect. While it is `false`, configured autostart apps have not started yet; `boot_issues` includes a `warn`-severity entry ("Apps pending on Home Assistant") in that case.

## Telemetry status: `/api/telemetry/status`

The telemetry status endpoint reports whether the telemetry database answers queries. It requires the same credential as `/api/health`, and a request without one gets a 401. This example reads the web API token from a `HASSETTE_TOKEN` shell variable:

```bash
--8<-- "pages/web-ui/snippets/telemetry-status.sh"
```

[Enabling and Accessing](index.md#enabling-and-accessing) covers where the token comes from.

| `degraded` body field | HTTP | Meaning |
|---|---|---|
| `false` | 200 | The database answers queries |
| `true` | 503 | The database does not answer queries |

A database monitor alerts on the 503. The `status` field of `/api/health` ignores the database, so it cannot replace this check.

The body also carries counters for dropped records and failed error handlers. [`hassette telemetry`](../cli/commands.md#hassette-telemetry) explains each one. On a 503 every counter reads `0`, because the endpoint responds before collecting them.

## Fatal exit

A fatal failure causes Hassette to exit with code `1`. Fatal failures include a [required service](../internals/index.md#required-and-optional-services) failing after startup, a fatal error, or a startup failure from any other cause. A configuration error exits with `78` instead (see [Exit Codes](../core-concepts/configuration/index.md#exit-codes)). Under systemd, `RestartPreventExitStatus=78` keeps a config error from restart-looping. An app failing, or failing to load at startup, never ends the process. Hassette logs `Hassette terminated due to a fatal error: <reason>` at CRITICAL and records a `failure` status to the telemetry session before exiting. Nothing restarts services inside the process, so a restart policy must supervise Hassette. The reason stays in the supervisor's log (`docker logs`, the add-on log, or the journal).

A clean operator shutdown (SIGTERM / `docker stop`) exits with code `0`. A shutdown that leaves work running past its exit check exits with `70` instead, and the log names the work in an ERROR (see [How shutdown is bounded](../operating/index.md#how-shutdown-is-bounded)). `systemd` shows the unit as failed after it. A requested stop is never restarted by either policy below.

- `systemd` with `Restart=on-failure` restarts after a crash but not after a clean stop.
- Docker with `restart: unless-stopped` restarts after a crash but not after `docker stop`.
- An HA outage does not trigger a restart. Hassette stays up and reconnects on its own, `/api/health/live` stays 200.
- A rejected Home Assistant access token does not trigger a restart either. Hassette retries 3 times, 60 seconds apart, then stays up and stops connecting, so `/api/health/live` stays green. Alert on `/api/health/ready` staying 503, or on `/api/health` staying `starting` (or `degraded`, if it had connected before), to catch it. Fix the token and restart Hassette.

## Related pages

- [Docker Troubleshooting](../getting-started/docker/troubleshooting.md): restart loops caused by pointing healthchecks at `/api/health/ready`
- [Database & Telemetry](../core-concepts/database-telemetry.md): telemetry health and `/api/telemetry/status`
- [Web UI Overview](index.md): the browser-based monitoring dashboard

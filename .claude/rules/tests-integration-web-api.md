---
paths:
  - "tests/integration/web_api/**"
---

# Tests: integration/web_api

## Available fixtures (this directory's conftest.py)

- `mock_hassette` — `create_hassette_stub()` MagicMock stub seeded with `light.kitchen` / `sensor.temp` states and an `AppStatusSnapshot`
- `runtime_query_service` — `create_mock_runtime_query_service(mock_hassette)`
- `app` — FastAPI app via `create_fastapi_app(mock_hassette)`
- `client` — httpx2 `AsyncClient` wrapping `app` via `ASGITransport`
- `web_auth` — an open account database holding the test account and `WEB_API_TEST_TOKEN` (helpers in `tests/support/web_auth.py`: `start_session`, `sign_in_body`, `patch_now`)
- `auth_hassette`, `auth_app`, `auth_client` — the same chain with `auth_enabled=True`, checking credentials against `web_auth`
- `stub_spa` — writes a stub SPA build to `tmp_path` and points `hassette.web.app._SPA_DIR` at it, so an app built after it registers the SPA routes. Its `index.html` (`STUB_SPA_SHELL`) carries `BASE_MARKER`; a custom stub without the marker gets no SPA routes at all (`load_spa_shell` in `hassette/web/spa.py`)
- `problem_code_violations` (autouse) — fails any test in which a route raises an operation-specific `ProblemCode` its `problem_responses(...)` doesn't declare (check in `tests/support/problem_codes.py`)

## Shared helpers (this directory's conftest.py)

- `get_json(client, url, *, expect_status=200)` — GET, assert the status, return the decoded body. Replaces the `response = await client.get(...)` / `assert response.status_code == ...` / `data = response.json()` triple. Tests needing the `Response` itself (headers, `.text`, cookies) still call `client.get` directly.
- `telemetry_error(message=DB_LOCKED_MSG)` — an `AsyncMock` raising `DatabaseUnavailableError`; assign it onto the query-service method under test so the method name stays greppable at the call site.
- `DB_LOCKED_MSG` — the stand-in storage failure message DB-degradation tests raise.
- `seed_grid_apps(mock_hassette, *app_keys)` — make the app grid's DB spine return one manifest row per app key.
- `HEALTH_PATH`, `APP_HEALTH_PATH`, `APP_GRID_PATH`, `APP_PATH`, `APPS_PATH`, `TELEMETRY_STATUS_PATH`, `CONFIG_PATH`, `AUTH_SESSION_PATH` — route paths hit by tests in more than one file; import these rather than redefining the literal locally.
- `set_websocket_state(mock_hassette, *, connected, ever_connected)` / `set_app_status_snapshot(mock_hassette, *, running, failed)` — drive the health/system-status inputs.
- `make_log_record(seq, **kw)` (local, deliberately — see `# factory-local:` annotation) — builds a raw log record dict for log-endpoint tests; derives `timestamp` from `seq` so ordering tests get distinct, predictable timestamps. Shadows `tests.support.log_factories.make_log_record`, which uses a fixed `timestamp=0.0` default and does not fit this file's ordering tests.

## File-local helpers

Each of these collapses one file's repeated arrange/act shape; they stay file-local because no
second file needs them.

- `test_api_app_config.py` — `get_app_config(...)`, `get_global_config(...)`, `manifest_entry(...)`, `entry_values(...)`
- `test_api_app_source.py` — `get_app_source(client, mock_hassette, *, app_dir, full_path)`
- `test_execution_endpoint.py` — `get_execution_detail(...)`
- `test_logs_endpoint.py` — `LOGS_RECENT_PATH`, `LOGS_LEVEL_PATH`
- `test_problem_details.py` — `ProblemCase`, `assert_problem(...)`, `declared_codes(...)`, and the `ROUTE_CASES` table (one case per error-coverage row and code)
- `test_dashboard_api.py` — `get_health_with_status(client, mock_hassette, **status_fields)`
- `test_telemetry.py` — `assert_forwarded_to_service(...)`, `LISTENER_DEFAULTS`
- `test_app_grid.py` — `seed_grid_enrichments(...)`, `grid_summary_records(...)`, `grid_summary_warnings(...)`
- `test_telemetry_route.py` — `make_live_job(db_id, name, **kw)`, `get_enriched_job_row(...)`
- `test_trigger_job.py` — `post_trigger(...)`, `make_registered_job(...)`
- `test_ws_endpoint.py` — `subscribed_ws(client, **subscribe_data)`, `put_message(...)`, `expect_message(ws, type)`, `assert_connects(url, headers)` (real-server handshake)
- `test_request_context.py` — `read_context(hassette)`, `add_probe_routes(app, hassette)`, `live_server_url` fixture, `ASYNC_PROBE_PATH`/`SYNC_PROBE_PATH` — probes that report what the ambient Hassette context resolves to inside a real-uvicorn request

## Key conventions

- `app`/`client`/`runtime_query_service` live here (not `tests/integration/conftest.py`) because their sole dependency, `mock_hassette`, is web-test-specific.
- Build `ListenerSummaryRow`, `Execution`, and `AppInstanceInfo` test data through the shared factories (`make_listener_summary_row`, `make_execution`, `make_app_instance_info`) rather than the model constructors — the raw constructors are 10-30 keyword arguments of which a test typically asserts on two.

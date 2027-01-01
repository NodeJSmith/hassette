# Call the API from Python

The `hassette-client` package is a typed async client for Hassette's web API. It sends the requests, parses each response into a typed model, and raises a specific exception for each kind of failure. Use it from code that runs outside Hassette: a script on your laptop, a monitoring service, or a Home Assistant integration. Inside a Hassette app, `self.api` talks to Home Assistant; this client talks to Hassette itself.

The response models come from `hassette-wire`, the package that defines every request and response body in Hassette's API. Installing the client installs it too. Neither one depends on the `hassette` framework.

## Before you start

- A running Hassette server. Its web API listens on port `8126` unless `web_api.port` says otherwise.
- An API token, unless the server trusts your machine as a proxy. [API Tokens](sign-in.md#api-tokens) shows how to create one.
- Python 3.12 or newer. The client is async: you call its methods with `await`, inside a function that `asyncio.run()` starts.

```bash
pip install hassette-client
```

## First request

```python
--8<-- "pages/web-ui/snippets/python_client_basic.py"
```

This prints the server's version and status, then one line per configured app:

```text
Hassette 0.55.0: ok
garage_door: running
porch_lights: stopped
```

Most examples further down are fragments: they run inside `main()` and use its `client`.

`aiohttp.ClientSession` is the HTTP connection pool every request goes through. You open it and pass it in; the client never opens or closes a session itself. That way one session can serve several clients, and you decide how it verifies TLS. A Home Assistant integration passes the shared session from `async_get_clientsession(hass)` instead of opening its own.

## Connecting

`HassetteClient(session, base_url, *, token=None, request_timeout=10.0)` takes:

- `base_url`: the server's root URL. A path prefix is kept, so `https://example.com/hassette` works behind a reverse proxy that serves Hassette under a sub-path. Leave out any `user:password@`: `aiohttp` turns it into Basic authentication, and combined with a token every request raises `ValueError`.
- `token`: an [API token](sign-in.md#api-tokens). With `None` (the default), requests carry no `Authorization` header. A server that lists your machine in `web_api.trusted_proxies` admits those requests anyway (see [Trusted Proxies](sign-in.md#trusted-proxies)). Any string is sent as given, including an empty one (such as from an unset environment variable), which the server rejects with a 401 instead of falling back to that trust.
- `request_timeout`: seconds allowed for each request, including reading the whole response. It must be a positive, finite number. `reload_all()` and `reload_changed()` wait at least five minutes by default, though they still give up on connecting after `request_timeout`.

`token` and `request_timeout` are keyword-only.

`action()` waits for the action to finish, and a reload or start includes the app's `on_initialize()`. It first waits for the actions or automatic reload already running, and for earlier actions on the same app. Actions queued together, on any app, finish together. For an app that takes longer than 10 seconds to start, pass that call a longer `timeout`. Your other calls keep the short one, which notices quickly when the server is down:

```python
--8<-- "pages/web-ui/snippets/python_client_timeout.py:slow"
```

The client's HTTP requests never follow redirects. Hassette's API doesn't redirect, so a redirect means something in front of it did. Usually that's a forward-auth proxy, such as Authelia or Authentik, sending the request to its login page. The client raises `RedirectError`, and its `location` attribute holds the login page's URL. The WebSocket handshake in `listen()` does follow a redirect. When the redirect doesn't end in a WebSocket, `listen()` still raises `RedirectError`, built from the first redirect's status and `location`.

## Methods

Each API route meant for programs has a method. [Routes without a method](#routes-without-a-method) lists the rest. Each method returns a `hassette-wire` model, or a list of them. `get_execution()` returns `None` when no execution has that ID.

| Method | Route |
|---|---|
| `get_health()` | `GET /api/health` |
| `get_liveness()` | `GET /api/health/live` |
| `get_ready()` | `GET /api/health/ready` |
| `get_apps()` | `GET /api/apps` |
| `get_app(app_key)` | `GET /api/apps/{app_key}` |
| `action(app_key, action, *, instance=None, timeout=None)` | `POST /api/apps/{app_key}/{action}` or `POST /api/apps/{app_key}/instances/{instance}/{action}` |
| `reload_changed(*, timeout=None)` | `POST /api/apps/reload` with `{"changed_only": true}` |
| `reload_all(*, timeout=None)` | `POST /api/apps/reload` |
| `set_debug_capture(app_key, enabled, *, instance=None)` | `PUT /api/apps/{app_key}/debug` or `PUT /api/apps/{app_key}/instances/{instance}/debug` |
| `press_button(app_key, instance, key)` | `POST /api/apps/{app_key}/instances/{instance}/buttons/{key}/press` |
| `set_switch(app_key, instance, key, on)` | `POST /api/apps/{app_key}/instances/{instance}/switches/{key}/turn_on` or `.../turn_off` |
| `get_app_config(app_key)` | `GET /api/apps/{app_key}/config` |
| `get_app_source(app_key)` | `GET /api/apps/{app_key}/source` |
| `get_app_grid()` | `GET /api/telemetry/app-grid` |
| `get_app_health(app_key)` | `GET /api/telemetry/app/{app_key}/health` |
| `get_app_listeners(app_key)` | `GET /api/telemetry/app/{app_key}/listeners` |
| `get_app_activity(app_key)` | `GET /api/telemetry/app/{app_key}/activity` |
| `get_app_jobs(app_key)` | `GET /api/telemetry/app/{app_key}/jobs` |
| `get_app_blocking_findings(app_key)` | `GET /api/telemetry/app/{app_key}/blocking` |
| `get_timeline()` | `GET /api/timeline` |
| `get_blocking_findings()` | `GET /api/telemetry/blocking/findings` |
| `get_unattributed_blocking()` | `GET /api/telemetry/blocking/unattributed` |
| `get_executions()` | `GET /api/telemetry/executions` |
| `get_listener_executions(listener_id)` | `GET /api/telemetry/listener/{listener_id}/executions` |
| `get_listener_misses(listener_id)` | `GET /api/telemetry/listener/{listener_id}/misses` |
| `get_job_executions(job_id)` | `GET /api/telemetry/job/{job_id}/executions` |
| `get_execution(execution_id)` | `GET /api/telemetry/execution/{execution_id}` |
| `get_telemetry_status()` | `GET /api/telemetry/status` |
| `get_counter_history()` | `GET /api/diagnostics/counters` |
| `get_listeners()` | `GET /api/bus/listeners` |
| `get_jobs()` | `GET /api/scheduler/jobs` |
| `trigger_job(job_id)` | `POST /api/scheduler/jobs/{job_id}/trigger` |
| `get_recent_logs()` | `GET /api/logs/recent` |
| `get_execution_detail(execution_id)` | `GET /api/executions/{execution_id}` |
| `get_target_calls()` | `GET /api/calls` |
| `get_called_targets()` | `GET /api/calls/targets` |
| `set_log_level(logger, level)` | `PUT /api/logs/level` |
| `get_config()` | `GET /api/config` |

`app_key` is the app's key from `hassette.toml`. `action` is `"start"`, `"stop"` or `"reload"`. An app configured with several instances acts on all of them unless you pass `instance=` with one instance's name.

`reload_changed()` loads edited code and config and restarts only the apps those edits affect, as [Reload changed](manage-apps.md#reload-changed) does. `reload_all()` restarts every running or failed app, as [Reload all](manage-apps.md#reload-all) does. Both return normally even when some apps failed. Every app came back only if each entry in `apps` has the result `succeeded`. `apps` is empty when `reload_changed()` found nothing to do. Each call answers once every restart has finished, so both wait five minutes, or `request_timeout` if that's longer. Pass `timeout` to change that.

`press_button()` and `set_switch()` send a command to a button or switch an app instance declares through `self.integration`, and return as soon as Hassette has published the command, not once the handler has run. Commands are accepted while the instance is running, and may be accepted briefly around its start and stop.

!!! warning "An accepted command can still be dropped"
    A successful `press_button()` or `set_switch()` means Hassette accepted and published the command, not that the app's handler ran. The handler's [execution mode](../core-concepts/bus/execution-modes.md) can still drop it. The default, `single`, skips a command that arrives while the previous one is still running, and a `queued` handler skips one when its queue is full. Each skip is recorded as a [near-miss](../core-concepts/bus/filtering.md#near-misses) (`hassette listener <id> --misses`). A `restart` handler runs the new command and cancels the earlier one, which shows up as a cancelled execution. The app chooses the mode with `mode=` when it [declares the button or switch](../core-concepts/apps/integration-entities.md). A command accepted while the instance or Hassette is shutting down can be lost with no record beyond a debug log line. None of this appears in the response, so check the handler's executions and near-misses to see what happened.

Each instance's declared entities, with their current state, are in `get_apps()`'s `AppInstance.entities`; every other method that returns instances leaves `entities` as `None`. The listing's `boot_id` and `entity_revision` say how fresh those entities are: `entity_revision` goes up with every change, and comparing two revisions only makes sense when both listings carry the same `boot_id`.

An entity's `available` is `False` only while its app has [marked it unavailable](../core-concepts/apps/integration-entities.md#unavailable-entities); its `value` is then `None` and its `attributes` empty. `True` doesn't mean the entity is usable: a stopped instance's entities keep the mark they last had, so check the instance's `status` too.

Filters such as `since`, `limit`, `instance_name` and `source_tier` are keyword-only and use the server's own parameter names. `since` is a Unix timestamp in seconds. A filter you leave as `None` isn't sent, so the server applies its own default. For `instance_name` that means every instance of the app, and a name no row carries answers empty rather than an error. For `get_recent_logs()` and `get_execution_detail()`, an unsent `author` leaves out Hassette's own lines below WARNING. On `get_recent_logs()` that holds even when `level` asks for `INFO` or `DEBUG`. Pass `author="all"` to include them.

A method returning a list fails as a whole when any one item doesn't match its model, so a schema change shows up as an error rather than as missing rows.

### Routes without a method

An API route with no client method exists only for the web UI, and may change whenever the web UI does. `hassette-wire` still exports the models for these routes, because it defines the whole API. A request or response model that only these routes use says so in its docstring, which also covers the models nested inside it.

`GET /api/logs` and `GET /api/logs/counts` are on this list, so they aren't meant for other programs. `get_recent_logs()` is the supported way to read the log. It returns the newest matching lines, up to `limit`, and has no paging or totals. `since` and `until` narrow the range.

| Route | What it's for | What a program uses instead |
|---|---|---|
| `GET /api/logs` | Paging through the log | `get_recent_logs()` |
| `GET /api/logs/counts` | Filter counts on the Logs page | No total; `get_recent_logs()` returns the lines, up to `limit` |
| `GET /api/timeline/counts` | Totals in the timeline's filter menus | No totals; `get_timeline()` returns the entries a page at a time, and `cursor` gets the next page |
| `GET /api/executions/{execution_id}/repeats` | Stepping through a repeated failure | `get_timeline()` without `fold_failures`, which lists every failure |
| `GET /api/telemetry/app/{app_key}/last-runs` | The last run of each handler and job | When each last ran, skipped runs included: `last_invoked_at` from `get_app_listeners()` and `last_executed_at` from `get_app_jobs()` |
| `GET /api/diagnostics/history` | Restarts, lost connections, service failures and freezes in a time range | `get_timeline()` for everything but freezes. `get_blocking_findings()` and `get_unattributed_blocking()` summarize freezes, and may leave out one that happened once |
| `GET /api/entities/names` | Showing entity names | `friendly_name` in Home Assistant's states |
| `GET /api/entities/{entity_id}/history` | An entity's states around a moment | Home Assistant's own history API |
| `GET /api/auth/status` | Whether to show the login or setup page | Nothing; an API token works either way |
| `POST /api/auth/setup` | Creating the account | `hassette account create` on the server |
| `POST /api/auth/session` | Logging a browser in | The client's `token`, sent on every request |
| `DELETE /api/auth/session` | Logging a browser out | Nothing; the client has no session |
| `GET /api/auth/account` | The Account page | Nothing; an API token can't manage the account |
| `PUT /api/auth/account/password` | Changing the password | Nothing; an API token can't manage the account |
| `GET /api/auth/tokens` | Listing API tokens | Nothing; an API token can't manage tokens |
| `POST /api/auth/tokens` | Creating an API token | Nothing; an API token can't manage tokens |
| `DELETE /api/auth/tokens/{token_id}` | Revoking an API token | Nothing; an API token can't manage tokens |
| `DELETE /api/auth/tokens/current` | Revoking a login's token | `hassette logout`, for a token `hassette login` made |
| `POST /api/auth/addon-token/replace` | Replacing the add-on's token | Nothing; an API token can't manage tokens |

## Handling errors

Every network or server failure raises a subclass of `HassetteClientError`. You never see a raw `aiohttp` or `pydantic` exception for one, so a single `except HassetteClientError` covers everything that can go wrong on the network or the server.

```python
--8<--
pages/web-ui/snippets/python_client_errors.py:imports
pages/web-ui/snippets/python_client_errors.py:handle
--8<--
```

This table lists every failure. The last two rows are bugs in the calling code rather than failures to recover from, and `except HassetteClientError` doesn't catch them:

| Exception | Raised for | Caught by `HassetteClientError` |
|---|---|---|
| `HassetteHTTPError` and its subclasses | An error status from Hassette or a proxy in front of it (table below) | Yes |
| `HassetteConnectionError` | No response at all: connection refused or reset, a DNS or TLS failure, or a malformed `base_url` | Yes |
| `HassetteTimeoutError` | No complete response within `request_timeout`, or the call's own `timeout` | Yes |
| `ResponseValidationError` | A response that doesn't match its model: a renamed or removed field | Yes |
| `UnexpectedResponseError` | A success response that isn't JSON, such as a proxy's login page or the web UI's HTML. A subclass of `ResponseValidationError` | Yes |
| `UnsupportedServerVersionError` | A server older than this client supports. Only `check_server_version()` raises it | Yes |
| `ValueError` | A `request_timeout` or `timeout` that isn't a positive, finite number. A path argument that is empty, `.` or `..`, or contains `/`, raised before any request. Also a token containing a control character such as a newline, or a token combined with `user:password@` in `base_url` or a session created with `auth=`, raised by `aiohttp` on the first request. A class in `listen()`'s `types` that isn't a stream message, or is `ConnectedWsMessage`, raised before connecting | No |
| `RuntimeError` | A session that's already closed, raised by `aiohttp` itself. The client never closes the session you pass in | No |

A malformed `base_url` raises `HassetteConnectionError` rather than `ValueError`, so a Home Assistant config flow can show the same "cannot connect" error for a bad URL as for an unreachable one.

Each error response from Hassette carries a [problem `code`](api-errors.md), a machine-readable reason such as `app_not_found`. The client picks the exception from that code first, then from the HTTP status. In the table below, `A → B` means `B` is a subclass of `A`, so `except NotFoundError` also catches `AppNotFoundError`.

| Exception | Raised for |
|---|---|
| `RedirectError` | Any 3xx |
| `BadRequestError` → `InvalidAppKeyError` | 400 |
| `AuthenticationError` | 401: a missing or wrong token |
| `ForbiddenError` → `PathTraversalError` | 403 |
| `NotFoundError` → `AppNotFoundError`, `InstanceNotFoundError`, `SourceNotFoundError` | 404 |
| `ConflictError` → `BootstrapNotReleasedError`, `AppBlockedError`, `ReloadConfigInvalidError`, `NeedsRestartError`, `JobNotRegisteredError`, `InstanceNotRunningError`, `EntityNotDeclaredError` | 409 |
| `RequestValidationError` | 422: the server rejected a parameter |
| `ServerError` → `ActionFailedError`, `SourceUnavailableError` | 5xx |
| `GatewayError` | 502 or 504 from a proxy in front of Hassette |
| `ServiceUnavailableError` → `DatabaseUnavailableError` | 503 |

Most scripts only need a few of these: `HassetteConnectionError` and `HassetteTimeoutError` for an unreachable server, `AuthenticationError` for a bad token, and the `AppNotFoundError` family for a mistyped key.

Every HTTP error carries `status`, `code`, `detail` and `problem`, the whole parsed error body. The message includes Hassette's `detail`. When the body isn't a Hassette error, such as a proxy's HTML error page, `code`, `detail` and `problem` are `None`, and the message gives only the media type and size. The start of the body is on `body_excerpt`, kept out of the message so a proxy's page doesn't end up in your logs. `UnexpectedResponseError` has a `body_excerpt` too.

### Reading a "no such endpoint" error

A `NotFoundError` whose `code` is `not_found`, or an error whose `code` is `method_not_allowed`, means the server has no such endpoint at all. That's different from `app_not_found` and its siblings, which mean the endpoint exists but the thing you named doesn't. It has three usual causes:

- The server is older than the client and doesn't have the endpoint yet. `check_server_version()` catches this up front (see [Talking to an older or newer server](#talking-to-an-older-or-newer-server)).
- `base_url` has an extra path, such as `http://127.0.0.1:8126/api`, so every request goes to `/api/api/...`.
- An action name the server doesn't know. `action()` sends whatever you pass and leaves the check to the server, so a client can use an action a newer server added.

A `base_url` that points somewhere outside the API, such as the web UI's root path behind a proxy, gets the web UI's HTML instead, and raises `UnexpectedResponseError`.

### Retrying

The client never retries. The exception class tells you whether a retry can help:

- **Worth retrying with backoff:** `BootstrapNotReleasedError`, raised when apps can't start yet because Hassette hasn't connected to Home Assistant and loaded its initial state, and `ServiceUnavailableError` on a read. Any failure on a read (a `get_*` method) is also safe to retry.
- **Outcome unknown on a write:** `HassetteTimeoutError`, `HassetteConnectionError`, `GatewayError`, `UnexpectedResponseError`, `ServiceUnavailableError` (Hassette never answers a write with 503, so it came from a proxy), and any `ServerError` other than `ActionFailedError` (an unexpected server error can happen partway through). The server may or may not have received an `action()`, `reload_changed()`, `reload_all()`, `trigger_job()`, `press_button()` or `set_switch()`, or may still be working on it. An action also waits for work already running on any app, so a timed-out `action()` can still be queued and run later. A proxy can give up with a 502 or 504 while Hassette is still reloading the app. A connection error can also be permanent, such as a TLS certificate problem or a bad URL.

`ActionFailedError` is different: the action ran and failed on at least one instance, and its `problem` says why. `problem.detail` names each instance that didn't succeed, and `problem.outcomes` lists what the action did to every instance. Before sending a write again after one of those, check whether it already happened. `start` and `stop` are safe to send again, since starting a running app or stopping a stopped one does nothing, unless an instance needs a restart. So is `reload_changed()`, which restarts only what has changed since. `reload`, `reload_all()`, `trigger_job()` and `press_button()` aren't: each one sent again reloads the app or apps, runs the job, or presses the button a second time, so check the app's status or the handler's executions first.

`NeedsRestartError` from `action()` means an instance the action targeted needs a Hassette restart, so nothing was done to it. The app's other instances were still acted on, as `problem.outcomes` shows. Retrying won't help until Hassette restarts. It subclasses `ConflictError`, so code that retries every `ConflictError` should catch `NeedsRestartError` first. See [Instances that need a restart](../operating/index.md#instances-that-need-a-restart).

A `ResponseValidationError` on a write whose `status` is 2xx usually means Hassette already carried out the request and only its answer didn't parse, so it shouldn't be sent blindly again. The client can't prove the 2xx came from Hassette, though: a proxy in front of it can answer 2xx too. Check the app's status or the job's executions, as above, before deciding. An `UnexpectedResponseError` is the clear case of an answer that didn't come from Hassette.

This retries a `start` with exponential backoff and jitter, so many clients recovering at once don't all hit the server in the same second:

```python
--8<--
pages/web-ui/snippets/python_client_errors.py:imports
pages/web-ui/snippets/python_client_errors.py:retry
--8<--
```

Inside Home Assistant, don't retry in the integration at all. Raise `ConfigEntryNotReady` during setup and let Home Assistant retry it, and let the coordinator's next poll be the retry for reads.

## Health probes

`get_ready()` and `get_telemetry_status()` return their result even when the server answers 503, because for those two endpoints the 503 is the answer. Check `ready` on the `get_ready()` result, or `degraded` on the `get_telemetry_status()` result, rather than catching an error. A 503 whose body isn't that result, such as a proxy's page reporting that Hassette is down, raises `ServiceUnavailableError` from these two as well. Every other method raises on any 503. [Configure Health Checks](health-endpoints.md) explains what each endpoint reports.

## Streaming entity state

`get_apps()` returns a snapshot. `listen()` opens Hassette's WebSocket stream, which pushes a declared sensor or switch the moment its app sets it. This complete script prints every entity, then each change as it arrives. It also refetches the listing every 60 seconds, and reprints it unless a newer change arrived during the fetch:

```python
--8<-- "pages/web-ui/snippets/python_client_stream.py"
```

Both callbacks are async functions. `on_message` takes the parsed message. The `on_connected` callback, `refresh` here, takes no arguments.

`listen()` connects with the client's session and token and waits until the stream is receiving. It awaits `on_connected()`, then awaits `on_message` for each message whose type is in `types`, one at a time, in the order the server sent them. Other types are skipped without being parsed, including types a newer Hassette adds, so a change to a message the client doesn't listen for never breaks the stream. The message classes come from `hassette_wire`. `AppStatusChangedWsMessage` is the other one an integration usually wants, for an instance starting or stopping; [App status](#app-status) covers how to apply it.

`listen()` never returns and never reconnects, so run it as a background task. When the stream ends, it raises `HassetteConnectionError`: the server closed it, the connection stopped answering the heartbeat sent every 30 seconds, or it was reset. Reconnecting is the caller's decision. Cancel the task to close the stream.

In the script, `asyncio.TaskGroup` runs the stream and the timed fetch (`poll`) together. When the stream drops, the group cancels the timed fetch and raises an exception group. Its `exceptions` attribute lists what the tasks raised. `except*` matches errors inside a group; a plain `except HassetteClientError` doesn't. A failed fetch, such as one that times out, also ends the stream, and the same `except*` clause catches it.

A bad token raises `AuthenticationError`, as on any other method. A Hassette server older than the release that added `listen()` rejects the token with a bare 403 instead, which raises `ForbiddenError`, and it sends no entity messages at all, so the poll described below matters there even more.

Each `EntityStateChangedWsMessage` carries one entity's full state, in the same shape as an entry of `AppInstance.entities`, plus the `boot_id` and `entity_revision` it was committed at. Apply messages by these rules:

- **Same boot, newer revision.** Apply a pushed entity only when its `boot_id` equals the `boot_id` of the listing last applied and its `entity_revision` is newer than the last one applied. Ignore a message from any other boot rather than treating it as a restart. If Hassette restarts while a listing fetch is in flight, the old socket can still deliver deltas from the old boot after the new boot's listing is applied, and the reconnect brings that listing anyway. Messages reach each client in revision order, but a fetched listing can already include a change whose message is still on its way.
- **Revisions skip.** `entity_revision` counts every change across all of Hassette's instances, and adding or removing entities when an instance starts moves it too. A gap between two messages doesn't mean one was missed.
- **A client that falls too far behind is disconnected.** Hassette closes its stream instead of skipping messages, so `listen()` raises `HassetteConnectionError`. Refetch `get_apps()` in `on_connected()` on every connect, including the first: changes made while the stream was closed appear only in that listing.
- **Entities appear and disappear through the listing.** The stream reports new state only for entities that already exist. A new or removed entity shows up in the next `get_apps()`, so keep fetching it on a timer too.

### App status

Each `AppStatusChangedWsMessage` reports one instance's new `status`, plus `app_status`, the app's overall status after the change, and the `status_revision` it was written at. Every `AppSummary` that `get_apps()`, `get_app()` and the app grid return carries the `status_revision` it was read at. The two numbers come from one counter, so a message and a snapshot compare directly:

- **Strictly newer wins.** Apply a message to an app only when its `status_revision` is greater than the `status_revision` of the `AppSummary` you last applied for that app. On a tie, keep the summary. Write `>`, not `>=`.
- **Refetch on `AppsChangedWsMessage`.** Disabling or blocking an app, and other config changes, can change status without sending `AppStatusChangedWsMessage`. They send `AppsChangedWsMessage` once the load pass ends, so listen for it and refetch.
- **Refetch health on `ConfigReadWsMessage`.** Hassette sends it after reading its config again, whether it applied the config or rejected it. `get_health().config_reload_error` says which.
- **No boot check needed.** `status_revision` is seeded from the server's clock, so it keeps increasing across restarts and a summary from before a restart doesn't outrank a message from after it. `boot_id` still tells you a restart happened, if you keep other state per server process.
- **Revisions skip.** Writes that send no message move `status_revision` too, so a gap doesn't mean a message was lost. As with entity messages, a client that falls too far behind is disconnected, and the fetch after reconnecting catches it up.

!!! warning "A clock that steps backwards hides status messages"
    If the server's clock steps backwards across a restart (a device with no battery-backed clock, before it syncs time), the summaries you kept from before the restart outrank every new `AppStatusChangedWsMessage`, and those messages are ignored. The next `get_apps()` replaces the kept summaries and fixes it, which is one more reason to keep fetching on a timer.

For availability, read each instance's `status`, not the app-level `app_status`: an app with several instances reads `starting` or `stopping` while any one of them is restarting.

## Talking to an older or newer server

`hassette-client` is released alongside Hassette, but the two often upgrade at different times. A freshly installed client may meet last month's server, or a Home Assistant integration may update its client before Hassette. Three rules cover the gap:

- `check_server_version()`, called once after connecting, makes an older server fail clearly instead of halfway through.
- `UnknownValue` needs handling wherever code uses `match` on a status.
- The client tolerates everything else a newer server changes.

### A newer server

Some fields hold one of a fixed set of values, such as an app's `status` (`running`, `stopped`, and so on). Most are *open*: a newer server may add a value this client has never heard of. The client parses that value as a `hassette_wire.UnknownValue` instead of failing. `UnknownValue` is a `str` subclass holding exactly what the server sent, so printing or comparing it still works. A few fields are *closed*, such as `source_tier`, a log line's `author`, and log levels. Their values are fixed, and an unknown one raises `ResponseValidationError`.

`app.status` from [First request](#first-request) is an open field. This loop, inside `main()`, handles a status the client doesn't know:

```python
--8<--
pages/web-ui/snippets/python_client_skew.py:unknown-imports
pages/web-ui/snippets/python_client_skew.py:unknown
--8<--
```

`case UnknownValue() as unknown:` matches only unrecognized values; `case status:` takes everything else. Against a server newer than the client, it prints a line like `porch_lights: 'paused' is newer than this client`.

The client also ignores response fields it doesn't know: they don't appear on the returned model.

### An older server

Against an older server, a new method fails later with a `not_found` error. A new filter, such as `since=`, is silently ignored by the server: the call returns unfiltered data with no error. `check_server_version()` catches both up front. Call it once, when setting up a connection:

```python
--8<--
pages/web-ui/snippets/python_client_skew.py:check-imports
pages/web-ui/snippets/python_client_skew.py:check
--8<--
```

Against a server that's too old, it prints a message like:

```text
hassette server 0.40.0 reports no API schema, older than 8, the oldest this hassette-client supports: upgrade the hassette server, or install an older hassette-client
```

The message names the two fixes: upgrade Hassette, or pin `hassette-client` to the release matching the server.

The check compares API schema numbers, not Hassette's release version. Each server reports its API schema, an integer, as `api_schema_version` in `get_health()`. The number rises when the API gains something this client needs. A server released before the schema existed reports none, which counts as `0`. `MIN_API_SCHEMA_VERSION`, exported from `hassette_client`, is the oldest schema this client release works with. The check is exact for released servers. A server running from a git checkout reports the schema of the most recent bump, which can predate API added since, because the schema is bumped once per release.

Nothing calls `check_server_version()` automatically, so `get_health()` and the rest still work against an older server, for example to show its status.

### What each side tolerates

| Server change | Client older than the server | Client newer than the server (after `check_server_version()` passes) |
|---|---|---|
| New response field | Ignored | The client never requires a field this server lacks |
| New value in an open field | Parsed as `UnknownValue` | Doesn't arise: the client knows every value the server sends |
| New value in a closed field | `ResponseValidationError`; upgrade the client. Hassette releases this as a breaking change | Doesn't arise |
| New problem code | Raises the exception for its HTTP status; `exc.problem.code` is an `UnknownValue` | Doesn't arise |
| New route or action | No method for a new route. A new action works through `action()`, which sends any name | Doesn't arise: the check guarantees the server has it |
| New query parameter | Not sent; the server uses its default | Doesn't arise: the check guarantees the server has it |
| New request body field | Not sent; the server uses its default | Not checked: the server may ignore it or answer 422 |
| Renamed, removed or retyped field | `ResponseValidationError`. Hassette releases this as a breaking change | `ResponseValidationError` |

??? note "How Hassette tests these guarantees"
    Every code change to Hassette runs two checks. A wire-compatibility check compares the API with the latest release in both directions. It fails on a new required response field or a removed field unless the change is released as breaking. A client floor check runs the client against the oldest release reporting `MIN_API_SCHEMA_VERSION`. Every method and query parameter the client uses must exist there, and every response field the client requires must be present with the same type, or the change has to raise the API schema. Neither check covers a new value in a closed field or a request body field, and neither proves an endpoint means the same thing on both releases.

## Logging

The client logs under the `hassette_client` logger, at DEBUG only: each request's method, path, query parameter names and timeout; each response's status, media type, size and duration; each exception as it's raised, with the underlying `aiohttp` error type; and each judgment call, such as parsing a body that had no `Content-Type`. It never logs the token, cookies, body content, or a username or password in `base_url`. Nothing is logged above DEBUG, since every problem it notices is also raised, and your code decides how serious it is.

To see it in Home Assistant, add the logger to `configuration.yaml`:

```yaml
logger:
  logs:
    hassette_client: debug
```

## Parsing saved responses

`parse_response(response_type, payload)`, also exported from `hassette_client`, parses a JSON body exactly the way the client's methods do. It checks saved responses against a client release without a running server.

This example parses a `get_health()` response saved as `health.json`, then prints the server's status:

```python
--8<-- "pages/web-ui/snippets/python_client_parse.py"
```

`payload` is the raw JSON as `str` or `bytes`, not a decoded dict. Pass the model the matching method returns, or a type built from one, such as `list[Execution]`.

## Next steps

- [API Error Responses](api-errors.md) lists every problem code and the endpoints that return it.
- [Configure Health Checks](health-endpoints.md) covers what the health endpoints report.
- [Sign-in and API Tokens](sign-in.md) covers tokens and trusted proxies.

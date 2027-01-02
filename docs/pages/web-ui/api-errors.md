# API Error Responses

Every error response from the web API (paths under `/api`) is an [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457.html) problem details body, served as `application/problem+json`. Its `code` member names the reason for the failure. A client branches on `code`, never on the message text.

```json
{
  "type": "about:blank",
  "title": "Conflict",
  "status": 409,
  "detail": "App 'garage_door' is left out by only_apps or --app",
  "code": "app_blocked"
}
```

## Body members

| Member | Contents |
|---|---|
| `type` | Always `about:blank`. `code` carries the specific meaning. |
| `title` | The HTTP reason phrase for `status`, such as `Not Found` or `Unprocessable Content`. |
| `status` | The HTTP status code, repeated from the response. |
| `detail` | A human-readable explanation of this failure. Clients display it and don't parse it. |
| `code` | The machine-readable reason. One of the codes below. |
| `outcomes` | Only on an error from an app action that acted on at least one instance: what the action did to each instance. See [App action outcomes](#app-action-outcomes). |

A body carries these members and no others. Headers such as `Allow` on a `405` and `X-Max-Body-Bytes` on a `413` still arrive on the response.

## Endpoint codes

These codes come from specific endpoints. Each endpoint lists the ones it can return under `x-problem-codes` on each error response in the interactive API docs at `/api/docs`.

| Code | Status | Meaning |
|---|---|---|
| `invalid_app_key` | 400 | The app key in the path is not a valid app key. |
| `app_not_found` | 404 | No app with this key is configured. |
| `instance_not_found` | 404 | The app's current config has no instance with this name. |
| `bootstrap_not_released` | 409 | App bootstrap prerequisites aren't ready yet. Retry the start or reload later. |
| `app_blocked` | 409 | The app is left out by `only_apps` in `hassette.toml`, or by the [`--app` option of `hassette run`](../cli/commands.md#hassette-run). Either one runs only the named apps. Retrying won't help: add the app to `only_apps` and [reload the config](manage-apps.md#reload-changed), or restart Hassette with the app included in `--app` or without the option. |
| `reload_config_invalid` | 409 | `POST /api/apps/reload` found `hassette.toml` or another config source invalid, so no app was reloaded. `detail` names each setting to fix, or the file and position of a TOML syntax error. It never shows the value of a secret setting such as `token`, but it can quote another rejected value, such as an unknown time zone. |
| `needs_restart` | 409 | A targeted instance needs a Hassette restart, so the start, stop, or reload did nothing to it. Retrying won't help until Hassette restarts. |
| `action_failed` | 500 | A start, stop, or reload failed on at least one targeted instance. `detail` names each one with its failure. |
| `database_unavailable` | 503 | The database could not be read. |
| `home_assistant_unavailable` | 503 | The answer comes from Home Assistant, and it couldn't be read. |
| `source_not_found` | 404 | The app's source file doesn't exist. |
| `path_traversal` | 403 | The app's source path resolves outside its app directory. |
| `source_unavailable` | 500 | The app's source file exists but could not be read. |
| `invalid_credentials` | 401 | The username or password is wrong. Also sent when changing the password with a wrong current one. |
| `invalid_setup_code` | 401 | The setup code isn't the one Hassette printed on its latest start. |
| `sign_in_paused` | 429 | [Too many wrong passwords](sign-in.md#too-many-wrong-passwords). `Retry-After` says how many seconds until the next try. |
| `account_exists` | 409 | The server already has its account. |
| `no_account` | 409 | The server has no account yet. |
| `api_token_not_allowed` | 403 | An API token can't manage the account or other tokens. The web UI does both. |
| `api_token_not_found` | 404 | There is no such API token. |
| `addon_token_not_revocable` | 409 | The Home Assistant add-on's own token can be replaced, but not revoked. |
| `addon_announce_failed` | 502 | Home Assistant didn't confirm the add-on's new token, so the old one still works. |
| `job_not_registered` | 409 | The scheduled job has no live registration (never registered, or removed since the caller saw it), the app that owns it is stopping, or its scheduler isn't running. |
| `instance_not_running` | 409 | A button press or switch command targets an app instance that exists but isn't running. |
| `entity_not_declared` | 409 | A button press or switch command names a key the running instance doesn't declare on that platform. |

The three `409` codes on the app action endpoints (`POST /api/apps/{app_key}/start` and the others) mean different things. `bootstrap_not_released` clears on its own once Hassette finishes connecting, so a retry succeeds. `app_blocked` does not clear until `only_apps` or `--app` names the app. `needs_restart` does not clear until Hassette restarts.

An action is never rejected because another one is running. It waits for the work already running, on any app, and for earlier actions on the same app. Actions queued together, on any app, finish together. A client that times out first doesn't cancel the action, so it can still run. The app's status shows whether a start or stop ran, and Hassette's log shows whether a reload did.

The two `409` codes on the entity command endpoints (`POST /api/apps/{app_key}/instances/{instance_name}/buttons/{key}/press` and `.../switches/{key}/turn_on` or `/turn_off`) differ in whether a retry can help. `instance_not_running` clears once the instance starts again, for example after a reload finishes. It doesn't clear by itself for a disabled app, which stays stopped until someone starts it by hand or enables it in config. For an app the `--app` filter excludes, it can't clear until the filter changes. Check the app's `status` before retrying. `entity_not_declared` does not clear until the instance's declarations change. An app or instance that doesn't exist at all answers `app_not_found` or `instance_not_found` instead.

`POST /api/apps/reload`, which reloads every running or failed app, or only the changed ones, returns `bootstrap_not_released` or `reload_config_invalid` when the reload couldn't run. Otherwise it answers `200`, even when some apps failed or nothing had changed. See [Reload outcomes](#reload-outcomes).

## App action outcomes

An app action (`POST /api/apps/{app_key}/start`, `/stop`, `/reload`, and the per-instance `/instances/{instance_name}/...` forms) finishes before it answers, and reports what it did to each instance it targeted. A whole-app action targets every configured instance. A stop or reload also targets any instance Hassette still tracks outside the current config, and a reload only stops those. Each entry in `outcomes` has these members:

| Member | Contents |
|---|---|
| `instance_name` | The instance's name. |
| `result` | `succeeded`, `failed`, or `refused`. |
| `needs_restart` | Whether the instance needs a Hassette restart after this action. |
| `left_stopped` | Whether a reload left the instance [stopped](manage-apps.md#how-long-a-stop-lasts), because it was stopped on purpose or never started. It is also set when the reload stopped the instance because its app is now disabled in the config. Its `result` is `succeeded`. |
| `unchanged` | Whether the instance was already running for a start, or already stopped for a stop, so nothing was done. Its `result` is `succeeded`. |
| `reason` | The failure or refusal. On a success, a note on anything beyond a plain success, such as `already running`, why a reload left it stopped, or that newer app code is on disk than the code the instance runs. A failed start or reload can end with the same newer-code note. Otherwise `null`. When a reload's stop failed, the reason also names that stop failure, whether the restart then succeeded or failed. |

`refused` means the instance needs a Hassette restart from an earlier action: its last shutdown left work that may still be running, so Hassette doesn't start, stop, or reload it again. An instance this action left needing a restart is `failed` with `needs_restart` set.

The worst outcome sets the response:

- Any `failed` instance: `500` `action_failed`.
- Otherwise, any `refused` instance: `409` `needs_restart`.
- Otherwise: `200`, with `outcomes` in the `ActionResponse` body.

So a whole-app action that worked on two instances and failed on a third answers `500`, and its `outcomes` still shows the two that worked. On an error, `detail` names each instance that didn't succeed, with its reason, after a count of how many did:

```json
{
  "type": "about:blank",
  "title": "Conflict",
  "status": 409,
  "detail": "Stopped 1 of 2 instances of app 'lights'; 'porch' needs a hassette restart (flagged at 2024-01-01T12:00:00-06:00[America/Chicago]: on_shutdown timed out)",
  "code": "needs_restart",
  "outcomes": [
    {"instance_name": "hall", "result": "succeeded", "needs_restart": false, "reason": null, "left_stopped": false, "unchanged": false},
    {"instance_name": "porch", "result": "refused", "needs_restart": true, "reason": "needs a hassette restart (flagged at 2024-01-01T12:00:00-06:00[America/Chicago]: on_shutdown timed out)", "left_stopped": false, "unchanged": false}
  ]
}
```

An `app_blocked` or `app_not_found` answer usually has no `outcomes`. It carries them only when a config change picked up together with the request stopped the app. An `internal_error` has no `outcomes` either, but the action may have stopped or started some instances before it failed. The app's status shows what it is now. The remaining errors from these endpoints are answered before any instance is touched, and have no `outcomes`.

## Reload outcomes

`POST /api/apps/reload` takes an optional body. `{"changed_only": true}` restarts only the apps an edit affects ([Reload changed](manage-apps.md#reload-changed)). Without it, every running or failed app restarts ([Reload all](manage-apps.md#reload-all)).

Either way it answers `200` once every restart has finished or failed. The status is `200` even when apps failed or were refused, and the body reports them:

```json
{
  "apps": [
    {
      "app_key": "garage_door",
      "action": "reload",
      "result": "failed",
      "outcomes": [
        {
          "instance_name": "garage_door",
          "result": "failed",
          "needs_restart": false,
          "reason": "the app class failed to load: No module named 'notify'",
          "left_stopped": false,
          "unchanged": false
        }
      ]
    }
  ],
  "counts": { "succeeded": 0, "failed": 1, "refused": 0 }
}
```

Each entry in `apps` is one app the reload acted on. An app it left alone, such as one stopped by hand or one no edit affects, isn't listed. With `changed_only`, `apps` is empty when nothing changed. A reload of every app also lists an app that [needs a Hassette restart](../operating/index.md#instances-that-need-a-restart) after you remove or disable it in the config. `action` is `start` for an app that wasn't running and now should be, such as one the config added. It is `stop` for an app that was stopped because it should no longer run. It is `reload` otherwise, including for an app that was only refused. `result` is the app's worst instance result, and `counts` tallies the apps by it. `outcomes` has the same members as [above](#app-action-outcomes).

## Codes any endpoint can return

These codes come from routing, authentication, request validation, or an unexpected failure. They apply to every endpoint, so `/api/docs` doesn't list them per endpoint.

| Code | Status | Meaning |
|---|---|---|
| `not_authenticated` | 401 | The request carried no valid login or token. See [Sign-in and API Tokens](sign-in.md). |
| `auth_store_unavailable` | 503 | Hassette can't read the file that holds the account and tokens, so it can't check a login or token. See [Account File Refused](../troubleshooting.md#account-file-refused). |
| `body_too_large` | 413 | The request body is over the 64 KiB limit. `X-Max-Body-Bytes` carries the limit. |
| `validation_failed` | 422 | A path, query, or body value failed validation. |
| `not_found` | 404 | Nothing exists at this path, or no failed run matches the one asked for. |
| `method_not_allowed` | 405 | The path exists but doesn't accept this method. `Allow` lists the methods it does accept. |
| `http_error` | varies | Any other HTTP error, such as a `400` for a request body that isn't valid UTF-8. `status` carries the actual status. |
| `internal_error` | 500 | An unexpected server error. |

Most `validation_failed` bodies summarize each failure as `location: message`, joined by `; `. For example, `Validation failed: query.limit: Input should be greater than or equal to 1`. The summary never repeats the rejected value, so a token pasted into the login page can't come back in the error. An invalid log level or execution ID is reported in a sentence of its own, which does quote the value.

For an unexpected error, an `internal_error` body always carries the same `detail`, `Internal Server Error`. The traceback goes to Hassette's log with the request's method and path, and never into the response. The one exception is an app action sent, waiting or running while Hassette shuts down: its `detail` says that Hassette is shutting down.

The `detail` text of `not_found` and `method_not_allowed` comes from the router and is not stable. Clients match on `code` instead.

## Responses that aren't problem bodies

Two health probes answer `503` with their normal `application/json` status body, not a problem body:

- `GET /api/health/ready` returns its readiness body with a `503` while Hassette is starting or degraded. See [Configure Health Checks](health-endpoints.md).
- `GET /api/telemetry/status` returns its status body with a `503` when the database is degraded.

Endpoints that read history from the database (logs, executions, listeners, jobs, telemetry, app manifests) answer `database_unavailable` when that database can't be read. A few of them still answer `200` when only an optional part of the response is unavailable. For example, `GET /api/telemetry/app-grid` sets each app's `stats` to `null` when the statistics query fails.

A rejected CORS preflight (an `OPTIONS` request whose origin, method, or headers fall outside `cors_origins` and the allowed methods and headers) returns a `400` with a `text/plain` body. Browsers report a failed preflight to the calling script as a network error and never expose its body. Non-browser clients don't send preflights.

The WebSocket at `/api/ws` refuses a connection without a valid credential with the usual `401` `not_authenticated` problem body. Once connected, it reports problems with close codes instead.

## Stability

`code` values are part of the wire contract published in the `hassette-wire` package. Before Hassette 1.0, a code can still be renamed or removed, or have its status changed. Any such change ships as a breaking change, called out in the changelog. New codes can appear in any release, so a client should treat an unrecognized code by its `status`.

The `hassette-wire` package exports the code set as the `ProblemCode` enum and the body as the `ProblemDetail` model.

## Related Pages

- [Web UI](index.md): authentication and the request body limit
- [Configure Health Checks](health-endpoints.md): the readiness and liveness endpoints
- [CLI Configuration](../cli/configuration.md): how the `hassette` CLI reports these errors

# Configuration

All Hassette settings live in `hassette.toml`. Environment variables and CLI flags override TOML values. The configuration controls connection, app discovery (finding and loading your automation classes), the web UI, storage, and runtime behavior.

A minimal `hassette.toml` declares the Home Assistant URL, the apps directory, and one app:

```toml
--8<-- "pages/core-concepts/configuration/snippets/basic_config.toml"
```

The token is the only required credential. `HASSETTE__TOKEN` supplies it via environment variable — put it in a `.env` file next to `hassette.toml` (the recommended setup, shown under [Authentication](#authentication) below), keeping the credential out of version control. [Create a Long-Lived Access Token](../../getting-started/ha_token.md) covers token generation.

## Configuration Sources

Hassette loads settings from five sources, applied in this precedence order (highest wins):

1. **CLI flags**, arguments passed to `hassette` at startup
2. **Environment variables**, prefixed with `HASSETTE__`, using `__` as the nested delimiter
3. **`.env` files**, same key names as environment variables
4. **`hassette.local.toml`**, an optional per-machine overlay on `hassette.toml` (see [Local Overrides](#local-overrides))
5. **`hassette.toml`**, the primary configuration file

When the same setting appears in multiple sources, the higher-precedence source wins.

`.env` files do double duty: they feed settings resolution and are loaded into `os.environ`, so other libraries see those variables too. `import_dot_env_files = false` limits them to settings resolution only — useful when the process environment is managed externally (a container orchestrator, systemd) and `.env` should not leak into it.

## File Locations

--8<-- "pages/core-concepts/configuration/snippets/file_discovery.md"

## Local Overrides {#local-overrides}

A `hassette.local.toml` next to `hassette.toml` overrides it on the current machine. It holds values that shouldn't be committed or shared: a development `base_url`, a debug log level, an app setting that only applies to one host. The same pattern in a project's `.gitignore` keeps overlays out of version control:

```gitignore
--8<-- "pages/core-concepts/configuration/snippets/local_override.gitignore"
```

The local file deep-merges over the base file: it only needs the keys it changes, and every other key in the same table keeps its value from `hassette.toml`.

```toml
--8<-- "pages/core-concepts/configuration/snippets/local_override_base.toml"
```

```toml
--8<-- "pages/core-concepts/configuration/snippets/local_override_overlay.toml"
```

The result uses `localhost`, keeps `log_level = "INFO"`, and runs `presence` with the hall sensor and a 30-second timeout. Environment variables, `.env` files, and CLI flags still override both files.

Every config file has its own overlay, named by inserting `.local` before the extension: `/config/hassette.toml` pairs with `/config/hassette.local.toml`, and `--config-file prod.toml` pairs with `prod.local.toml`. Hassette applies overlays after reading all base files, so an overlay always wins. Hassette watches overlays that exist at startup for changes, the same as `hassette.toml`; an overlay created after startup takes effect on the next restart.

## IDE Support {#ide-support}

`hassette.toml` has a [JSON Schema](https://json-schema.org/) listed on [SchemaStore](https://www.schemastore.org/). Editors with TOML language support — VS Code ([Even Better TOML](https://marketplace.visualstudio.com/items?itemName=tamasfe.even-better-toml)), JetBrains IDEs, and Neovim with [Taplo](https://taplo.tamasfe.dev/) — discover the schema by filename and provide autocomplete, inline validation, and hover documentation for every field.

No editor configuration is needed. The schema is generated from [`HassetteConfig`][hassette.config.HassetteConfig] and stays current with each release.

## Home Assistant URL

`base_url` sets where Hassette reaches Home Assistant. The default is `http://127.0.0.1:8123`. It needs a scheme: `homeassistant.local` alone raises `SchemeRequiredInBaseUrlError` at startup.

Hassette builds two URLs from `base_url`. REST calls go to `/api/`, and the WebSocket goes to `/api/websocket` with `http` mapped to `ws` and `https` to `wss`. `http://homeassistant.local:8123` gives `http://homeassistant.local:8123/api/` and `ws://homeassistant.local:8123/api/websocket`.

A path in `base_url` becomes a prefix for both. A reverse proxy serving Home Assistant under `/ha` uses `https://example.com/ha`, which gives `https://example.com/ha/api/` and `wss://example.com/ha/api/websocket`. A trailing slash adds nothing. Hassette logs both URLs at startup, before it connects:

```text
Home Assistant URLs: REST http://homeassistant.local:8123/api/, WebSocket ws://homeassistant.local:8123/api/websocket
```

## Authentication

The `token` field accepts four aliases: `token`, `hassette__token`, `ha_token`, and `home_assistant_token`. This means the same token can be supplied under any of those names in any source.

The recommended approach is an environment variable or `.env` file so the token stays out of version control:

```
HASSETTE__TOKEN=your_long_lived_access_token
```

`verify_ssl` controls certificate validation. Setting it to `false` allows connections to Home Assistant instances with self-signed certificates. [Create a Long-Lived Access Token](../../getting-started/ha_token.md) covers step-by-step token generation.

## Configuration Sections

[`HassetteConfig`][hassette.config.HassetteConfig] is the Pydantic settings model that backs `hassette.toml`. It organizes settings into named subsections, each mapping to a TOML table:

| TOML section | Controls |
|---|---|
| `[hassette]` | Connection (`base_url`, `verify_ssl`, `token`), timezone, runtime flags, data directory |
| `[hassette.apps]` | Apps directory, the unconfigured-app warning, individual app definitions |
| `[hassette.web_api]` | Web UI and API server host, port, and feature flags |
| `[hassette.cli]` | CLI connect target (`server_url`), TLS verification, and credential settings for querying a remote instance |
| `[hassette.database]` | Storage path, retention, and write-queue settings |
| `[hassette.websocket]` | WebSocket connection and per-operation timeouts |
| `[hassette.logging]` | Log level, format, queue, and per-service overrides |
| `[hassette.lifecycle]` | Startup, shutdown, and per-operation timeouts |
| `[hassette.file_watcher]` | Enable or disable file watching |
| `[hassette.scheduler]` | Job delay thresholds and execution timeouts |

App definitions live inside `[hassette.apps]` as named subsections, as shown in the opening example. [App Configuration](../apps/configuration.md) covers registration details and multi-instance configuration.

## Design Notes

The `HassetteConfig` reference covers every field, its type, and its default. The notes below explain the "why" for fields where the field name alone does not make the intent obvious.

### Timezone {#timezone}

`timezone` sets the IANA timezone name (e.g. `"America/Chicago"`) for wall-clock operations. Scheduler triggers (`Daily`, `Once`, `Cron`), event timestamp conversion, and state model datetime fields all use it. When unset, the process timezone applies.

Docker containers commonly default to UTC. Home Assistant uses a local zone configured by the user. Without an explicit `timezone`, scheduled jobs fire at UTC wall-clock times. `timezone` in `hassette.toml` (or `HASSETTE__TIMEZONE`) resolves this without modifying the container's `TZ` variable.

```toml
--8<-- "pages/core-concepts/configuration/snippets/timezone_config.toml"
```

### Data Directory and Upgrades

`data_dir` sets the root for all persistent data Hassette writes, including the telemetry database and caches. The default is platform-specific. A relative `data_dir` resolves against the file or directory it was set from — see [Relative Paths](#relative-paths). Changing `data_dir` between major versions requires migrating the existing data manually. No automatic migration runs. `database.path` defaults to a file inside `data_dir` but can be overridden to an independent location.

### Apps Directory

`apps.directory` is the root from which Hassette loads app modules. It defaults to `apps` inside the config home (see [Relative Paths](#relative-paths)). Startup logs `Apps directory: <path>` and warns when the directory doesn't exist or holds no apps.

Hassette runs only the apps named by a `[hassette.apps.<key>]` section. At startup it also scans `apps.directory` for [`App`](../apps/index.md) subclasses that no section names, and logs a warning for each one with a section to paste. The scan reads files without importing them, so it never runs app code. It finds classes whose bases name `App` or `AppSync` directly, such as `class MyApp(App[MyConfig])`. A class built on an intermediate base class doesn't warn. The scan skips `.venv`, `venv`, `__pycache__`, `.pytest_cache`, `.mypy_cache`, `.git`, `node_modules`, and `site-packages`. A file that links to a target outside `apps.directory` gets no section to paste, because an app entry can't load it. If no apps are found and some files couldn't be scanned, such as a file with a syntax error or one of those links, the "No apps found" warning lists them with the reason.

`apps.warn_unconfigured = false` turns the scan and its warnings off, for a directory that holds app classes on purpose that shouldn't run.

Before starting, Hassette always runs the app precheck: it imports and validates every app module and logs each failure. A failed precheck stops startup. `allow_startup_if_app_precheck_fails` in `[hassette]` lets startup continue instead, so healthy apps still run. Development environments may enable it; production environments benefit from leaving it disabled.

### Event Filtering

`bus_excluded_domains` and `bus_excluded_entities` drop events before any handler sees them — the [bus](../bus/index.md) is Hassette's event delivery system, and handlers are the app functions subscribed to it. Both settings accept glob patterns.

```toml
--8<-- "pages/core-concepts/configuration/snippets/bus_filter_example.toml"
```

Filtering at this level removes the events from every app simultaneously. Per-handler filtering using predicates is more selective. The [`Bus`](../bus/index.md) page covers handler-level options.

`hassette_event_buffer_size` in `[hassette]` (default 1000) sets the capacity of the internal channel that carries events from the WebSocket to the bus. When the buffer fills, event intake pauses until handlers catch up — events are delayed, not dropped. Raising the buffer absorbs longer bursts; excluding noisy domains is usually the better first move.

`lifecycle.max_concurrent_dispatches` (default 50) caps how many handler invocations run at once. The bus delivers each event to every matching handler as a separate task, so an event that matches many handlers would otherwise spawn that many tasks at once. When the cap is reached, the bus waits for a running handler to finish before starting the next (listeners with the `DROP_NEWEST` backpressure policy skip the event instead) — and that wait flows back through the event buffer to the WebSocket reader, so a slow handler throttles intake instead of exhausting memory.

A running handler holds its slot until it returns or reaches `lifecycle.event_handler_timeout_seconds`. Raise the cap for workloads with many fast handlers; lower it to bound peak concurrency on constrained hardware.

### Development and Debugging

`dev_mode` enables additional logging and development features. Hassette sets it automatically when `debugpy` is loaded, when `sys.gettrace()` is non-`None`, or when the interpreter runs with `python -X dev`. Setting it explicitly in `hassette.toml` or via `HASSETTE__DEV_MODE=true` overrides auto-detection.

`asyncio_debug_mode` enables the asyncio event loop's own debug mode, which logs slow callbacks and unawaited coroutines. It runs independently of `dev_mode`.

`web_api.ui_hot_reload` pushes live reloads to the browser when web UI static files change. It serves framework contributors working on the UI itself, not app authors.

`allow_reload_in_prod` enables the file watcher's automatic app reloads outside `dev_mode`. Manual app management (start/stop/reload via the API or web UI) works regardless of this setting. A reload applies only the app configuration (the apps section and the `--app` filter); every other setting keeps its startup value until Hassette restarts.

### File Watcher

The file watcher reloads apps when their source files change (in `dev_mode`, or with `allow_reload_in_prod`). Saving an app's own file re-imports only that app, and only when the file changed. Saving any other Python file in an app directory runs [Reload all](../../web-ui/manage-apps.md#reload-all): every running or failed app restarts on the current code ([What Reload Re-imports](../../web-ui/manage-apps.md#what-reload-re-imports)). That covers a shared helper and an app file another app imports. A syntax error in a file it would import cancels that reload-all and logs the file and line. Apps whose own file changed in the same save still reload. The watcher groups a burst of changes into one reload. It checks for changes every 500ms and reloads when a check finds no newly changed files, or about 3 seconds into a burst that keeps touching new files. `watch_files = false` in `[hassette.file_watcher]` disables watching entirely.

### State Proxy Polling

The [`StateManager`](../states/index.md) — the local entity-state cache apps access via `self.states` — keeps a copy of all entity states. `state_proxy_poll_interval_seconds` in `[hassette]` controls how often that cache refreshes via a full API pull, supplementing the WebSocket event stream. The poll always runs, because it recovers state changes the event stream missed.

## Developer Settings {#developer-settings}

- **`forgotten_await_behavior`** (string): Controls what happens when a protected method is called without `await`. Valid values: `"ignore"`, `"warn"`, `"error"`. See [Forgotten `await`](../../troubleshooting.md#forgotten-await) for the full list of protected methods.
    - Default: not set (effective behavior: `"warn"`)
    - `"ignore"` — suppresses the warning entirely.
    - `"warn"` — emits a [`HassetteForgottenAwaitWarning`][hassette.exceptions.HassetteForgottenAwaitWarning] naming the app and call site when the coroutine is GC'd.
    - `"error"` — emits the warning in a form that `filterwarnings("error")` / `-W error` escalates to a raised exception. The raised exception occurs inside `__del__` and is visible as `Exception ignored in: ...`; the process does not stop.

    The global value is the default for all apps. Each app can override it with its own `forgotten_await_behavior` field — see [App Configuration](../apps/configuration.md#developer-settings). Use `"error"` for apps under active development and `"warn"` for stable ones.

    ```toml
    [hassette]
    forgotten_await_behavior = "warn"   # explicit; unset behaves the same

    # Override for a specific app:
    [hassette.apps.my_dev_app]
    config = { instance_name = "my_dev_app" }
    forgotten_await_behavior = "error"
    ```

    See [Forgotten `await`](../../troubleshooting.md#forgotten-await) for diagnosis and [Pyright](../../troubleshooting.md#enabling-pyright) for the earliest static signal.

## Blocking-Call Detection {#blocking-io-detection}

`[hassette.blocking_io]` controls both detection tiers. See [Blocking-Call Detection](../blocking-io-detection.md) for how the two tiers work and how to fix detected calls.

- **`behavior`** (string or `null`): Global default behavior when a blocking call is detected. Valid values: `"ignore"`, `"warn"`, `"error"`. Default: not set (effective: `"warn"`). Per-app `blocking_io_behavior` overrides this — see [App Configuration](../apps/configuration.md#developer-settings).

- **`watchdog_enabled`** (bool): Whether to run the Tier 1 loop-responsiveness watchdog. Default: `true`.

- **`lag_threshold_seconds`** (float): Tier 1 minimum stall duration in seconds before detection fires. The watchdog's heartbeat runs about every 83ms, so a lower value can report a responsive loop as stalled. The default leaves about 17ms of headroom, so a scheduling delay longer than that can also report a stall. A higher value absorbs those delays but misses shorter stalls. Default: `0.1` (100ms).

- **`min_events`** (int): Tier 1 minimum number of stalls at one call site before it shows up as a finding in the UI and CLI. A single stall can be a fluke, so the default hides it until it recurs. A value of `1` lists every Tier 1 stall. Tier 2 findings always show. Default: `2`.

- **`capture_stack_on_block`** (bool): Whether to capture a loop-thread stack snapshot when a Tier 1 stall is detected. Disable on memory-constrained systems. Default: `true`.

- **`deep_detection_enabled`** (bool or `null`): Whether to enable Tier 2 call-site interception. `null` (default) follows `dev_mode` — on in development, off in production unless `allow_deep_detection_in_prod` is set. Set explicitly to override.

- **`allow_deep_detection_in_prod`** (bool): Enable Tier 2 in production even when `dev_mode` is `false`, without also setting `deep_detection_enabled`. An explicit `deep_detection_enabled = false` still wins. Mirrors `allow_reload_in_prod` semantics. Default: `false`.

```toml
--8<-- "pages/core-concepts/configuration/snippets/blocking_io_config.toml"
```

## Verify the Configuration

Run `hassette run --check` first. It validates the configuration without starting Hassette, prints the resolved `CONFIG_DIR`, `CONFIG_HOME`, and `APPS_DIR`, and exits 78 on a problem — see [Checking the Resolved Locations](#check-config).

Then start `hassette run` and, from another terminal, run `hassette status` to confirm Hassette can reach Home Assistant with the current config:

```
hassette status
```

A successful connection shows `status: ok` and the installed Hassette version. Auth failures show `websocket_connected: false` with a `degraded` or `starting` status — check the token value and `verify_ssl` setting.

## Full Reference

The [`HassetteConfig`][hassette.config.HassetteConfig] API reference lists every field with its type, default, and description.

## Next Steps

- [App Configuration](../apps/configuration.md): registering apps, passing config values, and multi-instance setup
- [Apps overview](../apps/index.md): defining `AppConfig` models and accessing config values in Python
- [CLI Configuration](../../cli/configuration.md): CLI flags and environment variables for runtime overrides

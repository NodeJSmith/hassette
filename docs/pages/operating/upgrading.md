# Upgrading Hassette

## Check Your Current Version

Before upgrading, confirm what version you're running. The CLI reports it directly:

```bash
hassette --version
```

To check the version installed in your project:

```bash
uv pip show hassette
```

In Docker, run `docker compose exec hassette hassette --version`. In the Home Assistant add-on, the add-on's **Info** tab shows the version, which matches Hassette's own.

## Upgrade

Before you upgrade, read the [release notes](#reading-the-changelog) for every version you're crossing. Then read the sections below for the changes that take more than a line to explain, from the version after yours up to the new one. Some changes stop Hassette at startup until you edit `hassette.toml`.

Then follow the steps for how you installed Hassette.

**pip**

```bash
pip install --upgrade hassette
```

**uv (project dependency)**

```bash
uv add hassette --upgrade-package hassette
```

This moves `uv.lock` to the newest release your `pyproject.toml` constraint allows and installs it. `pyproject.toml` doesn't change, so an exact pin such as `hassette==0.60.0` stays until you edit it. If you installed Hassette as a uv tool rather than a project dependency, run `uv tool upgrade hassette` instead.

A running Hassette process keeps the version it started with. After any of the commands above, restart Hassette, then run `hassette --version` to confirm the new version (`uv run hassette --version` for a uv project dependency, so it checks the project's copy rather than whatever `hassette` is on your `PATH`).

**Docker**

Pull the latest image and restart your container:

```bash
docker compose pull
docker compose up -d
```

This pulls whatever tag is configured in your `docker-compose.yml`. To pin a specific version, change the `image:` tag there.

Confirm the version the container now runs:

```bash
docker compose exec hassette hassette --version
```

An old version here means the pull failed or the `image:` tag still points at it.

**Home Assistant add-on**

1. Take a [backup](../getting-started/addon/operating.md#backups) while the add-on is running.
2. Go to **Settings → Apps** and open **Hassette**.
3. On the **Info** tab, choose **Update**. If no update is offered, open the **App store**, choose **Check for updates** from the ⋮ menu, then look again.
4. Start the add-on if it isn't running, then open the **Log** tab and wait for `Hassette is running.`

The **Info** tab now shows the new version. If the log ends in a `HASSETTE CAN'T START` banner instead, look it up in [the banner table](../getting-started/addon/operating.md#the-add-on-stops-with-a-hassette-cant-start-banner). Leave **Auto update** off on the **Info** tab, so you can read the version sections before each upgrade.

## Reading the Changelog

The release notes are on the [GitHub Releases page](https://github.com/NodeJSmith/hassette/releases) and in `CHANGELOG.md` in the repository. Two sections matter most:

- **Breaking Changes** lists every change your app code or config may need, and what to do about it. A release without this section needs no changes to your app code to keep it running.
- **For App Authors: You Can Now Delete** lists workarounds the release makes unnecessary. Removing them is optional.

This page covers recent releases, plus the older changes that still stop a setup from starting. For the full steps of older releases, see [this page as of 0.73.0](https://github.com/NodeJSmith/hassette/blob/v0.73.0/docs/pages/operating/upgrading.md).

## Upgrading to 0.74

### Sign In With an Account Instead of the Token {#account-instead-of-the-token}

The generated token in `.web_api_token` no longer works. You create an account for the web UI, and an API token for each script.

1. Delete these settings, which stop Hassette at startup with the [unknown-key error](#unknown-keys): `auth_token`, `token_file` and `session_ttl` under `[hassette.web_api]`, and `token_file` under `[hassette.cli]`. Delete the matching environment variables too, such as `HASSETTE__WEB_API__AUTH_TOKEN`.
2. Start Hassette and [create the account](../web-ui/sign-in.md#create-the-account) with the setup code it prints.
3. On the **Account** page, [create an API token](../web-ui/sign-in.md#api-tokens) for each script. Give one to the Home Assistant integration when it asks to re-authenticate.
4. For the command line, remove `auth_token` under `[hassette.cli]` and unset `HASSETTE__CLI__AUTH_TOKEN` if you set either, then run [`hassette login`](../cli/configuration.md#signing-in). A script that used `--token-file` sets `HASSETTE__CLI__AUTH_TOKEN` instead.
5. Delete the old `.web_api_token` file.

**In the Home Assistant add-on**, the sidebar and a paired integration keep working with no steps. A script that used the add-on's token keeps working until you choose **Replace** on the Account page. To log in through the direct port, [create an account](../getting-started/addon/configuration.md#account-and-api-tokens) from the sidebar first.

## Upgrading to 0.73

### Settings to Remove or Rename

Each of these stops Hassette at startup with the [unknown-key error](#unknown-keys) while it's still in `hassette.toml` or the environment:

| Setting | What to do |
|---|---|
| `run`, `run_ui` under `[hassette.web_api]` | Delete. [The web API and web UI are always on](#the-web-api-and-web-ui-are-always-on). |
| `ui_hot_reload` under `[hassette.web_api]` | Delete. |
| `allow_startup_if_app_precheck_fails` | Delete. An app that can't load shows as `FAILED` and the others run. |
| `telemetry_write_queue_max` under `[hassette.database]` | Rename to `execution_queue_max`. The error suggests `write_queue_max`, which is a different setting. |

An environment variable that sets part of an app's `config` also stops startup when the app uses `[[hassette.apps.<key>.config]]` blocks. Set the value in the blocks instead.

### The Web API and Web UI Are Always On

If you had turned the web API off, Hassette now opens port 8126 on every network interface, behind a sign-in.

- **To reach it only from the same machine,** set `host = "127.0.0.1"` under `[hassette.web_api]`. In Docker, leave `host` alone and publish the port as `"127.0.0.1:8126:8126"`, or don't publish it.
- **If something else already uses 8126,** startup fails. Set a different `port`.
- **If you set `auth_enabled = false`,** startup fails unless `host` is a loopback address such as `127.0.0.1`.

### The First Start Upgrades the Database

Hassette updates the format of `hassette.db` before any app runs. With a large history, that start can take noticeably longer.

- **If startup stops because the upgrade timed out,** raise `migration_timeout_seconds` under `[hassette.database]` (default 120) and start again. Nothing is lost.
- **If `hassette.db` is over 400 MB, or you can't check its size,** set `max_size_mb = 650` under `[hassette.database]` first. The history can grow by 20% or more, and anything over the limit (500 by default) loses its [oldest records](../core-concepts/database.md#by-size). If you've set your own limit, raise it by about a third.
- **To roll back to 0.72 or earlier,** [delete `hassette.db`](../core-concepts/database.md#recovery) before starting the older version. In the Home Assistant add-on, restore the backup you took before updating. Either way, the history starts empty.

### Settings From the Environment Are Shown Unless They Are `SecretStr` {#settings-from-the-environment}

The web UI, the web API and `hassette app config` now show the values an app reads from its own environment variables and `.env` files. Anyone who can open the web UI or API can read them. Only [secret types](../core-concepts/apps/index.md#secret-fields) are hidden.

Before you upgrade, look in each `AppConfig` for a secret declared as `str`, including one marked with `format: "password"` or `writeOnly`. Declare it as `SecretStr`, and read it with `self.app_config.api_key.get_secret_value()`.

### Reloading Apps

- **With automatic reloads off,** the Reload button and `hassette app reload <key>` no longer load an edited file. Use [Reload changed](../web-ui/manage-apps.md#reload-changed) or `hassette app reload --changed`.
- **A reload no longer starts a stopped app.** A script that relied on that needs `hassette app start`, `POST /api/apps/{key}/start`, `start_app()` or, in Home Assistant, `switch.turn_on`.
- **With automatic reloads on,** saving a helper restarts every app that imports it.

[Manage Apps](../web-ui/manage-apps.md#when-code-edits-take-effect) describes the new behavior in full.

### Service Call Listeners Match Lists of Entities

A filter such as `where={"entity_id": "light.kitchen"}`, `P.ServiceDataWhere` or `P.EntityMatches` now matches when any entity in the call matches. It used to miss IDs sent as a list, which is how `self.api.turn_on` and `target` send them.

- **Check handlers that call the service they listen for.** A `light.turn_on` listener that calls `self.api.turn_on` can now trigger itself without end. If the handler turns on `light.accent`, have it return early when `P.EntityMatches("light.accent")(event)` is true. Comparing `service_data["entity_id"]` to a string misses a list.
- **`D.EntityId` and `D.MaybeEntityId`** skip the handler and log an error when a call names several entities. Use `D.EntityIds` to receive them all.
- **`A.get_entity_id`** returns a plain string when a list holds one entity. Use `A.get_entity_ids` if you always want a list.
- **Write filters in lowercase, one entity or glob each.** IDs from service calls are lowercased, and a comma-separated string no longer matches.

[Identity Extractors](../core-concepts/bus/dependency-injection.md#identity-extractors) covers the annotations.

## Upgrading to 0.72

### An App Can't Shut Itself Down

An app that calls `self.shutdown()` or `self.initialize()` from its own handler, job or task now gets a [`LifecycleReentryError`][hassette.exceptions.LifecycleReentryError] and keeps running. Remove the call. To stop reacting to events, call `cancel()` on the app's subscriptions and `remove()` on its jobs. To stop the app itself, use the web UI or [`hassette app stop`](../cli/commands.md#hassette-app-stop-key).

## Upgrading to 0.71

### Registration Is Now Synchronous

Registering a listener, a job or an integration entity no longer takes `await`, and awaiting one raises `TypeError`. `bus.wait_for(...)` and calls on `self.api` are still awaited.

1. Run the codemod over your apps and their tests. It's a single file that needs only Python 3.12 or later, and it names any file it can't parse rather than rewriting it. Download it from the tag of the release you're upgrading to (replace `<version>`, for example `v0.71.0`):

    ```bash
    curl -O https://raw.githubusercontent.com/NodeJSmith/hassette/<version>/tools/strip_registration_await.py
    python strip_registration_await.py path/to/apps path/to/tests
    ```

    It removes `await` from registration calls and renames mock assertions on them (`bus.on_state_change.assert_awaited_once_with(...)` becomes `assert_called_once_with(...)`, `await_count` becomes `call_count`). Python code blocks in Markdown files under those paths are rewritten too. It edits files in place, so commit first. Given a project root, it skips hidden directories such as `.venv`.

2. Run Pyright. The codemod skips aliased receivers (`b = self.bus; await b.on(...)`) and registrations passed to `asyncio.gather`; Pyright reports each as an awaitable-type error.

3. Fix test doubles that mock registration as async. Pyright doesn't catch these. An `AsyncMock()` standing in for `self.bus` or `self.scheduler` makes every registration return a coroutine instead of a `Subscription` or `Job`. Build it with `create_autospec(Bus, instance=True)` and `create_autospec(Scheduler, instance=True)` instead: registration methods become plain mocks, and the methods that are still async (`bus.emit`, `bus.wait_for`) stay `AsyncMock`. Replace any `AsyncMock` assigned straight to a registration method (`scheduler.run_in = AsyncMock(return_value=job)`) with `MagicMock`.

Remove the `forgotten_await_behavior` setting from `hassette.toml` and from any `AppConfig`. A forgotten `await` on a service call is no longer reported by app name, so enable Pyright's `reportUnusedCoroutine` to catch it. See [Troubleshooting](../troubleshooting.md#enabling-pyright).

### Test Recorder Is Now `harness.api`

In tests that use `AppTestHarness`, `harness.api_recorder` is now `harness.api`, and its class `RecordingApi` is now `FakeApi`. After the rename, most assertions work unchanged. These need a second look:

- **`turn_on`, `turn_off`, `toggle` and `notify`** are recorded as the `call_service` call they make. `assert_not_called("call_service")` now fails after a `turn_on`, and `assert_call_count("call_service", ...)` counts it.
- **Code that reads records** finds entity ids under `target`, always in a list: `call.kwargs["target"]["entity_id"] == ["light.kitchen"]`. A `notify` record has the notifier under `service`. [get_calls](../testing/harness.md#get_calls) lists what each record holds.
- **`target=ANY` and a glob in an expected id** raise `ValueError`. Use `entity_id=ANY`, or list the ids.
- **`harness.api.sync` in an `async def` test** raises `RuntimeError`. Call the async method instead.
- **A mocked `call_service`** also takes the `turn_on`, `turn_off`, `toggle` and `notify` calls, so they aren't recorded and `assert_not_called("turn_on")` always passes. Replace the mock with [`set_outcome`](../testing/harness.md#choosing-what-a-write-does), which makes a call fail or return data and still records it.
- **`call_service(..., return_response=True)`** raises `NotImplementedError` until the test supplies the data with `set_outcome`.
- **`reset()`** is now `clear_calls()`, which keeps helpers and `notify_services`.
- **An app's own `set_state()`** now runs the app's handlers for that entity. Delete any `simulate_state_change()` that stood in for the app's write, or they run twice.

The [0.71.0 release notes](https://github.com/NodeJSmith/hassette/releases/tag/v0.71.0) list the other harness changes, such as the frozen test clock.

### Building Hassette in One Step

**In apps,** a module that calls `HassetteConfig.get_config()`, `Hassette.get_instance()` or `date_utils.now()` at import time raises `HassetteNotInitializedError`, and the app fails to load. Move the call into `on_initialize`.

**In programs that run Hassette from their own code,** `wire_services()` is gone. Build and run Hassette through `create_core()`, which is now a context manager:

```python
--8<-- "pages/operating/snippets/embed_create_core.py"
```

`HASSETTE_INSTANCE`, `HASSETTE_CONFIG`, `set_global_hassette()`, `use_hassette_config()` and `get_hassette_config()` are gone. Use `context.get_hassette()` (from `hassette import context`) and its `.config`. A task started outside any app or service is no longer cancelled at shutdown or reported when it fails. Start it with `task_bucket.spawn(...)` on the resource that owns it (see [Task Bucket](../core-concepts/apps/task-bucket.md)).

**In tests that use `HassetteHarness`,** every service is always there, so delete `with_bus()` and the other component builders, `has_component()` and `skip_global_set=`. `with_api_mock()` and `with_file_watcher()` remain. A harness starts once, so build a new one for each start. A fixture that replaced a service by writing a private attribute, such as `harness.hassette._state_proxy = mock`, no longer has any effect on the running service.

## Upgrading to 0.69

### App Cache Renamed to App Store

`self.cache` is now `self.store`, the [app store](../core-concepts/store/index.md). It saves values as JSON and starts empty. Update every use of the old names:

| Old | New |
|---|---|
| `self.cache` | `self.store` |
| `hassette.cache`, `AsyncCache`, `SyncCache` | `hassette.store`, `AsyncStore`, `SyncStore` |
| `cache_key`, `cache_shared` on an app's section in `hassette.toml` | `store_key`, `store_shared` |
| `default_cache_ttl` in `[hassette]` | `default_store_ttl` |
| `default_cache_ttl` class attribute on an app | `default_store_ttl` |

An old `cache_key` or `cache_shared` stops Hassette at startup, and the error names its replacement. An old `default_cache_ttl` class attribute raises no error: the app's entries stop expiring until it's renamed.

A set, tuple, dataclass, model, enum or datetime reads back in its JSON form. Rebuild it after reading, such as with `Model.model_validate(value)`. [What Can Be Stored](../core-concepts/store/index.md#what-can-be-stored) lists what changes shape.

The old `cache.db` files stay on disk. Delete them once you won't roll back. To roll back, change `store_key` and `store_shared` back to the old names.

### Declared Entity Values Reset Once

Switches, sensors and binary sensors that apps [declare](../core-concepts/apps/integration-entities.md) go back to their defaults at the first start. Set any switch that holds an app's own setting again from Home Assistant.

### App Entries Are Tables Under `[hassette.apps]`

`[hassette.apps.apps.<key>]`, `[hassette.apps.manifests.<key>]` and `HASSETTE__APPS__APPS__*` variables stop Hassette at startup. Move each entry up one level, to `[hassette.apps.<key>]`.

## Upgrading From 0.64 or Earlier

These are the older changes that stop Hassette from starting, stop apps from loading, or fall back to a default without an error. The release notes cover the rest.

### Required `instance_name`

Since 0.60, every app instance must set `instance_name` in its `config`, disabled apps included. Hassette stops at startup without it:

=== "Before"

    ```toml
    [hassette.apps.presence]
    filename = "presence.py"
    class_name = "PresenceApp"
    config = { motion_sensor = "binary_sensor.hall" }
    ```

=== "After"

    ```toml
    [hassette.apps.presence]
    filename = "presence.py"
    class_name = "PresenceApp"
    config = { instance_name = "presence", motion_sensor = "binary_sensor.hall" }
    ```

A name must be unique across the whole config, start with a lowercase letter, and contain only lowercase letters, digits and `_`. [Instance Names](../core-concepts/apps/configuration.md#instance-names) has the full rules.

Loggers are now named `hassette.apps.<instance_name>`, so update log filters that named `hassette.MyApp.0`. Tests must set `instance_name` in the `AppTestHarness` `config` too.

### `base_url` Paths

Since 0.58, Hassette keeps a path in `base_url` as a prefix instead of dropping it. Remove a path copied from the browser: `http://ha.local:8123/lovelace/0` becomes `http://ha.local:8123`. Keep the path only if a reverse proxy really serves Home Assistant under it.

### Config Paths and Unknown Keys

Run `hassette run --check` to find these problems without starting Hassette. It prints the resolved locations, or the problem and the closest real setting name. In Docker, run `docker compose run --rm --entrypoint hassette hassette run --check`. [Configuration](../core-concepts/configuration/index.md#check-config) describes its output.

**Relative paths** in `hassette.toml` are relative to that file's directory, not the working directory. With the file in `./config/`, `directory = "src/myapps"` becomes `directory = "../src/myapps"`.

#### Unknown Keys

A `HASSETTE__*` environment variable or `hassette.toml` key that matches no setting stops startup with exit code 78. Replace these retired names (the release notes list a few more):

| Retired | Replacement |
|---|---|
| `HASSETTE__APP_DIR` | `HASSETTE__APPS__DIRECTORY`, or put apps in `/config/apps` (Docker) |
| `HASSETTE__LOG_LEVEL` | `HASSETTE__LOGGING__LOG_LEVEL` (startup logging reads it too) |
| `HASSETTE__INSTALL_DEPS` | `HASSETTE_DOCKER_INSTALL_DEPS` |
| `HASSETTE__PROJECT_DIR` | `HASSETTE_DOCKER_PROJECT_DIR` |
| `HASSETTE__PRUNE_UV_CACHE` | `HASSETTE_DOCKER_PRUNE_UV_CACHE` |
| `[hassette.websocket]` `connect_retry_max_attempts`, `connect_retry_initial_wait_seconds`, `connect_retry_max_wait_seconds`, `early_drop_stable_window_seconds`, `early_drop_max_retries`, `early_drop_backoff_initial_seconds`, `early_drop_backoff_max_seconds`, `max_recovery_seconds` | Removed; reconnect pacing is fixed. See [Operating](index.md#websocket-reconnection) |
| `[hassette.websocket] authentication_timeout_seconds` | Removed; the timeout is fixed at 10s |
| `[hassette.websocket] response_timeout_seconds` | Removed; the timeout is fixed at 15s |
| `[hassette.websocket] total_timeout_seconds` | Removed; the timeout is fixed at 30s |
| `[hassette.websocket] cleanup_timeout_seconds` | Removed; the timeout is fixed at 2s |
| `[hassette.file_watcher] debounce_milliseconds` | Removed; the value is fixed at 3000ms, including in `dev_mode` |
| `[hassette.file_watcher] step_milliseconds` | Removed; the value is fixed at 500ms, including in `dev_mode` |
| `[hassette.blocking_io] watchdog_interval_seconds` | Removed; the interval is fixed at 250ms |
| `run_app_precheck` | Removed; Hassette always imports the apps before it connects, and a broken app no longer stops startup |
| `disable_state_proxy_polling` | Removed; the state cache poll always runs. Tune it with `state_proxy_poll_interval_seconds` |
| `config_file` / `env_file` settings | the `--config-file` / `--env-file` CLI flags |
| `config_dir` in `hassette.toml` or `.env` | `--config-dir`, or `HASSETTE__CONFIG_DIR` in the process environment |
| An app's `AppConfig` `env_prefix` starting with `hassette__` (its variables are now checked as Hassette settings) | a prefix outside `HASSETTE__`: `env_prefix="hassette__myapp_"` becomes `env_prefix="myapp_"`, and `HASSETTE__MYAPP_API_KEY` becomes `MYAPP_API_KEY` |
| `log_persistence_level` | Removed; every line a logger writes is stored |

Hassette ignores these older spellings, so a setup that still uses one falls back to the default without an error:

| Removed | Replacement |
|---|---|
| `LOG_LEVEL`, `HASSETTE_LOG_LEVEL` | `HASSETTE__LOGGING__LOG_LEVEL` |
| `HASSETTE_CONFIG_DIR` | `HASSETTE__CONFIG_DIR` |
| `HASSETTE_DATA_DIR` | `HASSETTE__DATA_DIR` |

#### Docker: the `/apps` Volume Is Gone

Hassette now loads apps from `/config/apps`. A setup that still mounts `/apps` loads none. Move the files under the config mount:

1. Move `./apps` to `./config/apps`.
2. Remove the `./apps:/apps` line from the `volumes:` block in your compose file.
3. Remove any `HASSETTE__APP_DIR` entry, and rename any other retired variable from the table above.
4. Run `docker compose up -d`.

=== "Before"

    ```yaml
    environment:
      HASSETTE__INSTALL_DEPS: "1"
    volumes:
      - ./config:/config
      - ./apps:/apps
    ```

=== "After"

    ```yaml
    environment:
      HASSETTE_DOCKER_INSTALL_DEPS: "1"
    volumes:
      - ./config:/config   # apps now live in ./config/apps
    ```

To keep a separate mount instead, leave `./apps:/apps` in place and add `HASSETTE__APPS__DIRECTORY: /apps` to the compose `environment:` block.

## Major Version Upgrades

Hassette includes the major version in its data directory path. The current data directory is `~/.local/share/hassette/v0/`. A future v1 release will use `~/.local/share/hassette/v1/` and start with an empty database.

!!! warning "Back up before major upgrades"
    Copy your data directory (`~/.local/share/hassette/v0/` on Linux) to a safe location before upgrading across major versions. The new version starts with an empty database if paths are not explicitly set.

If you want to carry your history forward across a major version bump, set `data_dir` explicitly in your `hassette.toml` before upgrading:

```toml
[hassette]
data_dir = "/home/youruser/.local/share/hassette/v0"
```

With an explicit path set, Hassette uses it regardless of the built-in version default. You control when the data moves.

The default config directory is versioned the same way. Outside Docker it is `platformdirs.user_config_path("hassette", version="v<major>")`, which is `~/.config/hassette/v0/` on Linux. In Docker it is `/config`, which doesn't change between versions.

To keep reading config from the old versioned directory, point `--config-dir` (or `HASSETTE__CONFIG_DIR` in the process environment) at it:

```bash
hassette run --config-dir ~/.config/hassette/v0
```

`config_dir` can't go in `hassette.toml`, because Hassette needs it to find that file.

Docker users don't need to set `data_dir`. The image sets `HASSETTE__DATA_DIR=/data`, so the data path stays `/data` across major versions. Before a major upgrade, back up whatever is mounted at `/data`. In the compose file from [Docker Setup](../getting-started/docker/index.md), that is the `data` volume.

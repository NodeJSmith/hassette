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

Before you upgrade, read the sections below for the versions you're crossing. They start at [A Reload Applies Only App Settings](#a-reload-applies-only-app-settings), and most open with the versions they apply to. Read every section that covers your current version. Some changes stop Hassette at startup until you edit `hassette.toml`. [Reading the Changelog](#reading-the-changelog) covers the release notes.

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

The changelog lives in two places: `CHANGELOG.md` at the root of the repository, and the [GitHub Releases page](https://github.com/NodeJSmith/hassette/releases). Both contain the same content. GitHub Releases is easier to browse by version; `CHANGELOG.md` is useful if you have the repo checked out.

Each release's notes are curated by hand and grouped by topic, so they don't show raw commit messages or `feat!:`-style prefixes. Before upgrading, read the notes for every version between your current version and the target version. Two sections matter most:

- **Breaking Changes** comes first when a release has any. Each entry names what changed and what to do about it. Treat every entry there as something your app code or config may need to change for.
- **For App Authors: You Can Now Delete** lists workarounds the release makes unnecessary. Nothing breaks if you keep them; removing them is optional cleanup.

A release with no Breaking Changes section needs no changes to your app code.

## A Reload Applies Only App Settings

A config reload used to swap in every setting, although most services had already read theirs at startup. It now applies only `apps` and `only_apps` ([What a Reload Applies](../core-concepts/configuration/index.md#what-a-reload-applies)).

The few settings that did take effect on a reload, such as `scheduler.job_timeout_seconds` and `database.write_submit_timeout_seconds`, now need a Hassette restart. Hassette logs a WARNING naming each change that's waiting for one.

## Apps Read `.env` Again When They Start

This applies when upgrading from 0.72 or earlier. With `import_dot_env_files` on, which is the default, an app's settings used to keep the `.env` values Hassette read at startup until Hassette restarted. Now an app reads the files again each time it starts, and a reload that finds a changed value restarts the apps that use it. If two `.env` files set the same variable, apps now use the value from the later file, as Hassette does. Before, it could be either one.

## A Rollback No Longer Stops at the Run History

This applies when upgrading from 0.72 or earlier. When `hassette.db` was written by a newer version, or is damaged, Hassette now [moves it aside](../core-concepts/database.md#set-aside) and starts a new one, instead of stopping. This covers a rollback to this release or a later one. Rolling back to 0.72 or earlier still stops at startup, because the format changed. [Delete `hassette.db`, with its `-wal` and `-shm` files,](../core-concepts/database.md#recovery) to start the older version, which begins with an empty history. In the Home Assistant add-on, restore the backup you took before updating instead. It brings back the older version, and the history starts empty.

`hassette.exceptions.SchemaVersionError` is removed, since nothing raises it. Remove any import of it.

## The First Start Upgrades the Database

This applies when upgrading from 0.72 or earlier. Hassette updates the format of `hassette.db` on the first start, before any app runs. With a large history on a slow machine, that start can take noticeably longer than usual.

- **If startup stops because the upgrade timed out,** raise `migration_timeout_seconds` under `[hassette.database]` (default 120) and start again. Nothing is lost.
- **The history can take more room afterwards.** It barely grows if it's mostly runs and logs, but can grow by 20% or more if your apps make many calls that each name several entities. A database that goes over `max_size_mb` (default 500) loses its [oldest records](../core-concepts/database.md#by-size) until it fits. With the default limit, there's room if `hassette.db` is under 400 MB. If it's larger, or you can't check, as in the add-on, set `max_size_mb = 650` under `[hassette.database]` before you upgrade to keep them. If you've already set a limit of your own, raise it by about a third instead.

## Reloads Load Helper Edits and Restart Every App That Uses Them

This applies when upgrading from 0.72 or earlier. An edited file is now loaded again together with every file that imports it, so apps that share a helper run the same version of it.

**Settings to remove.** `allow_startup_if_app_precheck_fails` is gone, and leaving it in `hassette.toml` stops startup with the [unknown-key error](#unknown-keys). Delete it, along with any `HASSETTE__ALLOW_STARTUP_IF_APP_PRECHECK_FAILS` variable. A broken app no longer stops Hassette from starting: it shows as `FAILED` and the others run. A deployment that relied on exit code 78 to catch a broken app needs another check. Look for `Failed to load app` in the startup log, which also covers apps with `autostart = false`. Those show as `stopped` in `hassette app` until you start them.

**With automatic reloads on** (`dev_mode` or `allow_reload_in_prod`):

- Saving a helper restarts every app that imports it, directly or through other files. Before, only the app whose own file changed restarted, and an edit to a helper needed a Hassette restart.
- An app you stopped by hand stays stopped when you edit it. Before, the edit started it again. Start it yourself once you're done.
- An app with `enabled = false` that you started by hand restarts on code and config edits like any other. Before, edits didn't reach it.

**With automatic reloads off:** the Reload button, `hassette app reload` and Home Assistant's reload button no longer load an edited file. They restart the app on the code already loaded. The web UI and the CLI say so when newer code is on disk. Use the new [Reload changed](../web-ui/manage-apps.md#reload-changed) button or `hassette app reload --changed` to load edits. [Reload all](../web-ui/manage-apps.md#reload-all) and `hassette app reload --all` also restart the apps no edit affects. A file whose import failed is the exception: starting or reloading the app reads that file again.

**Clients of the web API:** an action on a busy app now waits its turn instead of answering `409` `action_in_progress`. That code is gone, and so is `ActionInProgressError` in `hassette-client`. Remove any handling for it, and allow a longer timeout for actions that may wait.

**Programs and tests that build the config themselves:** Hassette re-reads the config when Home Assistant first connects, before any app starts. That replays the arguments `HassetteConfig()` was built with, and drops anything assigned to `config.apps` or `config.only_apps` afterwards. Pass those two as arguments, or put them in `hassette.toml`. Other settings you assigned keep their values.

**Code that catches `AppPrecheckFailedError`:** the exception is gone, because an app that can't load no longer stops startup.

[Manage Apps](../web-ui/manage-apps.md#when-code-edits-take-effect) describes the new behavior in full.

## Reload Leaves Stopped Apps Stopped

This applies when upgrading from 0.72 or earlier. **Reload**, `hassette app reload <key>`, the web API's reload endpoints and `app_handler.reload_app()` used to start a stopped app or instance: one you had stopped, or one that never started, as with `autostart = false`. They now leave it stopped. So does the reload button in Home Assistant. A failed one is still tried again. A script or automation that reloads an app to start it needs `hassette app start`, `POST /api/apps/{key}/start`, `start_app()` or, in Home Assistant, `switch.turn_on` instead. See [How Long a Stop Lasts](../web-ui/manage-apps.md#how-long-a-stop-lasts).

## Apps That Start, Stop or Reload Apps

This applies when upgrading from 0.72 or earlier, to code that calls `self.hassette.app_handler`.

- **`force_reload`** is gone from `start_app()`, `reload_app()` and `reload_instance()`. A call that still passes it raises `TypeError`. Remove the argument. To load edited code, call `await self.hassette.app_handler.reload_changed()`, or use [Reload changed](../web-ui/manage-apps.md#reload-changed).
- **Lifecycle hooks** such as `on_initialize` and `on_shutdown` can't start, stop or reload any app. The call now raises [`AppActionFromHookError`][hassette.exceptions.AppActionFromHookError]. Make the call [from an event handler or a scheduled job](../core-concepts/apps/lifecycle.md#app-actions-from-a-hook) instead.

## A Disabled App You Started Shows What It Is Doing

This applies when upgrading from 0.72 or earlier. An app with `enabled = false` used to report `disabled` even while instances you had started by hand were running or had failed. It now reports `running`, `failed` or whatever it is doing, and `disabled` only when none of its instances is running or failed. This changes `status` in `GET /api/apps`, `hassette app --json` and the app's status sensor in Home Assistant. While such an app runs or has failed, its switch and reload button in Home Assistant work too. A script that looks for `disabled` to mean "turned off in the config" should read the app's `enabled` field from the web API or `hassette app --json`. The Home Assistant sensor has no attribute for it.

## Starting, Stopping or Reloading an App Sends `app_load_completed`

This applies when upgrading from 0.72 or earlier. Hassette used to send `hassette.event.app_load_completed` at startup and after a config or code change. It now also sends it after any start, stop or reload that changed an app. A handler you registered on that topic runs more often.

## `ui_hot_reload` Is Gone

This applies when upgrading from 0.72 or earlier. `ui_hot_reload` under `[hassette.web_api]` was meant for working on the web UI itself and had stopped doing anything. A config that still sets it stops Hassette at startup with the [unknown-key error](#unknown-keys), even when it's `false`. Delete the line, or the `HASSETTE__WEB_API__UI_HOT_RELOAD` variable. Automatic app reloads don't use this setting, so they work as before.

## The Web API and Web UI Are Always On

This applies when upgrading from 0.72 or earlier. The `run` and `run_ui` settings under `[hassette.web_api]` are gone, so the web API and web UI can't be turned off. A config that still sets either one stops Hassette at startup with the [unknown-key error](#unknown-keys), even when it's `true`. That includes the add-on's `hassette.toml`, where these lines used to have no effect. Delete the lines, or the `HASSETTE__WEB_API__RUN` and `HASSETTE__WEB_API__RUN_UI` variables.

If you had turned only the web UI off, it's now served behind the same sign-in as the web API. If you had turned the web API off, Hassette now opens a port. By default that's 8126 on every network interface, and it needs a sign-in.

- **To reach it only from the same machine,** set `host = "127.0.0.1"` under `[hassette.web_api]`. In Docker, leave `host` alone and publish the port as `"127.0.0.1:8126:8126"`, or don't publish it.
- **If another Hassette or program already uses 8126,** startup fails. Set a different `port`.
- **If you set `auth_enabled = false`,** startup fails unless `host` is `127.0.0.1` or another loopback address.

`make_test_config()` no longer turns the web API off in tests. `AppTestHarness` still never opens a port, but a test that runs a real `Hassette` from this config now opens one. Pass `web_api={"host": "127.0.0.1", "port": ...}` with a free port. Remove any `web_api={"run": ...}`, which is now ignored without an error.

## Database Settings and Errors Drop "Telemetry" From Their Names

This applies when upgrading from 0.72 or earlier. Hassette's database holds more than run history, so names that called it telemetry now say what they are.

- **`telemetry_write_queue_max`** under `[hassette.database]` is now `execution_queue_max`, with the same meaning and default. A config that still sets the old name stops Hassette at startup with the [unknown-key error](#unknown-keys). The error suggests `write_queue_max`, but that's a different setting. Rename the line to `execution_queue_max`, or change the `HASSETTE__DATABASE__TELEMETRY_WRITE_QUEUE_MAX` variable to `HASSETTE__DATABASE__EXECUTION_QUEUE_MAX`.
- **`telemetry_unavailable`,** the error code the web API sends with a 503 when the database can't be read, is now `database_unavailable`. Change any code that checks for it.
- **`TelemetryUnavailableError`** in `hassette-client` and `hassette.exceptions` is now `DatabaseUnavailableError`. An older client still raises its base class, `ServiceUnavailableError`, for the new code.
- **The `hassette.TelemetryQueryService` logger** is now `hassette.DatabaseQueryService`. Change any log filter that names it.

The `/api/telemetry/...` addresses and the `hassette telemetry` command keep their names.

## Time-Only `input_datetime` Helpers Have a `Time` Value

This applies when upgrading from 0.72 or earlier. An `input_datetime` helper that holds only a time, such as an alarm set to 07:30, used to fail to convert. `self.states.input_datetime` raised an error when you asked for one and left it out of loops, and `self.states.get()` returned a plain `BaseState` with the text `"07:30:00"`. Now its `value` is a `Time` from the [`whenever`](https://whenever.readthedocs.io/) library. Helpers with a date still give a `ZonedDateTime`.

- **Loops over `self.states.input_datetime`** now include time-only helpers. Code that treats every `value` as a date and time fails on a `Time`, so check the type first, as in [Built-in State Types](../core-concepts/states/index.md#built-in-state-types).
- **Code that parses the text from `self.states.get()`,** such as `Time.parse_iso(state.value)`, now gets a `Time` and fails. Use `state.value` as it is. Listener filters such as `changed_to="07:30:00"` still compare text.
- **Type checking:** `InputDatetimeState.value` is now `ZonedDateTime | Time | None`, so a type checker may ask you to handle `Time`.
- **`isinstance(state, DateTimeBaseState)`** is now false for an `InputDatetimeState`. Check for `InputDatetimeState` instead.
- **`EntityTime` with `attribute="timestamp"`** on a time-only helper now runs at the helper's time. Before, it ran at the wrong time or never.

## `entity.refresh()` Raises When the State Doesn't Fit

This applies when upgrading from 0.72 or earlier. `await entity.refresh()` now raises Pydantic's `ValidationError` when Home Assistant's data doesn't fit the entity's declared state type, and the entity keeps the state it had. Before, `state` could end up with the wrong type and fail later.

## Service Call Listeners Match Lists of Entities

This applies when upgrading from 0.72 or earlier, to listeners on service calls. A call can name its entities as a string, a list or a comma-separated string, and an ID passed in `target` always arrives as a list. Entity filters compared the whole value, so they missed lists.

- **Filters** (`where={"entity_id": "light.kitchen"}`, `P.ServiceDataWhere` and `P.EntityMatches`) now match when any entity in the call matches. That covers a string, a glob, and `C.Glob`, `C.StartsWith`, `C.EndsWith`, `C.Contains`, `C.Regex` or `C.IsIn`. Listeners that use them can run for calls they missed before. Each filter names one entity or a glob: a comma-separated string of IDs no longer matches.
- **`D.EntityId` and `D.MaybeEntityId`** now deliver the ID when a list holds one entity. Before, the handler got the text `"['light.kitchen']"`. When the call names several entities, the handler is skipped and an error is logged. Use the new `D.EntityIds` to receive all of them as a list.
- **`A.get_entity_id`** returns the ID, not a list, when a list holds one entity, and splits a comma-separated string into a list. The new `A.get_entity_ids` returns a list even for one entity. Both return `MISSING_VALUE` when the call names no entity.
- **Entity IDs from a service call** are now lowercased, as Home Assistant does. Compare them against lowercase IDs, and write the arguments of `C.*` conditions in lowercase.

**Check handlers that call the service they listen for.** If a `light.turn_on` listener calls `self.api.turn_on` itself, that call's event carries a list, so the listener may now match it and run again without end. If the handler skips its own calls by comparing `service_data["entity_id"]` to a string, that check misses a list too. Use `P.EntityMatches("light.accent")(event)` instead.

A function you pass for `entity_id`, or any other condition such as `C.IsOrContains`, still gets the value as the caller sent it.

[Identity Extractors](../core-concepts/bus/dependency-injection.md#identity-extractors) covers the three annotations.

## Blocking Calls Are Credited to the App That Made Them

This applies when upgrading from 0.72 or earlier. A blocking call was credited to an app only while its handler or job was the last one to have started. If another ran while yours was waiting, a later blocking call was often recorded against no app, and a freeze it caused might not be recorded at all. Calls in lifecycle hooks such as `on_initialize`, and in tasks your code started, were never credited. All of these now name the app.

- **More findings per app:** `hassette blocking` and the Diagnostics page may show more freezes for an app, including some that weren't recorded before.
- **`blocking_io_behavior`** now covers those calls too. An app set to `"ignore"` no longer gets warnings or records for them. If the global `blocking_io.behavior` is `"ignore"` and an app sets `"warn"` or `"error"`, that app now gets warnings it used to miss.
- **Fewer warnings for a one-off freeze:** the first freeze from a line of an app's code logs at DEBUG, and a repeat warns. A freeze with no app warned every time.

See [Blocking-Call Detection](../core-concepts/blocking-io-detection.md).

## Blocking Findings Say "handler", Not "listener"

This applies when upgrading from 0.72 or earlier, to code that reads blocking findings from the web API, `hassette blocking --json` or `hassette-client`. Nothing changes for apps.

- **`kind`:** each entry in a finding's `handlers` now has `"handler"` or `"job"` as its `kind`. It said `"listener"` where every other response said `"handler"`. Change any check for `"listener"`.
- **`BlockingHandlerRef`** is now `HandlerRef`, imported from `hassette_wire`. Its fields are the same.

## Log Messages No Longer Include the Call Stack

This applies when upgrading from 0.72 or earlier, to code that reads log lines from the web API, `hassette log --json` or `hassette-client`. Nothing changes for apps.

- **`stack`:** a line logged with `stack_info=True` now has its call stack in `stack`. It used to be at the end of `message`. The event loop stall warning's stack moved the same way.
- **Blocking warnings:** the `message` of a logged `HassetteBlockingIOWarning` now starts with `HassetteBlockingIOWarning:`. It used to start with a file path and line number inside Hassette.

Lines stored before the upgrade keep the stack in `message`, and their `stack` is empty.

## Settings From the Environment Are Shown Unless They Are `SecretStr` {#settings-from-the-environment}

This applies when upgrading from 0.72 or earlier. The **Config** tab, `GET /api/apps/{key}/config` and `hassette app config` now show the value of every field a running app declares. That includes values an app reads from its own environment variables and `.env` files, which they used to leave out. Anyone who can open Hassette's web UI or API can read them.

Only [secret types](../core-concepts/apps/index.md#secret-fields) are hidden. Before you upgrade, check each `AppConfig` for these two:

- **A secret declared as `str`,** such as `api_key: str` read from `MYAPP_API_KEY`. Its value is now shown.
- **A `str` marked as a password in its JSON schema,** with `format: "password"` or `writeOnly`. It used to be hidden and is now shown.

Declare both as `SecretStr`, and read the value in your app with `self.app_config.api_key.get_secret_value()`.

## The App Config Response Lists Instances

This applies when upgrading from 0.72 or earlier, to code that reads `GET /api/apps/{key}/config`, `hassette app config --json` or `hassette-client`. Nothing changes for apps.

- **`app_config` and `config_toml`** are gone. Read `instances`: each has `instance_name`, `values`, `sources` and `complete`. A running instance lists every declared field, and a stopped one only what its config entry sets.
- **`config_schema`** names each property by its field name, not its alias, and no longer describes `enabled`.
- **`ui` hints** on an `AppConfig` field: the Config tab now lists fields by their names in code, so `label`, `group_label` and `widget` have no effect. `order` still works.

## Environment Overrides on Instance Blocks Stop Startup

This applies when upgrading from 0.72 or earlier, to apps configured with `[[hassette.apps.<key>.config]]` blocks. An environment variable that sets part of such an app's `config`, such as `HASSETTE__APPS__PRESENCE__CONFIG__INSTANCE_NAME`, replaced every block, so the app could start as a single instance. Hassette now refuses to start and names the variable. Remove it and set the value in the app's blocks in `hassette.toml`.

## An App Can't Shut Itself Down

This applies when upgrading from 0.71 or earlier, to apps that call `self.shutdown()` or `self.initialize()` from their own handler, job, or task. The call now raises [`LifecycleReentryError`][hassette.exceptions.LifecycleReentryError] and the app keeps running. Before, `self.shutdown()` stopped the app but cancelled the code that called it partway through, and `self.initialize()` did nothing on a running app. The same applies to a custom `Service` or other `Resource` that calls these on itself, such as from `serve()`.

Remove the call. To stop reacting to events, call `cancel()` on the app's subscriptions and `remove()` on its jobs. To stop the app itself, use the web UI or [`hassette app stop`](../cli/commands.md#hassette-app-stop-key).

## Jobs No Longer Start While Their App Is Stopping

This applies when upgrading from 0.70 or earlier. Once an app starts stopping, its scheduled jobs start no new runs, and `job.submit()` raises [`SchedulerStoppedError`][hassette.exceptions.SchedulerStoppedError].

An `on_shutdown` hook that calls `job.submit()` needs a change. Await an `async` job method directly, or await `self.task_bucket.run_in_thread(method)` for a synchronous one. In an `AppSync` app, `on_shutdown_sync` calls the synchronous method directly. [Jobs stop automatically when the app stops](../core-concepts/scheduler/management.md#jobs-stop-automatically-when-the-app-stops) shows the pattern.

## History Reads Can Return Attribute-Only Changes

This applies when upgrading from 0.70 or earlier, to apps that pass `significant_changes_only=False` to `get_history` or `get_histories`. Home Assistant never received that value, so it left out entries where only attributes changed. These calls now return those entries too. With `minimal_response=True`, Home Assistant still leaves them out for most domains.

To keep the old results, remove the argument. The default is now `True`, so calls that omit it return what they did before. [`get_history`](../core-concepts/api/methods.md#get_historyentity_id-start_time-end_timenone) describes the option.

## Test Recorder Is Now `harness.api`

This applies to tests that use `AppTestHarness`, when upgrading from 0.70 or earlier. App code doesn't change.

`harness.api_recorder` is now `harness.api`, and its class `RecordingApi` is now `FakeApi`. `FakeApi` is a real `Api`, so app code in a test runs the same API code as in production. Rename both in your tests. Most assertions then work unchanged, including `assert_called("turn_on", entity_id="light.kitchen")`.

**Assertions that need a second look:**

- `turn_on`, `turn_off`, `toggle` and `notify` are recorded as the `call_service` call they make. `assert_not_called("call_service")` now fails after a `turn_on`, and `assert_call_count("call_service", ...)` counts it. `assert_not_called("turn_on")` now also catches an app that turned the light on through `call_service`.
- Expected ids in `assert_called` and `assert_call_count` match any call that names them, even one that names others too. `assert_called_exact` requires exactly those ids.
- A list of ids in `assert_not_called` means none of these, so it fails if the app acted on any one of them.
- `target=ANY` (from `unittest.mock`) raises `ValueError`. Use `entity_id=ANY` to match a call that names any entity.
- A glob in an expected id, such as `entity_id="light.*"`, raises `ValueError`. It never matched anything before. List the ids instead. `domain="light"` matches every call to a `light` service, but not a light turned on with `domain="homeassistant"`.
- `target=` together with a target keyword, such as `target={"entity_id": "light.kitchen"}, area_id="office"`, raises `ValueError`, even if the keyword is `None`. Put them all in `target`.
- `assert_called_exact("turn_on", entity_id="light.kitchen")` no longer needs `domain="light"`.
- `get_calls()` raises `ValueError` for a name that is never recorded.

**Code that reads records directly:**

=== "Before"

    ```python
    --8<-- "pages/migration/snippets/testing_api_recorder_get_calls.py"
    ```

=== "After"

    ```python
    --8<-- "pages/testing/snippets/testing_get_calls.py:records"
    ```

Records of the app's own `call_service` calls changed the same way: an id passed as `entity_id=` is now under `target`, and ids are always in a list. `get_calls("call_service")` also includes the `turn_on`, `turn_off`, `toggle` and `notify` calls.

A `notify` record has the notifier under `service` instead of `notifier`. Service fields passed as `None` are left out of the record. A call with `return_response=True` is recorded with `wait_for_ack=True`. [get_calls](../testing/harness.md#get_calls) lists what each record holds.

**Behavior that now matches production:**

- `self.api.set_state()` returns the entity's merged state instead of `{}`, and raises `HttpRequestError` for a state of `None`.
- Service or event data that JSON can't encode, such as an `Instant` or a `set`, raises `TypeError`. Convert it to a string or a list in the app, because the same call already fails in production.
- `self.api.sync.helpers` works in tests.
- Calling `harness.api.sync` from an `async def` test raises `RuntimeError`. Call the async method instead. The same goes for a test that directly calls an app method that uses `self.api.sync`: run it with `await asyncio.to_thread(harness.app.my_method)`.
- With `call_service` mocked, `turn_on`, `turn_off`, `toggle` and `notify` go to the mock and are no longer recorded, so `assert_not_called("turn_on")` always passes. Use `set_outcome` instead of the mock (see the next section).
- A mock on the async method, `harness.api.get_history = AsyncMock(...)`, also answers a sync app's `self.api.sync.get_history()`. An existing mock on `harness.api.sync` still works.

## Test Calls Can Fail or Return Data While Recorded

This applies to tests that use `AppTestHarness`, when upgrading from 0.70 or earlier. App code doesn't change.

**Tests that need a change:**

- `reset()` is gone. Use `harness.api.clear_calls()`, which forgets the recorded calls and keeps helpers and `notify_services`. A test that relied on `reset()` to wipe those opens a new `async with AppTestHarness(...)` block.
- An app's `call_service(..., return_response=True)` raises `NotImplementedError` unless the test supplies the data. The test fails even if the app catches the error. The call used to get an empty response. Entity methods such as `TimerListEntity.create_timer()` ask for a response too. Add `harness.api.set_outcome("call_service", {...}, service="get_events")`, or `{}` as the data when the app ignores it.

**What you can delete:** a mock or wrapper around `harness.api.call_service` that makes a call fail, returns data, or checks something as the call is made. [`set_outcome`](../testing/harness.md#choosing-what-a-write-does) does all three, and the call stays recorded:

=== "Before"

    ```python
    --8<-- "pages/operating/snippets/upgrading_mocked_call_service.py:mock"
    ```

=== "After"

    ```python
    --8<-- "pages/operating/snippets/upgrading_set_outcome.py:outcome"
    ```

If the app's `except CommandRejectedError` or `except OutcomeUnknownError` no longer runs after this change, the app made the call without `wait_for_ack=True`. That handler never ran in production either. [Calls the app doesn't wait for](../testing/harness.md#calls-the-app-doesnt-wait-for) explains the rule.

## State Changes in Tests Follow Home Assistant

This applies to tests that use `AppTestHarness`, when upgrading from 0.70 or earlier. App code doesn't change.

**Tests that need a change:**

- `set_states()` takes a list of state dicts instead of a mapping. Replace `set_states({"light.kitchen": "on"})` with `set_states([make_state_dict("light.kitchen", "on")])`, and pass attributes as the third argument of `make_state_dict`.
- `simulate_attribute_change()` with `old_value=` on an entity that isn't seeded now raises `ValueError` unless you also pass `state=`. It used to make up the state `"unknown"`. Seed the entity with `set_state()`.
- `set_state()` raises `ValueError` for an invalid entity ID or a state of `None`.
- `seed_state(entity_id, state_dict)` on a `HassetteHarness` raises `ValueError` if the dict names another entity, has an invalid entity ID, or has no `state` or `attributes`. From an `AppTestHarness`, call `set_states([state_dict])` instead of `require_harness().seed_state(...)`.
- A `FakeApi` you build yourself needs a harness's root: `FakeApi(harness.hassette)`, where `harness` is a started `HassetteHarness`. Any other argument raises `TypeError`.

**Tests that may see different results:**

- An app's `self.api.set_state()` and `self.api.delete_entity()` now change what `self.api` and `self.states` read, and run the app's handlers for that entity. A test that calls `simulate_state_change()` to stand in for the app's own write now runs those handlers twice, so delete that call. After calling an app method directly, call `await harness.drain()` before asserting on what the handlers did.
- `last_changed` stays as it was when a simulated change keeps the state value. It used to move to the current time.
- The old state of a simulated change has the `last_changed` and `last_updated` the entity really had, unless the test gives it a different state value. Both used to be the current time.
- `simulate_attribute_change(..., old_value=None)` leaves an attribute the entity doesn't have out of the old state, as Home Assistant does. It used to be there with the value `None`.

**What you can delete:** `old_value` is now optional in `simulate_state_change()` and `simulate_attribute_change()` when the entity is seeded with the state from before the change. A test that seeds the *new* state and passes a made-up `old_value` still works. [State Changes](../testing/harness.md#state-changes) covers the rules.

State dict factories such as `make_state_dict` are now typed as `HassStateDict`, so `cast("HassStateDict", ...)` around them can go. A type checker now rejects these dicts where your test code declares `dict[str, Any]`. Declare `HassStateDict` (from `hassette.events`) there instead. It may also ask you to replace `LightState(**make_light_state_dict())` with `make_typed_state(LightState, make_light_state_dict())`.

## Registration Is Now Synchronous

This applies when upgrading from 0.70 or earlier. Registering a listener or a job no longer takes `await`.

**What changed:**

- Every `Bus` registration method (`on`, `on_state_change`, `on_attribute_change`, `on_call_service`, the other `on_*` methods, `add_listener`), every `Scheduler` scheduling method (`schedule`, `register`, `add_job`, `run_in`, `run_once`, `run_every`, `run_minutely`, `run_hourly`, `run_daily`, `run_cron`), `remove_all_jobs()` (now returns `None` instead of a `Future`), and the integration `add_button`, `add_switch`, `add_sensor` and `add_binary_sensor` methods are plain calls. They return their `Subscription`, `Job` or entity handle directly, and `await` on them raises `TypeError`. `db_id` is set when the call returns; [Registration IDs and telemetry rows](index.md#registration-ids-and-telemetry-rows) says when its row lands. `bus.wait_for(...)` is unchanged and still awaited.
- A telemetry row write that fails no longer fails your app's startup. Hassette logs one error naming the listener or job, and the registration keeps routing events or firing. Its run history isn't recorded until the next restart writes the row.
- A `Job` you build yourself and pass to `self.scheduler.add_job()` needs `app_key` and `instance_name` set (`app_key=self.app_key, instance_name=self.instance_name`). Without `instance_name`, `add_job()` raises `ValueError` at the call; without `app_key`, the job's run history is recorded under no app. The test harness used to let such a job through.
- Replacing a job (`if_exists="replace"`) no longer waits for the old job's running invocation to finish. The old run is cancelled, and its cancellation can still be unwinding when the replacement's first run starts.
- Registering from a thread (an `AppSync` app, or a sync facade such as `self.bus.sync`) hops to the event loop and waits for the call there. If the loop is blocked for longer than `lifecycle.run_sync_timeout_seconds`, the call raises `TimeoutError`; a call that hadn't started by then is withdrawn, so nothing is registered.
- Calling a registration method directly from a thread (`self.bus.on_state_change(...)` in a sync handler, say) raises `RuntimeError` naming the facade to use, such as `self.bus.sync`. Registration changes state the event loop owns, so threads go through the `.sync` facades.
- The forgotten-`await` guard is gone: `HassetteForgottenAwaitWarning`, `ForgottenAwaitBehavior`, and the `forgotten_await_behavior` setting (global and per app) no longer exist. Remove the setting from `hassette.toml` and from any `AppConfig` that sets it. `self.api.call_service`, `fire_event`, `set_state`, `turn_on`, `turn_off`, `toggle` and `notify` are still `async` and need `await`.

**How to migrate:**

1. Run the codemod over your apps and their tests. It's a single file that needs only Python 3.12 or later, and it names any file it can't parse rather than rewriting it. Download it from the tag of the release you're upgrading to (replace `<version>`, for example `v0.71.0`):

    ```bash
    curl -O https://raw.githubusercontent.com/NodeJSmith/hassette/<version>/tools/strip_registration_await.py
    python strip_registration_await.py path/to/apps path/to/tests
    ```

    It removes `await` from registration calls and renames mock assertions on them (`bus.on_state_change.assert_awaited_once_with(...)` becomes `assert_called_once_with(...)`, `await_count` becomes `call_count`). Python code blocks in Markdown files under those paths are rewritten too. It edits files in place, so commit first. Given a project root, it skips hidden directories such as `.venv`.

2. Run Pyright. The codemod skips aliased receivers (`b = self.bus; await b.on(...)`) and registrations passed to `asyncio.gather`; Pyright reports each as an awaitable-type error.

3. Fix test doubles that mock registration as async. Pyright doesn't catch these. An `AsyncMock()` standing in for `self.bus` or `self.scheduler` makes every registration return a coroutine instead of a `Subscription` or `Job`. Build it with `create_autospec(Bus, instance=True)` and `create_autospec(Scheduler, instance=True)` instead: registration methods become plain mocks, and the methods that are still async (`bus.emit`, `bus.wait_for`) stay `AsyncMock`. Replace any `AsyncMock` assigned straight to a registration method (`scheduler.run_in = AsyncMock(return_value=job)`) with `MagicMock`.

**New symptom for a forgotten `await` on a service call:** nothing names your app anymore. The call silently does nothing, and Python later logs `RuntimeWarning: coroutine '...' was never awaited` through the `py.warnings` logger. Enable Pyright's `reportUnusedCoroutine` to catch it as you type; see [Troubleshooting](../troubleshooting.md#enabling-pyright).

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

## Building Hassette in One Step

This applies when upgrading from 0.70 or earlier. Each item below starts with who it affects: `hassette run` deployments, embedders (programs that run Hassette from their own Python code instead of `hassette run`), or test-harness users (anyone testing with `hassette.testing`).

**Import-time reads in apps.** Affects `hassette run` deployments and embedders. Hassette now imports your app modules while it starts, before any root is current. A module that calls `HassetteConfig.get_config()`, `Hassette.get_instance()` or `date_utils.now()` at import time raises `HassetteNotInitializedError`, and the app fails to load. Import-time timezone conversions, such as parsing a state model at module level, use the system timezone instead of your configured one. Move these reads into `on_initialize`.

**Embedding.** Affects embedders. `Hassette(config)` now builds the whole service tree, and `wire_services()` is gone. Build and run the root through `create_core()`, which is now a context manager that makes the root current for the block:

```python
--8<-- "pages/operating/snippets/embed_create_core.py"
```

`run_forever()` raises `RootNotCurrentError` when its root isn't the current one. The error names which cause it hit: no root is current, or another one is. The current root is one process-wide slot. `create_core()` raises `RuntimeError` while another root is current, including a test harness's root that hasn't been stopped.

These globals are gone:

- `HASSETTE_INSTANCE`
- `HASSETTE_CONFIG`
- `use_hassette_config()`
- `set_global_hassette()`
- `get_hassette_config()`

Read the root with `context.get_hassette()` and its config with `context.get_hassette().config`. Build a root to run only through `create_core()`. `context.use_hassette(build)` also makes a root current, but it is for tests and custom harnesses. It skips the startup tasks (`.env` loading, app manifest validation, the early app import and console logging), so a root built that way starts with no apps.

**Tasks created outside an app.** Affects `hassette run` deployments and embedders. A task created with no task bucket in context, such as one a library starts from its own callback, is no longer tracked by Hassette. It isn't cancelled at shutdown. If it fails without anyone retrieving the exception, the failure goes to asyncio's log rather than Hassette's failure telemetry. Spawn work that needs shutdown cancellation and failure reporting through the owning task bucket. In an app, call `self.task_bucket.spawn(...)`. Framework and embedder code calls `task_bucket.spawn(...)` on the owning resource. See [Task Bucket](../core-concepts/apps/task-bucket.md).

**Shutdown budget.** Affects `hassette run` deployments and embedders. The command executor now stops in the final shutdown stage, after everything that submits work to it. That stage's fixed budget grew to 25 seconds, so `total_shutdown_timeout_seconds` must now be greater than 25. A configured value of 25 or less is rejected at startup. Raise it above 25 before upgrading; the default is 45 seconds.

**`HassetteHarness`.** Affects test-harness users. The harness builds a fresh root when it starts. It starts every service through the same startup waves as `hassette run` and stops it through the same shutdown. `harness.hassette` raises `HarnessNotStartedError` before `start()`. A harness starts once: a second `start()`, whether the first is still running, stopped or failed, raises `RuntimeError`. A fixture that restarted one harness builds a new one for each start instead. A `start()` that fails cleans up what it had started, so there is nothing to stop afterwards. Every service is always there, so delete these:

- The component builders: `with_bus()`, `with_scheduler()`, `with_state_proxy()`, `with_state_registry()`, `with_app_handler()` and the rest.
- `has_component()`.
- The `skip_global_set=` argument.

`with_api_mock()` and `with_file_watcher()` remain; call them before `start()`. A fixture that replaced a service by writing a private attribute, such as `harness.hassette._state_proxy = mock`, now writes it on a root that is already running, so the real service keeps running. Drop those writes and use the public accessors. Harnesses that run at the same time (under `asyncio.gather()`) now share one current root, the most recently started one. Free-function time reads such as `date_utils.now()` see that harness's clock. Each harness's scheduler and `self.now()` still use its own ([Concurrency](../testing/concurrency.md#time-control-and-concurrency)). Pass a failure sink as `HassetteHarness(config, failure_sink=...)` instead of setting `harness.hassette.failure_sink`. Services that would reach Home Assistant are offline doubles. State reads answer from the states the test seeded, and reading an entity that isn't there raises `EntityNotFoundError`, as Home Assistant's 404 would. History and logbook reads answer empty. A write through the root `Api` raises `OfflineHomeAssistantError`.

**`AppTestHarness`.** Affects test-harness users. A harness now works for one `async with` block. Entering it again raises `RuntimeError`, so build a new harness for each block. Every property and method except `app_failures()` also raises `RuntimeError` once the block begins to exit. A test that read `harness.api` (`harness.api_recorder` before its rename) after the block saves it to a variable inside the block instead (see [Calls made at shutdown](../testing/harness.md#calls-made-at-shutdown)). Move other reads inside the block. A mock that uses the harness, such as one that seeds a state when the app calls a service, now raises if `on_shutdown` calls it. Undo that mock before the block ends.

**`mock_executor`.** Affects test-harness users. `harness.mock_executor` is now a `HarnessCommandExecutor` that the bus and the scheduler share, so its `execute` call count includes listener invocations as well as job runs. It has no object-level `reset_mock()`; reset the individual method you assert on, such as `harness.mock_executor.execute.reset_mock()`.

## App Cache Renamed to App Store

This applies when upgrading from 0.68 or earlier. The app cache is now the [app store](../core-concepts/store/index.md). It stores values as JSON instead of pickling them, and it starts empty.

**Renamed names.** Each old name stops working; update every use:

| Old | New |
|---|---|
| `self.cache` | `self.store` |
| `hassette.cache`, `AsyncCache`, `SyncCache` | `hassette.store`, `AsyncStore`, `SyncStore` |
| `cache_key`, `cache_shared` on an app's section in `hassette.toml` | `store_key`, `store_shared` |
| `default_cache_ttl` in `[hassette]` | `default_store_ttl` |
| `default_cache_ttl` class attribute on an app | `default_store_ttl` |

An old `cache_key` or `cache_shared` key stops Hassette at startup with the unknown-key error, in `hassette.toml` or in a `HASSETTE__APPS__*` variable. In both places, the error names the replacement: `store_key` or `store_shared`. An old `default_cache_ttl` class attribute on an app raises no error: it is simply never read, so the app's entries stop expiring until it is renamed.

**Removed test helpers.** `DummyCache`, `DummySyncCache`, `CacheProtocol`, the `dummy_cache` fixture and the `cache=` argument to `App` are gone. Tests run apps through `AppTestHarness`, which backs every app with a real store; its `store=` argument seeds values before the app starts (see [Seeding the App Store](../testing/harness.md#seeding-the-app-store)). Helper code typed against `CacheProtocol` takes an `AsyncStore` instead.

**Reads return JSON.** A value stored as a set, tuple, dataclass, model, enum or datetime reads back as its JSON form. Code that read one of these back needs a rebuild step, such as `Model.model_validate(value)` or `TypeAdapter(T).validate_python(value)`. [What Can Be Stored](../core-concepts/store/index.md#what-can-be-stored) lists what changes shape.

**Stores start empty.** Each store moves from `{data_dir}/<key>/cache/cache.db` to `{data_dir}/<key>/store/store.db`. The new version doesn't read the old files, so every app's stored values reset once. The log shows `Created empty store at <path>` for each one. The old `cache.db` files, their `-wal` and `-shm` companions, and any add-on `cache.snapshot.db` stay where they were. Delete them once rolling back is no longer an option. In the Home Assistant add-on, `data_dir` moves too, from the add-on's private `/data` to the `data` folder in its config folder (see [Data Folder](../getting-started/addon/configuration.md#data-folder)). The old files stay in `/data`, where Samba and the editors can't reach them and nothing reads them.

Rolling back to the previous release reads its old `cache.db` files again, with the values they held at the upgrade. Values written after the upgrade aren't visible to it. Revert `store_key` and `store_shared` to `cache_key` and `cache_shared` as part of the rollback. Until they are reverted, apps that shared a store each open their own, though the shared file itself is untouched.

On the Home Assistant add-on, a backup taken before this upgrade holds `cache.snapshot.db` files. The new version doesn't restore them, so restoring such a backup leaves the app stores empty.

## Declared Entity Values Reset Once

This applies when upgrading from 0.68 or earlier, on every install type. The values of switches, sensors and binary sensors that apps declare (see [Integration Entities](../core-concepts/apps/integration-entities.md)) move out of `hassette.db` into `hassette-state.db` in `data_dir`. Hassette doesn't copy the old values, so each declared entity resets to its default once, at the first start after the upgrade. An app that sets its values from device state sets them again as it runs. A switch that holds an app's own setting comes back at its default. Set it again from Home Assistant.

## App Entries Are Tables Under `[hassette.apps]`

This applies when upgrading from 0.68 or earlier. Each app is written as its own `[hassette.apps.<key>]` table. The `apps` and `manifests` names under `[hassette.apps]` are no longer accepted: `[hassette.apps.apps.<key>]`, `[hassette.apps.manifests.<key>]`, the matching `HASSETTE__APPS__APPS__*` variables, and an `apps=` or `manifests=` argument to `AppsConfig` all stop Hassette at startup. Move each entry up one level to `[hassette.apps.<key>]`.

## Log Persistence Level Removed

This applies when upgrading from 0.63 or earlier. `log_persistence_level` under `[hassette.logging]` is gone. A config that still sets it stops Hassette at startup with the unknown-key error. Delete the line.

Storage no longer has a level floor of its own: every line a logger writes is stored. A per-service field, `log_level` or `framework_log_level` at `DEBUG` used to show its `DEBUG` lines on the console only. Those lines are now stored too, and show in `hassette log` and the web UI. Stored `DEBUG` lines are the first thing the database size limit deletes. To keep them out, set that logger's level back above `DEBUG`.

## `base_url` Paths

`base_url` (in `[hassette]` of `hassette.toml`, or `HASSETTE__BASE_URL`) is the address Hassette builds its Home Assistant URLs from. Versions up to 0.57 dropped any path in it. Newer versions keep the path as a prefix: `https://example.com/ha` connects to `https://example.com/ha/api/` and `wss://example.com/ha/api/websocket`.

If your `base_url` is just a scheme, host and port, such as `http://homeassistant.local:8123`, nothing changes. A trailing `/` makes no difference either.

If it has a path, decide whether Home Assistant is really served there. A reverse proxy that serves Home Assistant under `/ha` needs the path, so keep it. A path copied from the browser, such as `http://ha.local:8123/lovelace/0`, is not part of the address, so remove it:

=== "Before"

    ```toml
    [hassette]
    base_url = "http://ha.local:8123/lovelace/0"
    ```

=== "After"

    ```toml
    [hassette]
    base_url = "http://ha.local:8123"
    ```

Hassette logs the URLs it uses at startup. A leftover path shows up in that line, and in the `Cannot reach Home Assistant at ...` error that follows when the connection fails:

```text
Home Assistant URLs: REST http://ha.local:8123/lovelace/0/api/, WebSocket ws://ha.local:8123/lovelace/0/api/websocket
```

## Required `instance_name`

This applies when upgrading from 0.59 or earlier. Each app section in `hassette.toml` runs one instance of the app, or one per `[[...config]]` block (see [Multiple Instances](../core-concepts/apps/configuration.md#multiple-instances)). Every instance must now set `instance_name` in its `config`. Earlier versions filled in a missing name as `ClassName.<index>` (for example `PresenceApp.0`); Hassette no longer does. A section whose instance has no `instance_name` stops Hassette at startup with an error naming the app key and the instance's position in the config. That includes a section with no `config` at all, and sections with `enabled = false` or `autostart = false`. Add a name to each:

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

A name:

- starts with a lowercase letter
- contains only lowercase letters, digits, and `_`
- doesn't end with `_`
- is at most 128 characters

`upstairs` and `kitchen_lights_2` are valid; `MyApp.0`, `Upstairs`, and `kitchen-lights` are not. Every name must be unique across the whole config, disabled apps included. [Instance Names](../core-concepts/apps/configuration.md#instance-names) has the full rules. `hassette run --check` reports a missing, invalid, or duplicate name without starting Hassette.

The old default `ClassName.<index>` isn't a valid name, so a few other things change with it:

- **`self.instance_name` and `self.unique_name`** both return exactly the instance name. Code that stored a cache key or compared an event's `source` against the old `MyApp.0` form needs the new name.
- **Logger names** are now `hassette.apps.<instance_name>`, with the app's bus, scheduler, and other loggers nested under it. Update `logging` config or log filters that referenced `hassette.MyApp.0` to `hassette.apps.my_app`.
- **Tests that use [`AppTestHarness`](../testing/harness.md)** must set `instance_name` in the harness `config` too, as in `AppTestHarness(MyApp, config={"instance_name": "my_app"})`. Without one, entering the harness raises `AppConfigurationError`.

## Default Cache Directory

This applies when upgrading from 0.61 or earlier, and describes the cache as it was before 0.69. Since 0.69 the cache is the app store, its directory is `store/`, and `cache_key` is `store_key` (see [App Cache Renamed to App Store](#app-cache-renamed-to-app-store)). Upgrading from 0.61 or earlier straight to 0.69 or later starts every store empty, so there is nothing to move. Hassette used to put an app instance's default cache in `{data_dir}/{app_key}/{index}/cache/`, where `index` is the position of the instance's `config` block. 0.62 moved it to `{data_dir}/{app_key}/{instance_name}/cache/`, so reordering `config` blocks no longer moved a cache. That upgrade didn't read the old directory, so every default cache started empty, and the old directories stayed on disk.

## Instances Addressed by Name

This applies when upgrading from 0.61 or earlier. Everything that addressed an app instance by its position in the config now takes its `instance_name`:

- **Routes:** `POST /api/apps/{key}/instances/{instance_name}/{start,stop,reload}`, and an `instance_name` query parameter in place of `instance_index`. Hassette ignores a leftover `instance_index`, so a request that still sends it answers with every instance.
- **Telemetry with no instance:** `/api/telemetry/app/{key}/health`, `/listeners` and `/jobs` used to report the first instance. They now cover every instance, as `/blocking`, `/activity` and the log routes already did, including runs stored under a name that was since renamed or removed.
- **API responses:** the integer position is gone from `AppInstance`, `InstanceOutcome`, `ActionResponse`, `LogEntry`, listener and job summaries, blocking references, and WebSocket messages. Instances are listed in config order, then any still running outside the config, by name. Match `outcomes` to instances by `instance_name`, not by position. Listener and job summaries gain `instance_name`.
- **CLI:** `--instance` takes a name, and `--instance 0` now fails with the list of known names. `app start|stop|reload --json` reports `instance_name` instead of `instance_index`, including under `outcomes`.
- **Python client:** `hassette-client` methods take `instance_name=`, and `action(instance=)` takes a name.
- **Apps:** `App.index`, the `index` constructor argument and the test harness's `index` are removed. So are `AppStateChangePayload.index`, `ExecutionCompletedPayload.instance_index` and the `instance_index` argument of `HassetteExecutionCompletedEvent.from_record`. `AppStateChangePayload.instance_name` is now required and is the second positional field.
- **Web UI links:** `?instance=` takes a name. An old numeric bookmark lands on the app's page.

Older `hassette-client` releases can't read the new responses. The Home Assistant integration stops updating until a release pins the new client.

Rows recorded before instance names can show in blocking findings as "unnamed instance" until retention deletes them. The upgrade rewrites four database tables at startup, so the first start can take longer on a large database. If it times out on slow storage, raise `database.migration_timeout_seconds`. Rolling back past this release requires deleting `hassette.db`.

## App Lifecycle Log Lines

This applies when upgrading from 0.59 or earlier. Hassette's lines about an app starting, stopping, and failing used to be written on the app's own logger. They now come from `hassette.apps.<instance_name>.Lifecycle`. That logger follows the app's `framework_log_level`, else `logging.app_handler`, never the app's `log_level`, and its lines are marked `framework`. To keep seeing an app's lifecycle detail at `DEBUG`, set `framework_log_level = "DEBUG"` in that app's `config`, or `logging.app_handler = "DEBUG"` for every app. [Per-App Log Levels](log-levels.md#per-app-log-levels) has the full breakdown.

## Config Paths and Unknown Keys

Upgrading from 0.56 or earlier, four changes can break an existing setup: Hassette resolves relative paths against the file that sets them, rejects setting names it doesn't recognize, keeps Docker apps inside the config mount, and has apps read the same `.env` files as Hassette. This section lists each one. The [Configuration](../core-concepts/configuration/index.md#file-locations) page has the full rules.

### Check Your Configuration

`hassette run --check` validates your configuration without starting Hassette. It prints the three resolved locations and exits 0:

```console
$ hassette run --check
CONFIG_DIR=/home/you/.config/hassette/v0
CONFIG_HOME=/home/you/project
APPS_DIR=/home/you/project/apps
```

A problem prints to stderr and exits 78, with the closest real setting name when one is near:

```console
$ hassette run --check
Invalid configuration: Unknown configuration keys (they match no Hassette setting):
  - base_ulr (from /home/you/project/config/hassette.toml): did you mean base_url?
See the configuration reference: https://hassette.readthedocs.io/en/stable/pages/core-concepts/configuration/
```

An apps directory that doesn't exist is a warning, not an error: the check still exits 0. If the path in `hassette.toml` was written relative to the working directory, the warning names the directory you probably meant and how to write it from the file's directory:

```console
$ hassette run --check
Warning: Apps directory /home/you/project/config/src/myapps does not exist. Did you mean /home/you/project/src/myapps? A path in a config file is relative to that file's directory, so from /home/you/project/config it is written ../src/myapps
CONFIG_DIR=/home/you/.config/hassette/v0
CONFIG_HOME=/home/you/project
APPS_DIR=/home/you/project/config/src/myapps
```

In Docker, run it inside the running container (the entrypoint would pass the extra arguments on to `hassette run`):

```bash
docker compose exec hassette hassette run --check
```

If the container isn't running, `docker compose run --rm --entrypoint hassette hassette run --check` does the same.

### Unknown Keys

**Unknown keys are startup errors.** A `HASSETTE__*` environment variable or `hassette.toml` key that matches no setting stops `hassette run` with exit code 78. Earlier versions ignored these silently. App definitions are checked too. Each key in a `[hassette.apps.<key>]` table must be an [app registration field](../core-concepts/apps/configuration.md#passing-configuration), and so must the `<FIELD>` in each `HASSETTE__APPS__<APP_KEY>__<FIELD>` variable. Any other key stops startup. Only the app's own `config` table and its `HASSETTE__APPS__<APP_KEY>__CONFIG__<FIELD>` overrides go unchecked.

**Retired items** fail as unknown keys. `config_dir` in a config file is the exception: it fails with its own message. Both exit with code 78. Replace each one:

| Retired | Replacement |
|---|---|
| `HASSETTE__APP_DIR` | `HASSETTE__APPS__DIRECTORY`, or put apps in `/config/apps` (Docker) |
| `HASSETTE__LOG_LEVEL` | `HASSETTE__LOGGING__LOG_LEVEL` (startup logging reads it too) |
| `HASSETTE__INSTALL_DEPS` | `HASSETTE_DOCKER_INSTALL_DEPS` |
| `HASSETTE__PROJECT_DIR` | `HASSETTE_DOCKER_PROJECT_DIR` |
| `HASSETTE__PRUNE_UV_CACHE` | `HASSETTE_DOCKER_PRUNE_UV_CACHE` |
| `[hassette.websocket] connect_retry_max_attempts` | Removed; reconnect pacing is fixed. See [Operating](index.md#websocket-reconnection) |
| `[hassette.websocket] connect_retry_initial_wait_seconds` | Removed; reconnect pacing is fixed. See [Operating](index.md#websocket-reconnection) |
| `[hassette.websocket] connect_retry_max_wait_seconds` | Removed; reconnect pacing is fixed. See [Operating](index.md#websocket-reconnection) |
| `[hassette.websocket] early_drop_stable_window_seconds` | Removed; reconnect pacing is fixed. See [Operating](index.md#websocket-reconnection) |
| `[hassette.websocket] early_drop_max_retries` | Removed; reconnect pacing is fixed. See [Operating](index.md#websocket-reconnection) |
| `[hassette.websocket] early_drop_backoff_initial_seconds` | Removed; reconnect pacing is fixed. See [Operating](index.md#websocket-reconnection) |
| `[hassette.websocket] early_drop_backoff_max_seconds` | Removed; reconnect pacing is fixed. See [Operating](index.md#websocket-reconnection) |
| `[hassette.websocket] max_recovery_seconds` | Removed; reconnect pacing is fixed. See [Operating](index.md#websocket-reconnection) |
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

An app's `env_prefix` is set on its config class, the `AppConfig` subclass the app is generic over, as `model_config = SettingsConfigDict(env_prefix=...)`. [App Configuration](../core-concepts/apps/configuration.md) covers how that class receives its values.

The container's start script reads the `HASSETTE_DOCKER_*` variables, not Hassette itself. They use a single underscore after `HASSETTE` because the double-underscore `HASSETTE__` namespace belongs to Hassette settings.

The renamed variables have no fallback. If an old name such as `HASSETTE__INSTALL_DEPS` is still set, the start script's config check rejects it as an unknown key, prints the "HASSETTE CAN'T START" banner, and the container exits with code 78 after its retry delay. The dependency install never runs under the old name.

**Alternate environment variable spellings are no longer read.** Hassette ignores them like any unrelated variable, so a setup that still uses one silently falls back to the default. Rename each one:

| Removed | Replacement |
|---|---|
| `LOG_LEVEL`, `HASSETTE_LOG_LEVEL` | `HASSETTE__LOGGING__LOG_LEVEL` |
| `HASSETTE_CONFIG_DIR` | `HASSETTE__CONFIG_DIR` |
| `HASSETTE_DATA_DIR` | `HASSETTE__DATA_DIR` |

### Relative Paths

**Relative paths resolve against the file that sets them.** A relative path in `hassette.toml` is relative to that file's directory, not the working directory. This breaks `./config/hassette.toml` layouts that wrote working-directory-relative paths. The rule covers `apps.directory`, `data_dir`, `database.path`, `cli.token_file`, and each app's `app_dir`.

=== "Before"

    ```toml
    # ./config/hassette.toml, run from ./
    [hassette.apps]
    directory = "src/myapps"
    ```

=== "After"

    ```toml
    # ./config/hassette.toml, run from ./
    [hassette.apps]
    directory = "../src/myapps"
    ```

In the old layout, `src/myapps` resolved from the working directory (`./`). Now it resolves from `./config/`, the directory holding `hassette.toml`, so the path needs `../` to reach `./src/myapps`.

### Docker: the `/apps` Volume Is Gone

The image no longer sets `HASSETTE__APP_DIR`, and `apps.directory` defaults to `/config/apps`. If you do nothing, no apps load, and startup warns that `/config/apps` doesn't exist or holds no apps. Moving the files under the config mount is the recommended fix:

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

Use `docker compose up -d` after editing the compose file, not `docker restart`, which keeps the container's old environment.

### App Config `.env` Files

`AppConfig` reads the same `.env` files as the running Hassette config, so values in a file passed with `--env-file` now reach your app settings. A subclass that sets `env_file` in its `model_config` keeps pydantic-settings' meaning: `env_file=None` reads no `.env` file. Under the testing harness, which reads no config files, `AppConfig` reads no `.env` file either; set test values directly instead.

### Verify the Upgrade

Run `hassette run --check` (in Docker, the `docker compose exec` form above) and confirm `APPS_DIR` points where your apps live.

Once Hassette is up, run [`hassette app`](../cli/commands.md#hassette-app). No app should show `failed` (it didn't import or initialize) or `degraded` (only some of its instances started). `stopped` is expected for an app with `autostart = false`, and `blocked` for apps excluded by `hassette run --app`. To see why an app failed, read the logs: they go to the terminal that runs `hassette run`, or in Docker, to `docker compose logs hassette`.

# Troubleshooting

## Can't Connect to Home Assistant

**Token not accepted.** Set `HASSETTE__TOKEN` in your `.env` file or environment. The value must be a long-lived access token from Home Assistant's profile page. See [Authentication](getting-started/ha_token.md).

**Connection refused or timeout.** Hassette keeps retrying every few seconds and logs an ERROR every 5 minutes until the first connection succeeds. Check `base_url` in the `[hassette]` table of `hassette.toml`, not a sub-table like `[hassette.web_api]`. The default is `http://127.0.0.1:8123`. See [Home Assistant URL](core-concepts/configuration/index.md#home-assistant-url). Include the scheme (`http://`) and port explicitly — `homeassistant.local` without the scheme raises [`SchemeRequiredInBaseUrlError`][hassette.exceptions.SchemeRequiredInBaseUrlError] at startup. Use `http://homeassistant.local:8123` instead.

**Extra path in `base_url`.** The `Cannot reach Home Assistant at ...` error names a URL with a path before `/api/websocket`, such as `ws://ha.local:8123/lovelace/0/api/websocket`. Hassette keeps any path in `base_url` and puts it in front of `/api/`, so a URL copied from the browser never reaches Home Assistant's API. Set `base_url` to the address alone, `http://ha.local:8123`. Keep a path only when a reverse proxy (a web server in front of Home Assistant) serves it under that path, as in `https://example.com/ha`. The `Home Assistant URLs:` line at startup shows the REST and WebSocket URLs Hassette builds.

**Running in Docker.** Hassette must reach Home Assistant's network. If Home Assistant runs in a separate container or on a different host, `base_url` must point to its actual address, not `127.0.0.1`. See [Docker Troubleshooting](getting-started/docker/troubleshooting.md#cant-access-the-web-ui).

**Invalid token.** Look for a CRITICAL "rejected the access token" line in the log. Hassette retries 3 times, 60 seconds apart, then stays up but stops connecting. The [Diagnostics page](web-ui/diagnostics.md) in the web UI shows Home Assistant as not connected, with the reason "Home Assistant rejected the access token". Generate a new long-lived token, update `HASSETTE__TOKEN`, and restart Hassette. See [Rejected access token](operating/index.md#rejected-access-token).

**During reconnection**, your app code keeps running. The bus, scheduler, and state manager stay active, and bus handlers resume receiving events after the reconnect with no re-registration.

- `self.states` reads return the last-known cached value. The data may be stale, but reads do not fail once the cache has synchronized, and it refreshes after the reconnect.
- `self.api.call_service()` raises `CommandNotSentError`, since it needs the WebSocket.
- `self.api.get_state()` is a live REST call, not a cache read, so it fails while HA is unreachable.

To react to connection loss, subscribe to [`on_websocket_disconnected` / `on_websocket_connected`](core-concepts/bus/methods.md) on the bus. See [What apps see during reconnection](operating/index.md#what-apps-see-during-reconnection).

## Apps Not Loading

Before the WebSocket connection opens, Hassette imports each enabled app module, resolves the class, and checks the class's base-class order. It logs each failure. An app that can't load shows as `FAILED` once Hassette tries to start it, and the other apps start as usual. A class without a config type parameter uses a bare `AppConfig`, which is not an error. Config *values* are not checked here: they are validated later, when each app instance is created.

After fixing the app's code, run `hassette app start <key>`. It reads an import that failed from disk again. A wrong class name or base-class order means the file did import, so that fix needs [`hassette app reload --changed`](cli/commands.md#hassette-app-reload-changed), or a save with [automatic reloads](web-ui/manage-apps.md#when-code-edits-take-effect) on. So does a fix in a helper that had already loaded, such as adding the name an `ImportError` says is missing from it.

**Syntax error or bad import.** Look for this pattern in the log:

```
ERROR hassette.app.precheck — Failed to load app 'MyApp': SyntaxError: invalid syntax (at /config/apps/my_app.py:12)
```

Fix the syntax error or install the missing dependency.

**Class not found.** The `class_name` in `hassette.toml` doesn't match the actual class name in the file:

```
AttributeError: Class MyApp not found in module apps.my_app (/config/apps/my_app.py)
```

Check for typos in `class_name` in `hassette.toml` and confirm the class is defined at module level.

**Wrong base-class order.** A base class that defines its own `__init__` is listed before `App`, so its `__init__` would run instead of `App.__init__`:

```
ERROR hassette.app.precheck — Failed to load app 'MyApp' due to bad configuration: MyApp inherits from MyMixin before App. ...
```

Move `App` ahead of that base class in the class definition.

**Invalid config.** A required [`AppConfig`][hassette.app.app_config.AppConfig] field has no value and no default, or a value fails validation. This is caught when the instance is created and is followed by the pydantic `ValidationError`:

```
ERROR hassette.core.app_lifecycle.factory.AppFactory — Failed to validate/init config for my_app (MyApp):
```

Only that instance fails to start; other apps and instances still run. Set the missing field in `hassette.toml` or via an environment variable.

**Config value has no effect.** If your config class declares its own fields, a key in `hassette.toml` that doesn't match any of them is kept as an extra attribute, and the field you meant keeps its default. Hassette logs a warning naming the key and, when one is close, the field you probably meant:

```
UserWarning: MyAppConfig - My App (my_app, instance 'my_app') - Unrecognized configuration key(s) don't match any declared field:
  'off_dealy' (did you mean 'off_delay'?)
```

Fix the spelling in `hassette.toml`. A bare `AppConfig` with no fields of its own never warns, since every key is meant as an extra there.

## Forgotten `await` {#forgotten-await}

### A service call has no effect; `coroutine ... was never awaited` in logs

**Symptom:** A light doesn't turn on, or an event never fires, even though the call looks correct. No exception is raised. Some time later, Python logs a warning through the `py.warnings` logger:

```
RuntimeWarning: coroutine 'Api.call_service' was never awaited
```

**Cause:** The call was made without `await`. These calls return a coroutine that does nothing until awaited:

- **Api:** `call_service()`, `fire_event()`, `set_state()`, `turn_on()`, `turn_off()`, `toggle()`, `notify()`
- **Entity methods:** `entity.turn_on()`, `entity.turn_off()`, and other entity service methods

The warning is Python's own. It appears when the dropped coroutine is garbage-collected, which can be well after the call, and it doesn't name your app. A coroutine stored in a variable or on `self` is collected later still.

**Fix:** Add `await` to the call, and run [Pyright](#enabling-pyright) so the next one is caught as you type.

Bus and scheduler registration calls (`on_*`, `add_listener`, `schedule`, `run_*`, `add_job`) are the opposite case: they're plain calls with no `await`, and adding one raises `TypeError` (the returned `Subscription` or `Job` isn't awaitable). `bus.wait_for(...)` is still awaited.

---

### Enabling Pyright {#enabling-pyright}

Pyright's `reportUnusedCoroutine` catches forgotten `await` calls at edit or CI time, before the app runs. It fires on bare calls, `if coroutine:` conditionals, and `None`-returning methods. It does **not** catch the `_ = coro()` / `self.sub = coro()` assignment pattern; for those, Python's `RuntimeWarning` is the only signal.

The Hassette project's own `pyrightconfig.json` already sets `reportUnusedCoroutine: error`. For your app project, add a `pyrightconfig.json` alongside your app files:

```json
{
    "include": ["."],
    "venvPath": ".",
    "venv": ".venv",
    "typeCheckingMode": "basic",
    "reportUnusedCoroutine": "error"
}
```

`basic` mode already enables `reportUnusedCoroutine`, so the last line is redundant if you use `basic` mode — but making it explicit ensures the rule stays active even if the mode changes later.

`venvPath` and `venv` point Pyright at a `.venv` directory in the project root, which `uv sync` creates. Change both values when the virtual environment lives elsewhere.

Add Pyright as a dev dependency, then run it:

```bash
uv add --dev pyright
uv run pyright
# or, if installed globally:
pyright
```

## Handler Registration Fails

**[`ListenerNameRequiredError`][hassette.exceptions.ListenerNameRequiredError].** `bus.on()` and every `bus.on_*()` registration method require a `name=` parameter (`wait_for` generates its own). Leaving it out raises Python's `TypeError`; passing an empty name raises this error at registration time. Add a stable, descriptive name:

```python
self.bus.on_state_change("light.kitchen", handler=self.on_light_change, name="kitchen_light")
```

**[`DuplicateListenerError`][hassette.exceptions.DuplicateListenerError].** Two listeners registered within the same app instance and session share the same `name` and topic. Use a different name for each listener, or remove the first registration before re-registering. Cross-session duplicates (after a restart) are replaced automatically and don't raise this error.

## Handler Never Fires

Work through this checklist in order.

**1. Entity ID typo.** Hassette does not error on a non-existent entity ID. The handler simply never fires. When an app registers `on_state_change` or `on_attribute_change` for an ID missing from the state cache, Hassette logs a WARNING. The warning names the listener and the entity ID, and suggests the closest known ID when one exists. Glob patterns never trigger it, and neither does registration before the state cache has loaded. Double-check the entity ID string. Confirm the entity exists and its exact ID in Home Assistant under **Developer Tools > States**, or check it from your app with `await self.api.entity_exists("light.kitchen")`.

**2. `changed_to` literal doesn't fit the state.** Home Assistant state values are strings. A bool or number literal is coerced before comparing, so `changed_to=True` matches `"on"`, `"true"`, `"yes"`, or `"1"`, and `changed_to=20` matches `"20.0"`. Any other string never matches it: a cover reports `"open"`, not `"on"`, so `changed_to=True` never fires there. Compare against the exact state string instead. See [Literal coercion](core-concepts/bus/predicate-reference.md#literal-coercion).

**3. Domain excluded by config.** Check `bus_excluded_domains` and `bus_excluded_entities` in `hassette.toml`. Events from excluded domains are dropped before reaching any handler.

**4. Attribute-only change.** `on_state_change` fires when the main state value changes. If only an attribute changed (brightness, temperature, etc.) without the state string changing, the handler won't fire. Pass `changed=False` to receive both state and attribute changes. See [Filtering](core-concepts/bus/filtering.md#changedfalse).

**5. App not enabled.** Check that the app's config block has `enabled = true` (the default). A disabled app's handlers are never registered.

## Scheduler Not Firing

**Job scheduled for the past.** `run_once(at="07:00")` called after 7 AM defers the job to tomorrow and logs a WARNING. `run_daily(at="07:00")` fires at the next 7 AM occurrence.

**Unit confusion.** `run_every(seconds=5)` fires every 5 seconds. Use named parameters to be explicit: `run_every(minutes=5)`. For `run_cron`, `"5 * * * *"` means "at minute 5 of every hour," not "every 5 minutes." Use `"*/5 * * * *"` for a 5-minute interval.

**Exception in the task.** Unhandled exceptions inside scheduled tasks are caught, logged at ERROR level, and swallowed. The scheduler keeps running. Check your logs for the traceback.

See also: [Job Management](core-concepts/scheduler/management.md#handle-errors).

## Database Degraded / History Missing {#database-degraded-telemetry-missing}

**Stats show a placeholder (`—`), the Apps page says it couldn't check every app, or it fails to load.** Hassette's database is unavailable. Check disk space and file permissions. When writes keep failing, or the database can't be opened at startup, Hassette exits instead. A damaged or newer file is [set aside](core-concepts/database.md#set-aside).

In Docker, check the data volume:

```bash
docker compose run --rm --entrypoint df hassette -h /data
```

The database file is at `/data/hassette.db` by default.

**Safe to delete.** Deleting `hassette.db` removes only history: past runs, logs and restarts. `hassette-state.db` and the `store.db` files are different: they hold app data that exists nowhere else ([which file holds what](core-concepts/database.md#files)). Stop Hassette first, then follow the [recovery steps](core-concepts/database.md#recovery). Hassette recreates the database at the next start.

**The run history is empty after a start.** Hassette found `hassette.db` damaged, or in a newer version's format after a rollback. It moved the file to `hassette.db.set-aside`, logged a WARNING with both paths, and started a new one. A damaged file needs no action. After a rollback, see [A Database That Can't Be Used](core-concepts/database.md#set-aside) to get the history back once you've upgraded again.

See also: [Database](core-concepts/database.md#degraded-mode).

## Stored Data Not Persisting

**Data lost after restart.** Verify `data_dir` is correctly configured and writable. In Docker, ensure the `/data` volume is mounted. In the Home Assistant add-on, `data_dir` is the `data` folder in the add-on's config folder (see [Data Folder](getting-started/addon/configuration.md#data-folder)). Store files live under `data_dir`.

**Multi-instance collisions.** Each app instance gets its own store by default. If the app's section in `hassette.toml` sets an explicit `store_key`, every instance of that app shares one store. Remove the `store_key`, or use `self.app_config.instance_name` as a key prefix to isolate each instance's data:

```python
key = f"{self.app_config.instance_name}:last_seen"
```

See also: [App Store](core-concepts/store/patterns.md#troubleshooting).

## Store File Refused {#store-file-refused}

**An app fails to start with `StoreRefusedError`.** The log line reads `Refused to open app store database <path>: the file is corrupt or not a SQLite database` or `... written by a newer Hassette (schema version N; this version reads up to M)`. Hassette never deletes, moves or recreates the file, and adds no tables or rows to it. Every instance that shares the file fails the same way, and the other apps keep running.

- **`corrupt`**: SQLite reports the file as damaged, or as not a database at all. Stop Hassette, then restore the file from a backup, or delete it to start that app's store empty.
- **`too_new`**: a newer version of Hassette wrote the file. Upgrade Hassette to that version. Otherwise stop Hassette, then restore an older copy from a backup, or delete the file.

The log line names the file: `<path>` is `{data_dir}/{app_key}/{instance_name}/store/store.db`, or `{data_dir}/{store_key}/store/store.db` when the app sets `store_key`. It keeps two companion files beside it, `store.db-wal` and `store.db-shm`. Restore all three from the same backup, or delete all three together. A backup with no `-wal` or `-shm` file means deleting the current ones before restoring, or SQLite can replay a stale `-wal` onto the restored file.

**In Docker**, `data_dir` is the `/data` volume. The commands below use the store of app `my_app`, instance `kitchen`. Replace `/data/my_app/kitchen/store` with the folder from the log line. To delete the store's files:

```bash
--8<-- "pages/snippets/troubleshooting/store_delete_docker.sh"
```

Each deleted file prints a `removed` line. If none prints, the path is wrong and nothing was deleted.

To restore them instead, put the backup's `store.db`, and its `-wal` and `-shm` files if it has them, in an empty `backup` folder beside `docker-compose.yml`. The container's user (UID 1000) must be able to read them. Then run:

```bash
--8<-- "pages/snippets/troubleshooting/store_restore_docker.sh"
```

Each restored file prints a line with its old and new path.

**In the Home Assistant add-on**, `data_dir` is the `data` folder in the add-on's config folder, which Samba and the editors reach under `app_configs/` (see [Data Folder](getting-started/addon/configuration.md#data-folder)). Stop the add-on from its page first. The add-on also keeps a `store.snapshot.db` beside each store file for its backups, and restores it at start whenever `store.db` is missing. The snapshot holds the store as of the last backup. Deleting only the other three rolls the store back to it at the next start. If that backup ran after the file went bad, or while a newer Hassette ran, the restored copy is refused too. To start the store empty, delete `store.snapshot.db` too. Restoring a Home Assistant backup of the add-on also restores its store files.

**A store call raises `sqlite3.DatabaseError: database disk image is malformed`.** The startup check reads the file header, the schema and the first row of the table, so damage deeper in the file shows up on the first `get` or `set` that reaches it. The call raises again each time. The fix is the same as for `corrupt` above.

## Account File Refused {#account-file-refused}

**Nobody can log in, and every API token gets HTTP `503` with `auth_store_unavailable`.** Hassette can't use `{data_dir}/hassette-auth.db`, which holds the account and the API tokens. Your apps keep running. One ERROR at startup names the file and says why:

- **`the file is corrupt or not a SQLite database`**: restore the file from a backup, or start over as below.
- **`written by a newer Hassette`**: upgrade Hassette to that version.
- **`Couldn't open the account database`**: usually permissions. Hassette's user must own the file and be able to write to its folder.

To start over, stop Hassette and delete `hassette-auth.db`, `hassette-auth.db-wal` and `hassette-auth.db-shm` together. This removes the account and every API token. The next start prints a setup code. In Docker, run:

```bash
--8<-- "pages/snippets/troubleshooting/auth_delete_docker.sh"
```

In the Home Assistant add-on, the next start restores `hassette-auth.snapshot.db`, the last backup's copy. Delete that too to start over.

## Entity State File Refused {#entity-state-file-refused}

**Apps that declare entities fail to start with `StoreRefusedError`.** Hassette keeps the switches, sensors and binary sensors apps declare with [`self.integration`](core-concepts/apps/integration-entities.md) in `{data_dir}/hassette-state.db`. Hassette never deletes, moves or recreates this file. If it can't use it, one ERROR at startup says why, and every app instance that declares entities fails with the same error. Apps that declare none keep running.

- **`Refused to open entity state database <path>: the file is corrupt or not a SQLite database`**: SQLite reports the file as damaged, or as not a database at all.
- **`... written by a newer Hassette (schema version N; this version reads up to M)`**: a newer version of Hassette wrote the file. Upgrade Hassette to that version.
- **`Refused the stored entities of app instance '<app_key>/<instance_name>' in <path>: its stored document doesn't parse`**: the rest of the file is fine, but this one instance's stored entities don't parse. Only that instance fails.

To fix it by hand, stop Hassette first. Deleting the file while Hassette runs changes nothing you can see: Hassette keeps writing to the open file. Then do one of these:

- Restore `hassette-state.db`, `hassette-state.db-wal` and `hassette-state.db-shm` from the same backup. If the backup has no `-wal` or `-shm` file, delete the current one first, or SQLite can replay a stale `-wal` onto the restored file.

    In Docker, put the backup's files in an empty `backup` folder beside `docker-compose.yml`, readable by the container's user (UID 1000). These commands clear the old `-wal` and `-shm` files, then copy the backup into the `/data` volume:

    ```bash
    --8<-- "pages/snippets/troubleshooting/entity_state_restore_docker.sh"
    ```

- Reset every declared value: delete `hassette-state.db`, `hassette-state.db-wal` and `hassette-state.db-shm` together. Apps set their values again when they start. In the Home Assistant add-on, delete `hassette-state.snapshot.db` too, or the add-on restores it at the next start.

    In Docker, run:

    ```bash
    --8<-- "pages/snippets/troubleshooting/entity_state_delete_docker.sh"
    ```

    Each deleted file prints a `removed` line.

- Roll back to the last backup, in the Home Assistant add-on only: delete `hassette-state.db`, `hassette-state.db-wal` and `hassette-state.db-shm`, and keep `hassette-state.snapshot.db`. The next start restores the snapshot, which holds the values as of the last backup. If that backup ran after the file went bad, or while a newer Hassette ran, the restored copy is refused too.
- Reset one instance's values, using the `app_key` and `instance_name` from the error. Python's built-in `sqlite3` module makes the change, so you don't need the `sqlite3` tool (use `python3` where `python` isn't found). Replace `/path/to/data_dir` with your `data_dir`, which `hassette.toml` sets and which has a platform-specific default (see [Data Directory and Upgrades](core-concepts/configuration/index.md#data-directory-and-upgrades)). `mode=rw` makes a wrong path fail instead of creating an empty file, and `as_uri()` encodes characters like `#` and `?` in the path so SQLite doesn't misread them:

    ```bash
    python -c "import pathlib, sqlite3; p = pathlib.Path('/path/to/data_dir/hassette-state.db'); c = sqlite3.connect(p.as_uri() + '?mode=rw', uri=True); print(c.execute(\"DELETE FROM entities WHERE app_key = 'my_app' AND instance_name = 'kitchen'\").rowcount); c.commit()"
    ```

    The command prints the number of rows it deleted. Expect 1 or more. A `0` means the `app_key` or `instance_name` doesn't match a stored row, so check both against the error.

    In Docker, `data_dir` is the `/data` volume. Stop the container, then run the same line in a one-off container that shares the volume:

    ```bash
    docker compose stop hassette
    docker compose run --rm --entrypoint python hassette -c "import pathlib, sqlite3; p = pathlib.Path('/data/hassette-state.db'); c = sqlite3.connect(p.as_uri() + '?mode=rw', uri=True); print(c.execute(\"DELETE FROM entities WHERE app_key = 'my_app' AND instance_name = 'kitchen'\").rowcount); c.commit()"
    docker compose start hassette
    ```

    In the Home Assistant add-on, use one of the other three fixes instead.

A refused instance that is no longer in your configuration logs its ERROR at every start until you remove its stored entities this way.

In the Home Assistant add-on, `data_dir` is the `data` folder in the add-on's config folder, which Samba and the editors reach under `app_configs/` (see [Data Folder](getting-started/addon/configuration.md#data-folder)). Stop the add-on from its page, then restore or delete the files there. Restoring a Home Assistant backup of the add-on also restores the file.

**An entity `set()` or an app start fails with `sqlite3.DatabaseError: database disk image is malformed`.** The startup check reads every stored document, so this is damage that only a later write reached. A failed `set()` raises the error to its caller: the entity keeps its previous value, the instance keeps running, and each later write tries again. A failed write while an app starts fails that instance's start. The file isn't refused as a whole. The fix is the same as for `corrupt` above.

## Custom State Class Not Registering

**Missing `domain` annotation.** Every custom state class needs a `domain: Literal["your_domain"]` field. Without it, the class raises `NoDomainAnnotationError` internally and is not registered.

**`super().__pydantic_init_subclass__()` not called.** If you override `__pydantic_init_subclass__`, make it a `@classmethod` and call `super().__pydantic_init_subclass__(**kwargs)` to preserve registration. Without that call, subclasses of your class are silently left out of the registry.

See also: [Custom States](core-concepts/states/custom-states.md#troubleshooting).

## Web UI Not Accessible

**Running locally.** Open `http://localhost:8126/` after starting Hassette.

**Running in Docker.** Ensure `docker-compose.yml` includes `ports: ["8126:8126"]`.

**Changed address.** Check `port` and `host` under `[hassette.web_api]` in `hassette.toml`. With another `port`, use that number in the URL. With `host = "127.0.0.1"`, the UI opens only on the machine Hassette runs on, and a port published from Docker doesn't reach it.

See also: [Web UI](web-ui/index.md).

## Docker-Specific Issues

For container startup failures, dependency installation, health check failures, hot reload issues, and network configuration, see the [Docker Troubleshooting](getting-started/docker/troubleshooting.md) guide.

## Exception Reference

### Connection

**`InvalidAuthError`** Extends `HassetteError`. Home Assistant rejected the token. Hassette handles it internally on the WebSocket connection and never raises it into app code. Hassette retries 3 times, 60 seconds apart. Then it stays up and stops connecting. Generate a new long-lived access token, update `HASSETTE__TOKEN`, and restart.

**`BaseUrlRequiredError`** `base_url` is empty or has no hostname. Set the full URL, for example `http://homeassistant.local:8123`.

**`SchemeRequiredInBaseUrlError`** `base_url` has no scheme, or a scheme other than `http://` or `https://`. A host and port with no scheme, such as `homeassistant.local:8123`, raises it. So does a WebSocket URL like `wss://ha.example.com`. Use `http://` or `https://`, and Hassette derives the WebSocket URL from it.

**`IPV6NotSupportedError`** `base_url` contains an IPv6 address, which Hassette does not support. Use a hostname or IPv4 address instead.

**[`ResourceNotReadyError`][hassette.exceptions.ResourceNotReadyError]** A `self.states` read happened before [`StateProxy`][hassette.core.state_proxy.StateProxy] finished its first synchronization. It clears on its own once startup completes, so retry shortly after.

Api calls raise one of three classes, named for whether the command reached Home Assistant:

**[`CommandNotSentError`][hassette.exceptions.CommandNotSentError]** The command never reached HA, so it did not apply and is safe to send again. The WebSocket was disconnected, the socket write failed, or a REST request couldn't connect (refused, DNS or TLS failure). A REST call made before the client session is up raises it too. A REST connect that hangs until the timeout raises `ResponseTimeoutError` instead (see [Errors and unknown outcomes](core-concepts/api/methods.md#errors-and-unknown-outcomes)).

**[`CommandRejectedError`][hassette.exceptions.CommandRejectedError]** HA answered a WebSocket command with an error. A rejected entity or helper command did not apply, but a service or script may have partly run before it failed, so check state before re-sending a `call_service`. Check `e.code` for HA's structured error type, such as `not_found`. A REST status error raises [`HttpRequestError`][hassette.exceptions.HttpRequestError] (or `EntityNotFoundError` for a 404) instead.

**[`OutcomeUnknownError`][hassette.exceptions.OutcomeUnknownError]** A command was sent, but no response arrived, so it may or may not have applied. It is raised as [`ResponseTimeoutError`][hassette.exceptions.ResponseTimeoutError] (no response in time) or [`ResponseLostError`][hassette.exceptions.ResponseLostError] (the connection dropped while waiting), on either transport. Don't re-send a write blindly. Check state first: read the target entity's state after `call_service` or `fire_event`, or call `helpers.list(domain)` after a helper change. A REST response cut off while Hassette reads its body isn't covered by this class. See [Errors and unknown outcomes](core-concepts/api/methods.md#errors-and-unknown-outcomes).

### Registration

**`ListenerNameRequiredError`** `name=` was empty on a bus registration call (leaving it out entirely raises `TypeError`). Add a stable `name=` parameter to the registration.

**`DuplicateListenerError`** Two listeners in the same app instance registered with the same name and topic. Use distinct names.

### State Conversion

**Unregistered domains** A state from a domain with no registered state class converts to `BaseState`. `self.states.<domain>` raises `AttributeError` naming the domain. Use `self.states[<YourStateClass>]` for a custom state class.

**`NoDomainAnnotationError`** A state class is missing `domain: Literal["..."]`. Add the annotation.

**[`InvalidDataForStateConversionError`][hassette.exceptions.InvalidDataForStateConversionError]** Event data was passed where a state dict was expected. Pass `event.payload.data.new_state` (or `old_state`) instead of the whole event.

**[`UnableToConvertStateError`][hassette.exceptions.UnableToConvertStateError]** The state dict exists but cannot be coerced to the target state class. Check that the class fields match the entity's actual attributes.

**[`InvalidEntityIdError`][hassette.exceptions.InvalidEntityIdError]** An entity ID string is malformed (wrong format, empty, wrong type). Entity IDs must follow the `domain.object_id` pattern.

### Dependency Injection

**`DependencyInjectionError`** The handler signature is invalid. A parameter uses `*args` or is positional-only. Fix the handler signature. (Parameters without type annotations are skipped by injection, not rejected.)

**[`DependencyResolutionError`][hassette.exceptions.DependencyResolutionError]** Injection succeeded at inspection time but failed at runtime while extracting or converting a value. Check the event data and the type annotations in the handler.

### Lifecycle

**Registry validation warnings** Startup registry validation logs each problem it finds as a warning and never stops startup. A malformed custom state class is a typical cause. The startup log ends the list with `Registry validation: N issue(s) found`, and the lines above it name each issue. Fix the class each warning names, then restart Hassette.

**`RegistryValidationError`** Raised only when your own code calls `hassette.conversion.validate_registries(strict=True)` and validation finds error-level issues. Hassette's startup never raises it. The exception's `issues` attribute lists every problem found.

**[`AppActionFromHookError`][hassette.exceptions.AppActionFromHookError]** An app's lifecycle hook asked Hassette to start, stop or reload an app. Hassette waits for the hook before it acts on any app, so the request could never finish. Make the call from an event handler or a scheduled job ([Starting and Stopping Apps from a Hook](core-concepts/apps/lifecycle.md#app-actions-from-a-hook)).

### Configuration

**`StoreRefusedError`** An app's store file, or `hassette-state.db`, is damaged or was written by a newer Hassette, so the app fails to start. See [Store File Refused](#store-file-refused) or [Entity State File Refused](#entity-state-file-refused).

**`CannotOverrideFinalError`** A class overrides a lifecycle method marked as final (such as `initialize`). Use the public hook instead: `on_initialize` on `App`, or `on_initialize_sync` on `AppSync`.

**`InvalidInheritanceError`** An app class inherits from [App][hassette.app.app.App] incorrectly. Check the class definition and the error message for details.

### Framework Base

**[`HassetteError`][hassette.exceptions.HassetteError]** The base class for all Hassette exceptions. Catch this to handle any Hassette-raised error generically.

**`FatalError`** Extends `HassetteError`. Marks a failure the raising component can't recover from. Raised during startup, it stops Hassette. Raised by a service's `serve()`, it leaves the service `CRASHED`, and Hassette exits if that service is required. Subclasses include `BaseUrlRequiredError`, `SchemeRequiredInBaseUrlError`, `IPV6NotSupportedError`, `ServerUrlError` (and its subclasses), `CredentialResolutionError`, and `RestartRefusedError`.

**[`LifecycleReentryError`][hassette.exceptions.LifecycleReentryError]** Extends `HassetteError`. An app called its own `initialize()` or `shutdown()` from one of its hooks, handlers, jobs, or tasks. The call is rejected and changes nothing. See [Automatic Cleanup](core-concepts/apps/lifecycle.md#automatic-cleanup) for what to do instead.

**[`ResourceFailedError`][hassette.exceptions.ResourceFailedError]** Extends `HassetteError`. Raised by `initialize()` or the task `start()` returns when initialization fails or a restart is refused, by `start()` itself when it refuses a restart before creating that task, and by `shutdown()` only when its coordinator itself fails (failing shutdown hooks are returned in the `ShutdownOutcome` instead). The failure was already logged with its traceback, so the log shows it once as an ERROR and then a one-line WARNING from each resource it reached. Read `exc.original` for the exception that actually failed, such as an initialization hook's `ValueError` or a `RestartRefusedError`. See [Lifecycle failures](core-concepts/apps/lifecycle.md#when-a-lifecycle-call-fails).

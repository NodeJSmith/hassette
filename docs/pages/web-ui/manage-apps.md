# Manage Apps

The apps dashboard shows every registered automation at a glance: health status, recent errors, and lifecycle controls, all without leaving the browser.

The apps page is the landing page of the web UI. Navigating to `/` redirects to `/apps`.

## Check App Health

![Apps page table](../../_static/web_ui_apps.png)

The stats strip at the top shows aggregate counts: **TOTAL**, **RUNNING**, **FAILED**, **DEGRADED**, **STOPPED**, **DISABLED**, **HANDLERS**, and **RUNS/HR**. A non-zero **FAILED** or **DEGRADED** count turns that cell red or amber. Zero in both means all automations are fully healthy.

Below the strip, the app table shows one row per app with the following columns:

| Column | What it shows |
|--------|--------------|
| **APP** | Status dot, display name (the app key unless `display_name` is set), and class name. Apps with `autostart = false` also show a **no autostart** chip. |
| **STATUS** | Lifecycle state badge: `RUNNING`, `STOPPED`, `FAILED`, `DEGRADED`, `DISABLED`, or `BLOCKED`. An amber **N blocking** badge follows it when the app [blocked the event loop](../core-concepts/blocking-io-detection.md#finding-blocking-calls) in the selected time window. Click it to see the call sites on the app's overview. The badge is unrelated to the `BLOCKED` status, which comes from `hassette run --app`. A red **needs restart** badge marks an instance whose teardown may have left work running; hover it for the reason. Only restarting Hassette clears it (see [Instances that need a restart](../operating/index.md#instances-that-need-a-restart)). On a multi-instance app the parent row reads **N need restart** when several instances are flagged, or **needs restart** for one, and each flagged instance row carries its own badge. |
| **LAST ERROR** | Most recent error message, truncated. Click to expand the full message. Shows `—` when the app is healthy. |
| **RUNS** | An activity sparkline showing invocation frequency over the selected time window, plus the total run count. |
| **LAST FIRED** | Relative timestamp of the most recent handler or job execution, for example "3 min ago". Shows `—` if the app has never fired. |
| **ACTIONS** | Context-sensitive buttons based on current status. See [Start, Stop, and Reload](#start-stop-and-reload) below. |

Clicking a **LAST ERROR** cell expands the full error message inline:

![Error spotlight](../../_static/web_ui_detail_error_spotlight.png)

An instance flagged as needing a restart shows the **needs restart** badge under its status:

![An app row with the needs restart badge](../../_static/web_ui_needs_restart_badge.png)

### Find a specific app

The search box above the table filters rows by app key and class name as you type. The status filter popover on the **STATUS** column header narrows the table to one lifecycle state. Per-status counts appear in the popover. Searching and status filtering work together.

### Drill into an app

Click an app's name to open the App Detail view. The detail view shows health indicators, a handler list, recent activity, and error details across five tabs.

![App detail overview](../../_static/web_ui_app_detail_overview.png)

The strip at the top of the overview shows the instance's health over the selected time window: error rate, average handler duration, and average job duration (skipped job runs aren't included). It reads the same numbers as `hassette app health`. **Handlers** counts the handlers and jobs registered now.

When no instance is selected in the URL (`?instance=`), the health numbers cover the whole app. They then include runs under [renamed or removed instance names](../core-concepts/apps/configuration.md#instance-names). `hassette app health --instance <name>` counts one name only.

Health counts every run in the window, including runs of handlers that no longer exist, so an error can show in the error rate without a matching failing row in the handler list.

??? note "Which runs count toward health"
    Health includes runs of handlers and jobs removed since they ran: a `once=True` listener after it fires, a finished `wait_for`, a cancelled subscription, or a removed job. The handler list shows only current registrations, so an error from one of these appears in the health numbers and the Apps table's last error, but not as a failing row. The strip matches the Apps table when only that one instance ran in the window.

### Multi-instance apps

Apps with multiple instances show a parent row with a chevron and an instance count badge (e.g., "2 instances"). Click the chevron to expand into individual instance rows. Each instance row shows its own status dot, badge, last error, and action buttons — Start, Stop, and Reload here target just that instance, not the whole app. Click an instance name to open that instance's detail view, where the header's action buttons target the same single instance.

Clicking the app's own name opens its app-wide overview instead: a card per instance with its status, plus anything that spans instances, such as [blocking calls](../core-concepts/blocking-io-detection.md#finding-blocking-calls) from every instance. Click a card to open that instance's detail view.

![An expanded instance row with its own action buttons](../../_static/web_ui_instance_action_buttons.png)

The REST API exposes the per-instance start, stop, and reload endpoints backing these buttons (see [Start, Stop, and Reload](#start-stop-and-reload) below) — a sibling instance keeps running untouched when one instance restarts. With automatic reloads on (set [`dev_mode`](../core-concepts/configuration/index.md#development-and-debugging) or [`allow_reload_in_prod`](../core-concepts/configuration/index.md#development-and-debugging) in `hassette.toml`), a config change to just one instance in `hassette.toml` triggers a selective reload: Hassette restarts only the instance whose config changed, not the whole app. Adding or removing an instance works the same way: Hassette creates the new instance or stops the removed one, and the other instances keep running. See [Passing Configuration](../core-concepts/apps/configuration.md#multiple-instances) for the config side of this behavior.

## Start, Stop, and Reload

Action buttons appear in the **ACTIONS** column and in the App Detail header. Which buttons appear depends on the app's current status:

| Button | Available when | What it does |
|--------|---------------|-------------|
| **Start** | `STOPPED`, `FAILED`, or `DISABLED` | Starts the app's instances that aren't running, on the code Hassette already loaded. See [When Code Edits Take Effect](#when-code-edits-take-effect). |
| **Stop** | `RUNNING` or `DEGRADED` | Shuts the app down gracefully and cancels its scheduled jobs. The app [stays stopped](#how-long-a-stop-lasts) until you start it. |
| **Reload** | `RUNNING` or `DEGRADED` | Stops the app and starts it again, on the code Hassette already loaded. Hassette itself keeps running. See [When Code Edits Take Effect](#when-code-edits-take-effect). |

**Stop** and **Reload** are both available for `DEGRADED` apps, not just `RUNNING` ones — a degraded app still has at least one instance running, so stopping or restarting it is a meaningful recovery action. **Start** is not: nothing about `DEGRADED` implies a fully stopped app.

**Start**, **Stop** and **Reload** skip an instance flagged as [needing a restart](../operating/index.md#instances-that-need-a-restart). Its siblings still start, stop or reload. The action's error message names the flagged instance and says to restart Hassette.

An action finishes before it answers. When it fails on one instance, the error message names that instance with its failure, after a count of the instances it acted on.

Hassette works on one set of changes at a time: a start, a stop, a reload, or everything one saved edit touched. An action that arrives meanwhile waits and then runs, even when the earlier work is on another app. Nothing is rejected for being busy. An app that is slow to start or stop can therefore hold up the next action by its [startup or shutdown timeout](../operating/index.md#startup-and-shutdown-timeouts). The log says when an action is waiting, and names any apps that are starting or stopping.

**Start** and **Reload** act on the named app only, and keep the config as Hassette last loaded it. To load an edit to `hassette.toml`, use [Reload changed](#reload-changed).

These actions call the REST API — `POST /api/apps/{key}/start`, `/stop`, `/reload` for the whole app, or `POST /api/apps/{key}/instances/{instance_name}/start`, `/stop`, `/reload` for a single instance. The CLI exposes the same three actions as `hassette app start|stop|reload`, with `--instance` routing to the per-instance endpoint. See [CLI Commands](../cli/commands.md) for the full command reference.

### How Long a Stop Lasts

An app or instance you stop stays stopped. Saving its code or config doesn't bring it back, and Hassette logs one line saying it skipped the change. The app starts again when:

- you press **Start**, or run `hassette app start` or `hassette app reload` on it
- you turn `enabled` on in its config, with `autostart = true`, and Hassette loads the edit
- Hassette restarts, if the app has `autostart = true`

**Reload changed** and **Reload all** leave it stopped.

To keep an app off across restarts, set `enabled = false` or `autostart = false` in its [`[hassette.apps.<key>]` block](../core-concepts/apps/configuration.md#registering-an-app).

An app with `enabled = false` that you start by hand also keeps running through saved edits, until you stop it or Hassette restarts.

### Reload Changed

**Reload changed** is at the top of the apps page. It loads edits to your apps' code, the helpers they import, and the apps in `hassette.toml`. Only the apps those edits affect restart, and the rest keep running. Use it to deploy, such as after a `git pull`, without restarting Hassette. It starts right away, without asking.

An app is affected when its own file changed, when a file it imports changed, directly or through other files, or when its config changed. See [When Code Edits Take Effect](#when-code-edits-take-effect).

A message then shows how it ended: how many apps were reloaded, started or stopped, and each app that failed with its reason. One broken app doesn't hold back the others.

- **Apps you stopped stay stopped.** They run the new code once you start them.
- **Config edits apply too.** An app you added starts, and one you removed or disabled stops.
- **An invalid `hassette.toml` stops nothing.** The message says what to fix, and every app keeps running as it was. An app entry with no `filename` or `class_name` is the exception: Hassette logs a warning, skips the entry, and stops the app as if you had removed it.
- **You can deploy by switching a link.** Set `apps.directory` to an absolute path that goes through the link, such as `/srv/current/apps`. Point the link at the new release, then use **Reload changed**. The old release can stay on disk. A relative path stays with the release Hassette started in.
- **Some edits still need a Hassette restart:** every setting other than `apps` and `only_apps` ([What a Reload Applies](../core-concepts/configuration/index.md#what-a-reload-applies)), and Python files or packages outside the [apps directory](../core-concepts/configuration/index.md#apps-directory).

**Reload changed apps** in the command palette does the same. From a script, use [`hassette app reload --changed`](../cli/commands.md#hassette-app-reload-changed), or `POST /api/apps/reload` with the body `{"changed_only": true}`.

### Reload All

**Reload all**, next to it, loads the same edits, then restarts every running or failed app, even when nothing changed. It asks first. Use it for what **Reload changed** can't see:

- an app that failed for a reason outside its code, such as a device that was offline
- an edit to a file your app loads in a way [Hassette can't follow](#when-code-edits-take-effect)
- values kept in module variables that you want to reset

Apps you stopped stay stopped, and an invalid `hassette.toml` stops nothing, as above.

**Reload all apps** in the command palette does the same without asking. From a script, use [`hassette app reload --all`](../cli/commands.md#hassette-app-reload-all) or `POST /api/apps/reload`.

### When Code Edits Take Effect

When a file changes, Hassette loads it again along with every file that imports it, directly or through other files. The apps among those restart together, so apps that share a helper always run the same version of it.

**Automatic reloads on** ([`dev_mode`](../core-concepts/configuration/index.md#development-and-debugging) or [`allow_reload_in_prod`](../core-concepts/configuration/index.md#development-and-debugging) in `hassette.toml`): each save restarts the apps it affects. Saving a file without changing its contents restarts nothing, and so does saving one that no app imports.

Saving `hassette.toml` restarts only the instances whose settings changed, on the code already loaded.

**Automatic reloads off:** use [Reload changed](#reload-changed) to load an edit. **Start** and **Reload** use the code already loaded. When the app's file, or one it imports, is newer on disk, the action still succeeds. Its message says that newer code is on disk.

**To see what an edit restarted,** check the log. It names the changed files and the apps that restarted. A changed file that restarted no app gets its own line.

**An import that failed is different.** Hassette never loaded that file, so **Start** and `hassette app reload` read it from disk again. Fixing a syntax error in that file and starting the app is enough. The files that did load keep their old code. A fix in one of those needs **Reload changed**. An app that imported but then failed, for example in `on_initialize`, is already loaded too.

!!! warning "Starting one app can mix old and new code"
    A start or reload can import a file Hassette hasn't loaded yet, such as one whose import failed. That file is read as it is now, while the helpers it uses may be the versions loaded earlier. The app can then fail with an `ImportError` or run against older helpers. The message says that newer code is on disk. Use **Reload changed** to bring the app and its helpers to the same version.

??? warning "Imports Hassette can't follow"
    Hassette reads the `import` statements in your files, including those inside functions. It can't tell that an app uses a file when the app loads it in one of these ways:

    - by name, as in `importlib.import_module("helper")`
    - through a package that some other file filled in, as in `import pkg` and then `pkg.helper.x`, when neither this file nor `pkg/__init__.py` imports `helper`
    - through a module outside the apps directory that imports it
    - through `from pkg import *`, when `pkg/__init__.py` lists `helper` in `__all__` without importing it

    An edit to such a file doesn't restart the app. The app can keep the old code, pick up the new code while running, or raise `AttributeError`. Use an ordinary `import` statement so edits are noticed, or use **Reload all** after editing the file.

??? note "What to expect when Hassette loads an edit"
    - **Module-level code runs again only in the files that are loaded again.** Values kept in their module variables are discarded. An unchanged helper stays loaded and keeps its values. If it holds a list that apps add to when they are imported, an app that restarts adds itself a second time. Do that kind of registration in `on_initialize` and undo it in `on_shutdown`, or use **Reload all** to reset every module.
    - **Threads a module starts at import time aren't cleaned up.** Create them in `on_initialize`.
    - **A broken file fails only the apps that import it.** They show `FAILED`, and the other apps keep running. Hassette tries a failed app again when its file or one it imports changes, appears or is deleted. An import inside a handler or job is tried again on its next run.
    - **An app that leaves work running stays down.** An app with work still running after its stop is flagged as [needing a restart](../operating/index.md#instances-that-need-a-restart), and stays failed until you restart Hassette.
    - **An invalid `hassette.toml` pauses everything.** Hassette logs the error and keeps every app as it was, Python edits included. The save that fixes the file applies them all.
    - **A large change can restart an app twice.** When a `git pull` takes longer than the [file watcher](../core-concepts/configuration/index.md#file-watcher) groups changes for, an app can restart once partway through and once on the finished files.

## Understand App States

The **STATUS** badge on each row reflects the app's current lifecycle state. When more than one applies, the first in this table wins.

| State | Meaning |
|-------|---------|
| `DISABLED` | The app has `enabled = false` in `hassette.toml`. **Start** runs its instances until you stop them or Hassette restarts, but the app's badge still reads `DISABLED` and its row keeps showing **Start**. `hassette app instances <key>` shows whether it is running, and `hassette app stop <key>` stops it. Setting `enabled = true` in config makes the change permanent. |
| `BLOCKED` | Hassette is restricted to a different set of apps via [`hassette run --app <key>`](../core-concepts/apps/index.md#restricting-which-apps-run), so this app is excluded. The block lasts for the life of the process. |
| `DEGRADED` | A multi-instance app has at least one failed instance and at least one that is still running, starting or stopping. The app is partially working — check which instance failed in the [Multi-instance apps](#multi-instance-apps) view above. |
| `FAILED` | The app encountered an unhandled error. Check the **LAST ERROR** column or the App Detail error banner for the traceback. |
| `STARTING` | An instance is starting up (running its `on_initialize`). A multi-instance app shows this while any one instance restarts. |
| `STOPPING` | An instance is shutting down. A multi-instance app shows this while any one instance stops. |
| `RUNNING` | The app is processing events normally. |
| `STOPPED` | The app was stopped from the UI, the CLI, the REST API or Home Assistant, or it has `autostart = false` and has not been started yet. It will not process events until started. Apps with `autostart = false` show a **no autostart** chip in the APP column. |

An individual *instance* row (inside a [multi-instance app](#multi-instance-apps)) carries its own status. `STARTING` and `STOPPING` apps aren't counted in the stats strip above the table, and no filter chip selects them, so they show only under **all**.

![A STOPPED app row with the "no autostart" chip](../../_static/web_ui_no_autostart_chip.png)

A row for an app with `autostart = false`. The app stays `STOPPED` until started on demand, and the **no autostart** chip in the APP column marks why.

A `DEGRADED` app also appears in the [failed apps alert banner](index.md#layout) alongside apps that are fully `FAILED` — a partially working app still needs attention.

![The failed apps alert banner listing a degraded app](../../_static/web_ui_degraded_banner.png)

For the full lifecycle state machine and transition rules, see [Apps lifecycle](../core-concepts/apps/lifecycle.md).

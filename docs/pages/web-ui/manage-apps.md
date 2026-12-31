# Manage Apps

The Apps page lists every app, with its status and what it did last.

The apps page is the landing page of the web UI. Navigating to `/` redirects to `/apps`.

## Check App Health

![Apps page](../../_static/web_ui_apps.png)

The headline says how many apps have problems and names up to five, each with a link to what went wrong. A **Show** button lists the rest. The headline is red when something failed or didn't start, amber when Home Assistant refused a call or some history is missing, and green otherwise. Missing history means some [couldn't be saved](diagnostics.md) in the time range, or couldn't be read, so a failure may not be listed. Under the names, it counts the apps that are running and stopped, and says when Hassette last restarted.

An app has a problem when a run failed or timed out, or a call to Home Assistant was refused, got no answer or was never sent. These count over the time range picked at the top of the screen. An app that failed to start or [needs a restart](../operating/index.md#instances-that-need-a-restart) has a problem in any range. A failure or refused call from an app or instance that has since been stopped doesn't count, but its row still mentions it. An app that [`only_apps` or `--app` leaves out](../core-concepts/apps/index.md#restricting-which-apps-run) counts as stopped, not as a problem. The headline counts those apart.

If Hassette was down for five minutes or more in the time range, a line under the headline says from when to when. Handlers and jobs didn't run during that time. Losing the connection to Home Assistant for that long gets the same line once the connection is back, or after Hassette restarts. Jobs still ran then, but handlers didn't see what changed. If there were several, the line is about the latest. It goes away 24 hours after the outage ended. The **×** hides it sooner, in this browser, on the apps page and every app's page. [Activity on Diagnostics](diagnostics.md) still lists every outage.

### Read the list

The table has one row for every app, stopped ones included:

- **Status** says whether the app is running, or what's wrong with it.
- **Last action** is the app's latest run that made a call or failed, so a quiet timer doesn't push aside the run that did something. It names the action and the entity, using Home Assistant's friendly names. An app whose runs made no calls shows when it last ran. A row with a problem shows the problem here instead. A stopped app shows only what went wrong earlier in the time range, if anything did.
- **When** is the time that run started, or the time of the problem. A last action shows whatever the time range is.

Two dropdowns change the list:

- **Status** lists only the apps with problems, the running ones or the stopped ones.
- **Sort** orders the list by name, or by status with problems first.

Runs are kept for [30 days](../core-concepts/database.md#how-retention-works) by default. A running app whose last run is older than that shows **No runs**, or **No runs found** when some history is missing.

The search box matches app and instance names, and what their last runs did: the handler, the action, the entity and the error.

It also answers "which app did that?" when you know what changed but not which app changed it. Type part of an entity's name or id, and the calls made to matching entities are listed under the apps, newest first. These follow the time range. To see one entity's calls alone, pick it in [Jump to](index.md#layout).

### Drill into an app

Picking a row opens the app's page with the run it describes open. A row for a run that failed in the time range opens the app with the handler or job picked instead. [Debug a Failing Handler](debug-handler.md#reading-an-apps-page) covers what the page shows.

The top of the page names the app and says since when it has been running. The **Logs**, **Code** and **Config** tabs sit beside **Activity**.

### Multi-instance apps

On the Apps page, an app with several instances has a row that counts how many are running, and a row under it for each instance. With a status picked, only the instances with that status are listed.

The app has one page, which covers all instances together: one row per handler, and each run names its instance. When only one instance has a failure or refused call in a row, the row says which.

The top of the page says how many instances are running and what each other one is doing. With **All** picked in the **Instance** dropdown, each button says how many instances it covers, and **Start** names the instance it would start, or counts them. **Reload** leaves a stopped instance [stopped](#how-long-a-stop-lasts), and counts or names only the instances it will reload. When the action fails on some instances, the message lists each one with its reason, then the ones that succeeded.

Picking an instance in the dropdown narrows the page to it, and the header's buttons then act on that instance alone.

The REST API exposes per-instance start, stop, and reload endpoints (see [Start, Stop, and Reload](#start-stop-and-reload) below) — a sibling instance keeps running untouched when one instance restarts. With automatic reloads on (set [`dev_mode`](../core-concepts/configuration/index.md#development-and-debugging) or [`allow_reload_in_prod`](../core-concepts/configuration/index.md#development-and-debugging) in `hassette.toml`), a config change to just one instance in `hassette.toml` triggers a selective reload: Hassette restarts only the instance whose config changed, not the whole app. Adding or removing an instance works the same way: Hassette creates the new instance or stops the removed one, and the other instances keep running. See [Passing Configuration](../core-concepts/apps/configuration.md#multiple-instances) for the config side of this behavior.

## Start, Stop, and Reload

Action buttons appear at the top of an app's page. Which buttons appear depends on the app's current status:

| Button | Available when | What it does |
|--------|---------------|-------------|
| **Start** | `STOPPED`, `FAILED`, or `DISABLED` | Starts the app's instances that aren't running, on the code Hassette already loaded. See [When Code Edits Take Effect](#when-code-edits-take-effect). |
| **Stop** | `RUNNING` or `DEGRADED` | Shuts the app down gracefully and cancels its scheduled jobs. The app [stays stopped](#how-long-a-stop-lasts) until you start it. |
| **Reload** | `RUNNING` or `DEGRADED` | Stops the app and starts it again, on the code Hassette already loaded. A stopped instance [stays stopped](#how-long-a-stop-lasts), and a failed one is tried again. Hassette itself keeps running. See [When Code Edits Take Effect](#when-code-edits-take-effect). |

With several instances and **All** picked, **Start** is also offered while some run and others don't.

**Stop** and **Reload** are both available for `DEGRADED` apps, not just `RUNNING` ones — a degraded app still has at least one instance that is running, starting or stopping, so stopping or restarting it is a meaningful recovery action. A single-instance app is never `DEGRADED`, so it offers **Start** only when nothing is running.

**Start**, **Stop** and **Reload** skip an instance flagged as [needing a restart](../operating/index.md#instances-that-need-a-restart). Its siblings still start, stop or reload. The action's error message names the flagged instance and says to restart Hassette.

An action finishes before it answers. When it fails on one instance, the error message names that instance with its failure, after a count of the instances it acted on.

Hassette works on one set of changes at a time: a start, a stop, a reload, or everything one saved edit touched. An action that arrives meanwhile waits and then runs, even when the earlier work is on another app. Nothing is rejected for being busy. An app that is slow to start or stop can therefore hold up the next action by its [startup or shutdown timeout](../operating/index.md#startup-and-shutdown-timeouts). The log says when an action is waiting, and names any apps that are starting or stopping.

**Start** and **Reload** act on the named app only, and keep the config as Hassette last loaded it. To load an edit to `hassette.toml`, use [Reload changed](#reload-changed). While a TOML file has an edit Hassette hasn't read, their message says so.

**Capture debug logs**, beside them, turns on `DEBUG` logging for the app, or for the picked instance, until you turn it off or Hassette restarts. Disabling or removing the app or instance in the config also ends it. When only some instances are capturing, the button turns it on for the rest and names the ones already on.

These actions call the REST API — `POST /api/apps/{key}/start`, `/stop`, `/reload` for the whole app, or `POST /api/apps/{key}/instances/{instance_name}/start`, `/stop`, `/reload` for a single instance. The CLI exposes the same three actions as `hassette app start|stop|reload`, with `--instance` routing to the per-instance endpoint. See [CLI Commands](../cli/commands.md) for the full command reference.

### How Long a Stop Lasts

An app or instance you stop stays stopped. Saving its code or config doesn't bring it back, and Hassette logs one line saying it skipped the change. The app starts again when:

- you press **Start**, or run `hassette app start`, on the app or the instance
- you turn `enabled` on in its config, with `autostart = true`, and Hassette loads the edit
- Hassette restarts, if the app has `autostart = true`

No reload brings it back: not **Reload**, **Reload changed**, **Reload all**, their CLI and API forms, or an [automatic reload](#when-code-edits-take-effect). **Reload** also leaves alone an instance that never ran, such as one in an app with `autostart = false`, and says to start it instead. It does try a failed instance again, unless stopping it by hand is what failed. A **Reload** handled together with an edit that sets `enabled = false` stops the app.

A new instance added to an app you stopped as a whole stays stopped too. When you stopped instances one at a time, a new or renamed instance has no stop of its own, so it starts as its config says. Removing a stopped instance from the config forgets its stop.

To keep an app off across restarts, set `enabled = false` or `autostart = false` in its [`[hassette.apps.<key>]` block](../core-concepts/apps/configuration.md#registering-an-app).

An app with `enabled = false` that you start by hand also keeps running through saved edits, until you stop it or Hassette restarts.

### Reload Changed

**Reload changed** is at the top of the apps page, or beside the [files with edits that aren't in use](#edits-that-arent-in-use) while any are listed. It loads edits to your apps' code, the helpers they import, and the apps in `hassette.toml`. Only the apps those edits affect restart, and the rest keep running. Use it to deploy, such as after a `git pull`, without restarting Hassette. It starts right away, without asking.

An app is affected when its own file changed, when a file it imports changed, directly or through other files, or when its config changed. A value in a [`.env` file](../core-concepts/configuration/index.md) counts as config when one of the fields its `AppConfig` declares reads it. See [When Code Edits Take Effect](#when-code-edits-take-effect).

A message then shows how it ended: how many apps were reloaded, started or stopped, and each app that failed with its reason. One broken app doesn't hold back the others. It also says which settings now [need a Hassette restart](../core-concepts/configuration/index.md#what-a-reload-applies).

- **Apps you stopped stay stopped.** They run the new code once you start them.
- **Config edits apply too.** An app you added starts, and one you removed or disabled stops.
- **An invalid `hassette.toml` stops nothing.** The message says what to fix, and every app keeps running as it was. An app entry with no `filename` or `class_name` is the exception: Hassette logs a warning, skips the entry, and stops the app as if you had removed it.
- **You can deploy by switching a link.** Set `apps.directory` to an absolute path that goes through the link, such as `/srv/current/apps`. Point the link at the new release, then use **Reload changed**. The old release can stay on disk. A relative path that Hassette finds through its working directory stays with the release Hassette started in.
- **Some edits still need a Hassette restart:** every setting other than `apps` and `only_apps` ([What a Reload Applies](../core-concepts/configuration/index.md#what-a-reload-applies)), and Python files or packages outside the [apps directory](../core-concepts/configuration/index.md#apps-directory).

**Reload changed apps** in [Jump to](index.md#layout) does the same. From a script, use [`hassette app reload --changed`](../cli/commands.md#hassette-app-reload-changed), or `POST /api/apps/reload` with the body `{"changed_only": true}`.

### Reload All

**Reload all**, at the top of the apps page, loads the same edits, then restarts every running or failed app, even when nothing changed. It asks first. Use it for what **Reload changed** can't see:

- an app that failed for a reason outside its code, such as a device that was offline
- an edit to a file your app loads in a way [Hassette can't follow](#when-code-edits-take-effect)
- values kept in module variables that you want to reset

Apps you stopped stay stopped, and an invalid `hassette.toml` stops nothing, as above.

**Reload all apps** in [Jump to](index.md#layout) does the same, and asks first too. From a script, use [`hassette app reload --all`](../cli/commands.md#hassette-app-reload-all) or `POST /api/apps/reload`.

### When Code Edits Take Effect

When a file changes, Hassette loads it again along with every file that imports it, directly or through other files. The apps among those restart together, so apps that share a helper always run the same version of it.

**Automatic reloads on** ([`dev_mode`](../core-concepts/configuration/index.md#development-and-debugging) or [`allow_reload_in_prod`](../core-concepts/configuration/index.md#development-and-debugging) in `hassette.toml`): each save restarts the apps it affects. Saving a file without changing its contents restarts nothing, and so does saving one that no app imports.

Saving `hassette.toml` restarts only the instances whose settings changed, on the code already loaded.

**Automatic reloads off:** use [Reload changed](#reload-changed) to load an edit. Until you do, the apps page, each app's page and **Config** [list the files with edits that aren't in use](#edits-that-arent-in-use). **Start** and **Reload** use the code already loaded. When the app's file, or one it imports, is newer on disk, the action still succeeds. Its message says that newer code is on disk.

#### Edits That Aren't in Use {#edits-that-arent-in-use}

The apps page, each app's page and **Config** name the files you saved since Hassette loaded them, with a **Reload changed** button. On the apps page, it takes the place of the one at the top. Python files under your [apps directory](../core-concepts/configuration/index.md#apps-directory) are compared by content, so a save that changes nothing isn't listed. Config and `.env` files are compared by save time.

!!! warning "Switching a link that `apps.directory` goes through isn't noticed"
    No file is listed, and apps keep running the old code. Use **Reload changed** after switching one.

The list covers every app, because Hassette can't tell which app a config edit is for until it reads the file. It includes a Python file that no app imports, until the next **Reload changed**. The pages check when you open them or come back to the browser tab.

[`hassette status`](../cli/commands.md#hassette-status) lists the files too. While a [rejected config](../core-concepts/configuration/index.md#rejected-reload) keeps every edit from loading, the pages show that instead. From a script, read `unread_files` on `GET /api/health`.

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

An app's detail view shows its current lifecycle state. When more than one applies, the first in this table wins.

| State | Meaning |
|-------|---------|
| `DISABLED` | The app has `enabled = false` in `hassette.toml` and none of its instances is running or failed. **Start** runs them until you stop them or Hassette restarts. The app then shows what it is doing, such as `RUNNING` or `FAILED`. Setting `enabled = true` in config makes the change permanent. |
| `BLOCKED` | Hassette is restricted to a different set of apps, so this app is excluded. Either [`hassette run --app <key>`](../core-concepts/apps/index.md#restricting-which-apps-run) names them, which lasts for the life of the process, or `only_apps` in `hassette.toml` does, until a config reload picks up an edit to it. |
| `DEGRADED` | A multi-instance app has at least one failed instance and at least one that is still running, starting or stopping. The app is partially working — check which instance failed on the [app's page](#multi-instance-apps). |
| `FAILED` | The app encountered an unhandled error. The headline on the app's page shows the error, with **Show traceback** under it. |
| `STARTING` | An instance is starting up (running its `on_initialize`). A multi-instance app shows this while any one instance restarts. |
| `STOPPING` | An instance is shutting down. A multi-instance app shows this while any one instance stops. |
| `RUNNING` | The app is processing events normally. |
| `STOPPED` | The app was stopped from the UI, the CLI, the REST API or Home Assistant, or it has `autostart = false` and has not been started yet. It will not process events until started. |

An instance of a [multi-instance app](#multi-instance-apps) carries its own status.

A `DEGRADED` app counts as having problems just as a `FAILED` one does, since it's only partly working. The Apps page's headline names both.

For the full lifecycle state machine and transition rules, see [Apps lifecycle](../core-concepts/apps/lifecycle.md).

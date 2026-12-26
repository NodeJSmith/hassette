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
| **Start** | `STOPPED`, `FAILED`, or `DISABLED` | Initializes the app and begins processing events. Doesn't pick up code edits; see [What Reload Re-imports](#what-reload-re-imports). |
| **Stop** | `RUNNING` or `DEGRADED` | Shuts the app down gracefully and cancels its scheduled jobs. The app stops receiving events until started again. |
| **Reload** | `RUNNING` or `DEGRADED` | Stops the app and starts it again without restarting the Hassette process. Re-imports the app's own module file first if it changed or its last import failed. See [What Reload Re-imports](#what-reload-re-imports). |

**Stop** and **Reload** are both available for `DEGRADED` apps, not just `RUNNING` ones — a degraded app still has at least one instance running, so shutting it down or picking up new code is a meaningful recovery action. **Start** is not: nothing about `DEGRADED` implies a fully stopped app.

**Start**, **Stop** and **Reload** skip an instance flagged as [needing a restart](../operating/index.md#instances-that-need-a-restart). Its siblings still start, stop or reload. The action's error message names the flagged instance and says to restart Hassette.

An action finishes before it answers. When it fails on one instance, the error message names that instance with its failure, after a count of the instances it acted on.

**Reload** picks up changes to the app's own module file only. It keeps the app's config as Hassette last loaded it, so an edit to `hassette.toml` needs a Hassette restart. With automatic reloads on (set [`dev_mode`](../core-concepts/configuration/index.md#development-and-debugging) or [`allow_reload_in_prod`](../core-concepts/configuration/index.md#development-and-debugging) in `hassette.toml`), Hassette reloads the config and the affected apps on its own when you save. Reloading one app does not affect other running apps.

These actions call the REST API — `POST /api/apps/{key}/start`, `/stop`, `/reload` for the whole app, or `POST /api/apps/{key}/instances/{instance_name}/start`, `/stop`, `/reload` for a single instance. The CLI exposes the same three actions as `hassette app start|stop|reload`, with `--instance` routing to the per-instance endpoint. See [CLI Commands](../cli/commands.md) for the full command reference.

### What Reload Re-imports

What a reload picks up depends on what triggered it:

- **The Reload button, `hassette app reload`, the Home Assistant reload button, or saving the app's own file** (with automatic reloads on): Hassette re-imports the app's own module file. Every module that file imports, such as a sibling module in a package-style app or a shared helper, keeps its previously imported code.

    Hassette re-imports the file only when its contents changed since the last successful import, or when that import failed. Reloading an unchanged file restarts the app on the code already loaded, so the file's top-level code doesn't run again. Two apps defined in one file share one import, so reloading both after an edit runs the file once.

    **Start** never re-imports a file Hassette has already tried to load, so it doesn't pick up a fix. `hassette app reload <key>` re-imports the fixed file and starts a `FAILED` or `STOPPED` app. It works even though the UI shows no **Reload** button for those states. With automatic reloads on, saving the file does the same, unless the app has `autostart = false`.

    Reloading a single instance (the instance's Reload button, or `hassette app reload --instance`) while sibling instances run restarts it on the siblings' code. Every instance of an app runs the same code. Reload the whole app to pick up an edit.

    A re-import replaces the module with a new copy. Another app module that imported it whole (`import apps.helpers as helpers`) keeps calling the old copy until that app reloads too. Names imported with `from apps.helpers import notify` keep the old code either way.
- **Saving a change to the app's `app_config` in `hassette.toml`**: Hassette restarts the affected instances, usually only the ones whose config changed, with the code it already has loaded. Nothing is re-imported.
- **Saving any other Python file**, such as a sibling module or a shared helper: no reload happens.

!!! warning "Edits outside the app's own file need a Hassette restart"
    Take an app at `garage_proximity/app.py` that imports `garage_proximity/models.py`. A reload never re-reads `models.py`, which causes two failures:

    - **The reload fails.** Add `NewThing` to `models.py` and `from .models import NewThing` to `app.py`, then reload. The import raises `ImportError: cannot import name 'NewThing'`. Hassette stopped the app before re-importing, so the app stays stopped with status `FAILED`. The `ImportError` appears in the log and as the app's last error.
    - **The reload succeeds with old code.** Change only how something in `models.py` behaves, then reload. The reload reports no error, and the app keeps running the old `models.py` code.

    Restart the Hassette process or container whenever anything other than the app's own file changed. With Docker Compose, run `docker compose restart hassette`.

## Understand App States

The **STATUS** badge on each row reflects the app's current lifecycle state. When more than one applies, the first in this table wins.

| State | Meaning |
|-------|---------|
| `DISABLED` | The app has `enabled = false` in `hassette.toml`. **Start** runs its instances for this session, but the app's badge still reads `DISABLED`. Setting `enabled = true` in config makes the change permanent. |
| `BLOCKED` | Hassette is restricted to a different set of apps via [`hassette run --app <key>`](../core-concepts/apps/index.md#restricting-which-apps-run), so this app is excluded. The block lasts for the life of the process. |
| `DEGRADED` | A multi-instance app has at least one failed instance and at least one that is still running, starting or stopping. The app is partially working — check which instance failed in the [Multi-instance apps](#multi-instance-apps) view above. |
| `FAILED` | The app encountered an unhandled error. Check the **LAST ERROR** column or the App Detail error banner for the traceback. |
| `STARTING` | An instance is starting up (running its `on_initialize`). A multi-instance app shows this while any one instance restarts. |
| `STOPPING` | An instance is shutting down. A multi-instance app shows this while any one instance stops. |
| `RUNNING` | The app is processing events normally. |
| `STOPPED` | The app was stopped via the UI or REST API, or it has `autostart = false` and has not been started yet. It will not process events until started. Apps with `autostart = false` show a **no autostart** chip in the APP column. |

An individual *instance* row (inside a [multi-instance app](#multi-instance-apps)) carries its own status. `STARTING` and `STOPPING` apps aren't counted in the stats strip above the table, and no filter chip selects them, so they show only under **all**.

![A STOPPED app row with the "no autostart" chip](../../_static/web_ui_no_autostart_chip.png)

A row for an app with `autostart = false`. The app stays `STOPPED` until started on demand, and the **no autostart** chip in the APP column marks why.

A `DEGRADED` app also appears in the [failed apps alert banner](index.md#layout) alongside apps that are fully `FAILED` — a partially working app still needs attention.

![The failed apps alert banner listing a degraded app](../../_static/web_ui_degraded_banner.png)

For the full lifecycle state machine and transition rules, see [Apps lifecycle](../core-concepts/apps/lifecycle.md).

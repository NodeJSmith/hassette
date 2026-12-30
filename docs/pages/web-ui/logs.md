# Read and Filter Logs

The Logs page lists the log lines from every app and from Hassette, newest first. Each line shows its time, its app, and the whole message.

![Logs page](../../_static/web_ui_logs.png)

The headline counts the errors in the selected time range, or the warnings when there are no errors. It says where the latest one came from. Its **Show errors** or **Show warnings** link filters the list to them.

## Filter and Sort

| Control | What it does |
|---|---|
| **App** | Lists one app's lines. **Hassette** lists the lines Hassette wrote. |
| **Handler** | Lists the lines from one handler or scheduled job, by method name. |
| **Level** | Lists any mix of Error, Warning, Info, and Debug. Error includes `CRITICAL`. |
| **Sort** | Orders by newest, oldest, level with the worst first, or app. With one app picked, **App** becomes **Handler**. |
| **Search** | Matches the message, call stack, traceback, function, logger name, file name, app key, and handler or job name. |

Each **App**, **Handler**, and **Level** option shows how many lines it would list. The filters and the sort are kept in the address, so a filtered view can be bookmarked.

Hassette stores a custom level as the nearest standard level below it, or as `DEBUG` if it falls below `DEBUG`. A `SUCCESS` line at level 25 appears as Info, and a `TRACE` line at level 5 appears as Debug. Custom-level lines stored by an earlier version all appear as Info, whatever their number.

## Lines Not Listed

The default list leaves out every debug line and Hassette's own info lines. Hassette's warnings and errors are listed with everyone else's.

A **Not listed** line above the list counts what was left out. Each count is a link that lists those lines. Picking the **Info** or **Debug** level, picking a handler or **Hassette**, or searching also lists the ones that match.

## Open a Line

Picking a line opens it in place. An opened line shows:

- the call stack, for a line logged with one, such as by `stack_info=True`
- the traceback, when the line recorded one
- the handler or scheduled job that was running, or outside a run the function that wrote it
- the file name and line number, such as `stair_lights.py:44`, and the logger name
- **Open this run**, for a line written by a handler or job
- **Logs around this time**, unless the line is already marked in that view
- **Copy**, which copies the line with its call stack and traceback

![A log line opened to show its traceback](../../_static/web_ui_detail_log_line.png)

A line stored by an earlier version has no file name, so it shows the logger name with the line number.

!!! note
    **Copy** needs a secure page. Browsers block the clipboard on plain HTTP from another machine.

## New Lines

New lines appear as they are logged. They wait behind a **Show new lines** link when:

- a line is open
- a second page is loaded
- the list is longer than one page and isn't sorted by newest; the link then switches the sort back to newest

A long range loads in pages. Scrolling near the end of the list loads the next one.

## Logs Around a Time

**Logs around this time** shows every app's lines for five minutes either side of a moment. Debug lines and Hassette's info lines are included. The lines from the run that was followed there are marked in blue.

A link at each end of the list adds five more minutes. No time range is selected in this view. Picking one returns to the latest logs.

The address names the moment, so it can be shared:

| Address | Shows |
|---|---|
| `/logs?at=<seconds since 1970>` | the lines around that time |
| `/logs?execution_id=<id>` | the lines around one handler or job run, with its own lines marked |

The full execution ID is needed. The console output and the `hassette listener <id>` and `hassette job <id>` tables shorten it. Add `--json` to either command for the full value.

## One App's Logs

The **logs** tab on an app's page is the same list for that app, without the **App** dropdown. Its headline counts only that app and names the handler the latest problem came from.

## Related pages

- [Web UI overview](index.md): layout, navigation, and how to enable the UI
- [Debug a Failing Handler](debug-handler.md): execution history with each run's logs
- [Database and Telemetry](../core-concepts/database-telemetry.md): how log entries are persisted and retained

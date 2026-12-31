# Execution Detail

A run of a handler or scheduled job opens in place, in the **Activity** list on its app's page. It shows what set the run off, what the run logged, and the calls it made to Home Assistant.

![An opened run](../../_static/web_ui_execution_detail.png)

## Open a Run

Click a row in Activity. Click it again to close it. When a handler or job failed, or Home Assistant refused one of its calls, in the selected time range, the latest such run is already open. A failure comes first. A refused call made outside any run, such as in `on_initialize`, has no run to open. That run stays open while you read it, even when something else fails.

### Step Through Repeated Failures

When the same failure repeats, Activity lists it once, with how many times it happened and when it first did. The row opens on the latest failure. **First**, **Previous**, **Next** and **Latest** move through the rest, each with its own trigger, logs and calls. If it fails again while a run is open, the count goes up and the open run stays. **Latest** goes to the newest and then follows each new one.

Runs of the same handler for the same reason and with the same result, seconds apart, share a row in the same way, marked with a count such as **×2**.

## What an Opened Run Shows

**Trigger** says what set the run off: a state change with its old and new values, an attribute that changed, a button press, an event, a schedule, or a start by hand.

**Logs** lists the lines the app wrote during the run, plus Hassette's warnings and errors, with any traceback. A run that raised an error without logging anything still shows its traceback. A run that timed out has no traceback, so it shows the error message. **Logs around this time** opens the [Logs page](logs.md) at that moment.

**Calls to Home Assistant** lists each call: the service or event, the entities it acted on, and how Home Assistant answered. Refused calls come first, with Home Assistant's reason. A call that was accepted shows how long the answer took. Home Assistant accepting a call doesn't prove that anything changed.

## Events That Did Not Pass a Filter

An event that matched a handler but was stopped by one of its filters gets a row of its own, such as "`light_the_stairs` did not pass filter". Opening it shows the event and the filter that stopped it. When several were stopped for the same reason in the same clock hour, one row covers all of them and shows the last.

Hassette stores these about 30 seconds after they happen.

## Link to a Run

The URL `/apps/{appKey}/handlers/{kind}/{id}/exec/{executionId}`, where `kind` is `listener` or `job`, opens the app's page with that run open. The run is listed even when it's older than the time range, or is a routine run that Activity would otherwise only count.

A run opens at its own address, ready to copy from the browser, when you pick **Open this run** on one of its [log lines](logs.md#open-a-line). On the [Apps page](manage-apps.md#read-the-list), so does picking a row that shows an app's last action, or a call that a search found. A row for a run that failed in the time range opens the app with that handler picked instead, so use one of the run's log lines there. Opening a row in Activity doesn't change the address.

Runs are kept for [30 days](../core-concepts/database.md#how-retention-works) by default. After that, the page says the run is no longer recorded.

## Related Pages

- [Debug a Failing Handler](debug-handler.md): finding the run that went wrong
- [Logs](logs.md): every log line, with search and filters
- [Web UI overview](index.md): navigation, layout, and top bar controls

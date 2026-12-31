# Check Framework Health

The Diagnostics page (**Diagnostics** in the sidebar) answers one question: is Hassette itself working, and was it working when something went wrong? Apps that failed to start are on the [Apps page](manage-apps.md), not here.

![Diagnostics page](../../_static/web_ui_diagnostics.png)

Under the page's name is the Hassette version and when this run started. Two tabs follow: **Overview** says what's wrong and what happened, and **Details** holds the counts behind it.

## Overview

The headline says that Hassette is working normally, or names the problem and what it means for your apps. Red is for a part that isn't working now, such as a missing Home Assistant connection, a failed service, or a database that can't be read. Amber is for a part that isn't ready yet (apps waiting while Hassette reads Home Assistant's states, for example), for history that can't be loaded, and for history that was lost, such as runs that weren't saved in the selected time range. It's also amber when Hassette was down, or had lost Home Assistant, for five minutes or longer in that range, and says from when to when. That lasts until 24 hours after the outage ended. Activity keeps listing it.

Parts with a problem come right under the headline, broken ones first, and the first is already open. An open part shows any error and the services in it.

| Part | What it does |
|------|--------------|
| Home Assistant | Keeps the connection to Home Assistant, and the entity states |
| Events and handlers | Passes events to the handlers that match, and runs them |
| Scheduler | Starts jobs when they're due |
| App loading | Starts apps, and reloads them when a file changes |
| History | Saves runs, calls and restarts |
| Logs | Saves log lines |
| Integration | Shows the entities your apps create in Home Assistant |
| Web UI and API | Serves this site and the command line |

**Activity** lists restarts, lost Home Assistant connections, services that failed, records that weren't saved, and freezes of a second or longer, newest first. Restarts, lost connections, freezes and services that recovered say how long they lasted, when that's known. Open one to see what your apps missed. Its **Logs around this time** link opens the [Logs page](logs.md#logs-around-a-time) at that moment.

The page reads each part's status from the running process, so it still loads when the database is what failed. Activity and the counts come from the database, and say so when they can't be read.

## Details

Details lists everything Hassette lost or failed to do in the selected time range, under the same parts, including counts at zero. A count above zero is amber, and an amber dot on the **Details** tab says there is at least one. Each row says what its count means for you. Open one with a count above zero to see the reasons and each time it happened.

![The Details tab](../../_static/web_ui_diagnostics_details.png)

A freeze is one slow piece of code holding up everything else for a moment. Events and jobs wait until it finishes, then run as normal, so a freeze is never amber. Open **Freezes** under Events and handlers to see the newest 500, the app that caused each when Hassette knows, and its stack. See [blocking-call detection](../core-concepts/blocking-io-detection.md) for how freezes are found.

## Related pages

- [Web UI Overview](index.md): layout, navigation, and alert banners
- [Configure Health Checks](health-endpoints.md): the REST endpoints for monitoring Hassette

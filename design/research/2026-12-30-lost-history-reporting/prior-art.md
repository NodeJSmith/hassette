---
topic: "Saying that history is incomplete"
date: 2026-12-30
status: Draft
---

# Prior Art: Saying that history is incomplete

## The Problem

A history view with missing records looks the same as a quiet period, so a reader concludes that nothing happened.

## How We Do It Today

`PipelineCounters` counts losses into 5-minute slices, saved to `counter_slices` every 30 seconds. Diagnostics reads the saved slices for the picked range. The timeline's `live_losses`, the banner and the sidebar read process memory since start. Deletion by the size limit leaves only a log line.

## Patterns Found

### 1. Log it (or count it in memory) and leave the history view alone

- **Used by:** Home Assistant, NetDaemon, auditd, Loki.
- **How it works:**
  - HA recorder: when the queue hits its limit and free memory is low, it logs one ERROR ("The recorder will stop recording events") and removes its listeners. Nothing is counted. The path I read creates no notification or repair issue.
  - `recorder/info` returns `recording` and `backlog`, but I found no frontend read of `recording` in `panels/`, `data/`, `layouts/` or `state/`.
  - HA writes `closed_incorrect=True` on a recorder run that did not end cleanly, and I found no reader of it in recorder, history or logbook.
  - The History and Logbook empty states say "No history for the current selection. Try changing the targets, filters, or time range." and "No activity for the current selection...", so "nothing happened" and "no record" look the same.
  - NetDaemon: a bounded channel of 1024. A failed `TryWrite` logs "EventQueue exceeds max Capacity... Events are being dropped."
  - auditd: a kernel counter `audit_lost` (in memory, read with `auditctl -s`) plus a rate-limited `pr_warn`.
  - Loki: `loki_discarded_samples_total{reason}` metrics. The docs tell operators to alert on them.
- **Strengths:** almost no code, and it cannot contradict itself because only one place reports it.
- **Weaknesses:** users find the gap weeks later. Community requests ask for a warning or health sensor.
- **One exception in HA:** if the queue overflows during a backup, HA raises a repair issue carrying the start time (`async_create_backup_failure_issue`). It is about the backup being untrustworthy, not about history.
- **Example:** HA `components/recorder/core.py` (`_async_check_queue`); https://community.home-assistant.io/t/warning-when-recorder-queue-becomes-high/518689 (title and snippet only).
- **Read:** HA `components/recorder/{core.py,util.py,basic_websocket_api.py}`; HAF `panels/history/ha-panel-history.ts`, `translations/en.json`; NetDaemon `src/HassModel/NetDaemon.HassModel/Internal/QueuedObservable.cs`; Linux `kernel/audit.c` (`audit_log_lost`); Loki: secondary, search text of https://grafana.com/docs/loki/latest/operations/request-validation-rate-limits/

### 2. Write the loss into the history itself, at the point it happened

- **Used by:** systemd-journald.
- **How it works:** rate limiting counts suppressed messages per unit and priority in memory. The count is returned only when that unit logs again after the interval, and is then written as an ordinary journal entry: `Suppressed %i messages from %s` with field `N_DROPPED=`. Kernel sequence-number jumps become `Missed %llu kernel messages`. Any viewer of that time range sees it in place, and no separate read path exists.
- **Strengths:** saved, time-tied and machine-readable with no schema and no merge. The pending count is one integer.
- **Weaknesses (from code):**
  - A unit that goes quiet never triggers its summary.
  - Expired rate-limit groups can be freed when another unit creates a new group, discarding the count.
  - The entry is stamped when written, not when the drops happened.
  - If the journal cannot be written, the marker goes down with it (inference).
- **Example:** SD `src/journal/journald-manager.c` near line 1300.
- **Read:** SD `src/journal/{journald-rate-limit.c,journald-manager.c,journald-kmsg.c}`, `man/journald.conf.xml`.

### 3. Count at the producer, report later, store as time series, overlay on the chart

- **Used by:** Sentry.
- **How it works:**
  - The SDK keeps `(category, reason) -> count` in memory (`record_lost_event`) and sends it as a `client_report`, piggybacked on a later envelope (30 s throttle) or sent on its own (60 s) and at flush.
  - The server stores these as `client_discard` outcomes. The organization Stats page charts them as "Client Discard".
  - Newer work overlays them on the data charts for the selected date range: per-bucket `dropped` and `accepted` annotations, a band, and a drawer. It is behind feature flags (`organizations:explore-data-fidelity-annotations`, `dashboards-data-fidelity-annotations`).
  - Wording: "Dropped Spans", with a share percentage. Empty state: "Nothing was dropped or filtered in this time range." That is an explicit statement distinct from "no data".
  - User-configured drops are tagged intentional and excluded from the warning. Buckets under 0.1% are not highlighted.
  - Loss counts ignore search and environment filters, and the UI says so: "Dropped spans ignore filters".
- **Strengths:** tied to the viewed range, explains why, and states the limits of its own numbers.
- **Weaknesses:**
  - Heavy machinery.
  - The report carries the send time, not the loss time.
  - Pending counts die with the process. A failed send records the report item itself as one lost "internal" item and the counts inside it are not re-added (inference from `_handle_request_error` and `data_category`).
  - If the outcomes query fails, the dropped-events endpoint captures the exception and returns empty lists with status 200. From the response, a failure looks like "no drops".
  - Sentry also suppresses a count known to be misreported by old JS SDKs.
- **Example:** SE `src/sentry/api/helpers/data_annotations.py`.
- **Read:** SP `transport.py`, `envelope.py`; SE that file, `src/sentry/api/endpoints/organization_events_dropped.py`, `static/app/components/droppedData/`, feature flags in `src/sentry/features/temporary.py`.

### 4. A live indicator on the affected object, not a stored history

- **Used by:** Jaeger UI, Node-RED, Wireshark, tcpdump.
- **How it works:**
  - Jaeger derives incompleteness from the data: orphan spans produce an "Incomplete" tag, "This trace may be incomplete: N spans have missing parent spans.", with a note that reloading may help. Nothing is counted at drop time, and a trace missing only leaf spans is not detectable (inference).
  - Node-RED's debug sidebar shows "N messages dropped" only while paused. The count is browser memory. The 100-message scrollback cap trims silently.
  - tcpdump prints "packets dropped by kernel" at the end of a run, 0 if the OS does not report it. Wireshark shows "Dropped: N (x%)" in the status bar only when `drops_known`. The pcapng format has `isb_ifdrop`, so the count can be saved with the capture, as a total since capture start and not per range.
- **Strengths:** cheap, and shown where the data is read. `drops_known` separates "zero" from "unknown".
- **Weaknesses:** not queryable by time. Gone on reload or restart unless saved with the file.
- **Example:** https://github.com/jaegertracing/jaeger-ui/blob/ba9177f1/packages/jaeger-ui/src/model/trace-display-helpers.ts
- **Read:** that file and `TracePageHeader.tsx`; Node-RED `packages/node_modules/@node-red/nodes/core/common/lib/debug/debug-utils.js` and the en-US locale; Wireshark `ui/qt/main_status_bar.cpp`; tcpdump https://www.tcpdump.org/manpages/tcpdump.1.html ; https://github.com/IETF-OPSAWG-WG/draft-ietf-opsawg-pcap/blob/master/draft-ietf-opsawg-pcapng.md

### 5. Delete under a limit and say nothing on the view

- **Used by:** journald vacuuming, HA purge, HA traces.
- **How it works:**
  - journald deletes the oldest archived files over size, count or age limits. It logs "Deleted archived journal ..." at debug level, or info when verbose.
  - HA recorder purge logs at debug only. HA system health shows `oldest_recorder_run`, the nearest thing to a retention boundary, on a separate page.
  - HA keeps 5 traces per outcome bucket by default and evicts the oldest. A link to an evicted one says "Chosen trace is no longer available".
- **Strengths:** retention is a configured choice and is documented, so it is not treated as loss.
- **Weaknesses:** an empty old range is ambiguous.
- **Example:** SD `src/libsystemd/sd-journal/journal-vacuum.c`.
- **Read:** that file; HA `components/recorder/{purge.py,system_health/__init__.py}`, `components/trace/const.py`, `util/limited_size_dict.py`; HAF `panels/config/automation/ha-automation-trace.ts`.

## Related: gaps versus zero

- Netdata stores an explicit empty point when a collection is missed, so charts show a gap rather than 0 (`src/database/engine/rrdengineapi.c`, `SN_EMPTY_SLOT`; https://learn.netdata.cloud/docs/developer-and-contributor-corner/database-engine).
- Grafana keeps nulls as gaps and lets the panel author choose whether to connect them (search text of https://grafana.com/docs/grafana/latest/panels-visualizations/visualizations/time-series/).
- Both rest on periodic sampling, where absence is meaningful. An event log like Hassette's has no expected cadence, so this does not transfer (inference).
- OTLP puts `dropped_attributes_count` and `dropped_events_count` on the span itself, so truncation travels with the affected record (https://github.com/open-telemetry/opentelemetry-proto/blob/main/opentelemetry/proto/trace/v1/trace.proto).

## Anti-Patterns

- **Turning a failed loss query into zero** (Sentry's endpoint, above). For Hassette, a failed count read should render as "unknown", not 0.
- **Flushing the count only on the next successful event** (journald): a source that goes quiet never reports.
- **Recording a fact nothing reads** (HA `closed_incorrect`).

## Gaps

- I did not find a HA issue or won't-fix decision specifically about marking recorder gaps in the History view. Two `gh search issues` queries returned nothing, which does not show none exists.
- The HA frontend check was by grep. An indicator built another way could be missed, and I did not run any of these UIs.

## Relevance to Us

No Home Assistant-ecosystem peer read here marks a history view as incomplete. Sentry and journald tie losses to a time, each with one stored source. No precedent was found for merging saved and unsaved counts at read time, or for a history view that says older records were deleted for space.

## Recommendation

One read of losses for a range, used by every surface, with a failed read shown as unknown and never as zero (Sentry's endpoint makes that mistake). Including unsaved slices goes beyond peers; it's worth it here only because they already have the same shape and are the only truthful source while saving fails. For size-limit deletion, record how far back it reached and say so where a page would say nothing ran.

## Sources

All "Yes" entries are listed with paths under each pattern's **Read** line.

| URL | Type | Opened | Takeaway | Relevance |
|---|---|---|---|---|
| https://github.com/home-assistant/core (recorder, trace) | code | Yes | Overflow: one log, stop recording | Closest peer |
| https://github.com/home-assistant/frontend | code | Yes (targeted grep) | No incomplete-history notice found | Closest peer |
| https://github.com/systemd/systemd | code | Yes | Loss markers in-stream; silent vacuum | High |
| https://github.com/getsentry/sentry and sentry-python | code | Yes | Range-tied dropped-data overlay | High |
| https://github.com/jaegertracing/jaeger-ui | code | Yes | "Incomplete" tag | Medium |
| https://github.com/node-red/node-red | code | Yes (debug sidebar) | Paused-only counter | Medium |
| https://github.com/net-daemon/netdaemon | code | Yes (one file) | Log on drop | Medium |
| https://github.com/AppDaemon/appdaemon | code | Partly (`logging.py` greps and log handler) | No drop or loss reporting seen; log files rotate by size | Low |
| Linux `kernel/audit.c` | code | Yes | In-memory lost counter | Medium |
| https://github.com/netdata/netdata | code and docs | Partly | Explicit gap points | Low |
| https://github.com/prometheus/prometheus `storage/remote/queue_manager.go` | code | Grep only | Drop and failure counters are Prometheus metrics, so history exists only if something scrapes them | Low |
| https://github.com/grafana/loki/issues/7626 | issue (open) | Yes (text, not screenshot) | Querying past retention or limits gives a confusing error; improvement requested | Medium |
| https://github.com/home-assistant/core/issues/179702 | issue (open) | No (snippet) | Reports backlog limit not enforced under a flood | Context |
| https://github.com/systemd/systemd-stable/issues/6 | issue (closed) | No (snippet) | "Suppressed" message can be silently missing | Matches code reading |
| https://github.com/kubernetes/kubernetes/issues/67887 | issue (closed) | No (snippet) | Events dropped by a spam filter | Context only; Kubernetes is not used as evidence above |

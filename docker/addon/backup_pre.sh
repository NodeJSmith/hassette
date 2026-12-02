#!/usr/bin/env bash
# The add-on's backup_pre hook (design/specs/165-addon-owned-state-snapshots/design.md). Supervisor runs it with
# `docker exec` before a hot backup, and the backup excludes the live owned-state files (hassette-state.db and each
# app's cache.db), so this writes the consistent single-file snapshots the backup carries instead, each beside its
# live file. run.sh restores them at start after a restore. The telemetry database is excluded with no snapshot.
#
# Supervisor runs it with the image's environment, not run.sh's exports, so the data directory is a literal.
# tests/unit/test_addon_image.py checks it matches run.sh's and the image's.

# No -e: the failure branch below reports the error and exits itself.
set -uo pipefail

DATA_DIR="/data"
VENV_PYTHON="/app/.venv/bin/python"

if output=$("${VENV_PYTHON}" -m hassette.core.database_snapshot_cli snapshot "${DATA_DIR}" 2>&1); then
    echo "${output}"
    exit 0
fi

# A non-zero exit leaves this add-on out of the backup, so the failure is visible on the backup instead of
# the backup silently carrying an older snapshot. The output names each file that failed. Supervisor logs this script's output only at debug level,
# so the reason also goes to the add-on log (the container's stderr, which PID 1 holds). That write is
# best-effort: if /proc/1/fd/2 can't be opened, the shell's own error is discarded too.
message="ERROR: the backup can't include hassette's stored state: ${output}"
echo "${message}" >&2
echo "${message}" 2>/dev/null >/proc/1/fd/2
exit 1

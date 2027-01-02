#!/usr/bin/env bash
# The add-on's backup_pre hook (design/specs/165-addon-owned-state-snapshots/design.md). Supervisor runs it with
# `docker exec` before a hot backup, and the backup excludes the live owned-state files (hassette-state.db,
# hassette-auth.db and each app's store.db), so this writes the consistent single-file snapshots the backup carries instead, each beside its
# live file. run.sh restores them at start after a restore. The database is excluded with no snapshot.
#
# Supervisor runs it with the image's environment, not run.sh's exports, so the data directory comes from the
# add-on image's own HASSETTE__DATA_DIR ENV, as run.sh's restore step does (tests/unit/test_addon_image.py).

# No -e: the failure branch below reports the error and exits itself.
set -uo pipefail

DATA_DIR="${HASSETTE__DATA_DIR}"
VENV_PYTHON="/app/.venv/bin/python"

# Supervisor logs this script's output only at debug level, so each outcome is also written to the add-on log
# (the container's stdout or stderr, which PID 1 holds). Those writes are best-effort: `2>/dev/null` comes first so
# that if /proc/1/fd/N can't be opened, the shell's own error about it is discarded too.
if output=$("${VENV_PYTHON}" -m hassette.core.owned_state_snapshot_cli snapshot "${DATA_DIR}" 2>&1); then
    echo "${output}"
    printf 'Wrote the backup snapshots:\n%s\n' "${output}" 2>/dev/null >/proc/1/fd/1
    exit 0
fi

# A non-zero exit leaves this add-on out of the backup, so the failure is visible on the backup instead of
# the backup silently carrying an older snapshot. The output names each file that failed.
message="ERROR: the backup can't include hassette's stored state: ${output}"
echo "${message}" >&2
echo "${message}" 2>/dev/null >/proc/1/fd/2
exit 1

# Known Issues

Real issues found while building this feature and intentionally left unfixed.

## KI-001: A brief disk or lock problem at startup disables sign-in until Hassette restarts

Status: open
Recorded: 2026-12-31 (bridge-cse_01EvoyEiZtbTWHXmDNwFmqbK)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/core/web_api_service.py

Issue:
Hassette opens the account database once, at startup. If that fails because the disk is full or the file is locked, every login and API token gets a 503 until Hassette restarts, even after the problem clears. The startup ERROR names the file and says to restart.

Why deferred:
Recovering would need a retry loop that tells a refused file from a passing error, plus a late version of the rest of sign-in startup (add-on token, setup code, announcement). Home Assistant core also loads its auth store once, with no retry.

Recommended follow-up:
Retry the open in the background if this happens on a real install, for example one whose data directory is a network mount.

Acceptance criteria:
- After an open that fails and then would succeed, logins and tokens work without a restart.

## KI-002: An unreadable old add-on token file is replaced, then deleted

Status: open
Recorded: 2026-12-31 (bridge-cse_01EvoyEiZtbTWHXmDNwFmqbK)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/web/auth/addon.py

Issue:
On the upgrade start, if `/config/.web_api_token` exists but can't be read, Hassette makes a different token and deletes the file. The integration usually follows the new announcement, but it asks for a token if it polls first or the announcement fails.

Why deferred:
It can happen once per install, and only with a disk error or a damaged file. Refusing to start sign-in instead would lock out every login and token for as long as the file stays unreadable.

Recommended follow-up:
None unless someone reports it. Pasting a token from the Account page recovers.

Acceptance criteria:
- A paired integration keeps its token after a passing read error on the upgrade start.

## KI-003: An account file that can't be snapshotted keeps the add-on out of backups

Status: open
Recorded: 2026-12-31 (bridge-cse_01EvoyEiZtbTWHXmDNwFmqbK)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/core/owned_state_snapshot.py

Issue:
If `hassette-auth.db` can't be snapshotted, Home Assistant leaves the whole add-on out of that backup, `/config` and apps included, until the file is fixed.

Why deferred:
Spec 165 D6 chose this for every file Hassette owns, so that a backup never looks fine while holding old state. An exception here could let a restore bring back revoked tokens unnoticed.

Recommended follow-up:
Revisit spec 165 D6 for all owned files, not this one alone, if it costs someone a backup.

Acceptance criteria:
- One failed file no longer keeps `/config` out of a backup, and the failure still shows on the backup.

## KI-004: A lasting disk fault repeats the same ERROR every 3 seconds

Status: open
Recorded: 2026-12-31 (bridge-cse_01EvoyEiZtbTWHXmDNwFmqbK)
Source: ship-challenge
Reason not fixed now: accepted-limitation
Affected files:
- src/hassette/core/web_api_service.py
- src/hassette/web/auth/store.py

Issue:
If the account database opens at startup and then keeps failing, the password-reset watcher logs an ERROR on every read, about 28,800 lines a day.

Why deferred:
On a full disk reads work and writes fail, so quieting the log means tracking the two separately in the class that decides who gets in.

Recommended follow-up:
Log the first failure and the recovery, for reads and writes separately, if the repeats ever hide a real cause.

Acceptance criteria:
- A lasting read or write fault logs one ERROR when it starts and one line when it clears.

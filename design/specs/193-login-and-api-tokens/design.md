# Design: Username/password login and API tokens

**Date:** 2026-12-31
**Status:** ratified
**Mode:** sketch
**Issues:** #4682, #4012, #3992
**Prior art:** design/research/2026-12-31-login-and-api-tokens/prior-art.md

## Summary

Hassette has one generated web API token, kept in a file on the server. The browser login, the CLI and the Home Assistant integration all use it, so signing in means finding that file, and replacing the token breaks every client at once. This change gives a hassette server one account with a username and password for people, and named API tokens created in the web UI for scripts and integrations. It adds `hassette login` and `hassette logout`, which save a login per server on the machine running the CLI.

It reverses `design/specs/091-web-api-auth/design.md` where that spec rejected passwords, a setup page and multiple revocable tokens. 091's gate stays: default-deny, a presented `Authorization` header decides alone, then a `trusted_proxies` peer, then the session cookie.

Where the new pieces live:

- **Account, sessions and API tokens:** `hassette-auth.db` in `data_dir`, readable only by its owner along with its `-wal` and `-shm` (set on every open, since restoring a snapshot makes a new file), behind a new store class in `src/hassette/web/auth/`. `WebApiService` (`src/hassette/core/web_api_service.py`) opens and closes it, where it resolves the token today. The open/check/refuse flow it needs moves out of `EntityStore` (`src/hassette/core/integration_store.py`) into a helper that both use. `AsyncStore` (`src/hassette/store/wrapper.py`) keeps its own copy: it checks on its writable connection, so sharing the flow would change how a refused app store behaves, which stays with #3285. If the file can't be opened for any reason, hassette and its apps keep running: every sign-in, session and API token is refused with a 503, not a 401, on HTTP and on the `/ws` handshake, because the integration treats a 401 as a bad token and stops polling but recovers from a 503 by itself. Trusted proxies still get in because the gate admits them without the file. The log names the file and how to recover, and the login page says to check the log. `src/hassette/core/owned_state_snapshot.py` adds the file to both its snapshot and restore lists, so add-on backups carry it and a restore brings it back.
- **Last used:** the store saves it at most once an hour for each session and API token, which D4's 30 days and D7's last-used date both read. The same save renews the browser's cookie, so a browser in regular use isn't signed out 30 days after sign-in.
- **Gate:** `resolve_auth_outcome` in `src/hassette/web/auth/__init__.py`, which now asks the store instead of comparing one token.
- **Setup code and guess limit:** in memory, in `src/hassette/web/auth/`, for the life of the process. Checking the limit, hashing the password and recording a wrong one is a single step that one request runs at a time, so guesses sent together can't all pass the check before the first failures count.
- **Routes:** `src/hassette/web/routes/auth.py` (whether an account exists, readable with no login so the page can choose setup or sign-in; setup; sign in; sign out; password change; token list/create/revoke; replacing the add-on token, through `WebApiService`; and a token revoking itself, which refuses the add-on token), with their request and response models in `wire/src/hassette_wire/auth.py`. `POST /api/auth/session` takes a username and password; a token can no longer be traded for a session. Changing the password in the UI ends the other sessions and keeps API tokens, as the reset command does (D13).
- **Live connections:** the WebSocket route (`src/hassette/web/routes/ws.py`) records which token or session opened each one, so revoking can close it.
- **Web UI:** `frontend/src/pages/login.tsx`, a new setup page beside it, and a new Account page holding the password form and the token list. With no account, the page offers to create one, which is how a sidebar visitor does it if they want a password; nothing makes them (D6).
- **CLI:** `hassette login`, `hassette logout`, `hassette account create` and `hassette account set-password` in a new module in `src/hassette/cli/commands/`. Saved logins live in a file in the user config folder and become an entry in `CREDENTIAL_SOURCES` (`src/hassette/cli/target.py`), after `cli.auth_token`. Each one holds the server's address, its token, whether `login` created that token, and whether `login` was given `--no-verify-ssl`. The file also names the default server (D12), which `resolve_server_target` uses after `cli.server_url`. A saved login is used only for commands that go to its own server. If `login` was given `--no-verify-ssl`, those commands skip certificate checks too, unless `--verify-ssl` is given. The account commands open `hassette-auth.db` directly, in their own process. `set-password` adds one to a reset count in the same write. A running server reads that count every few seconds. When it changes, the server closes every live connection a signed-in browser opened and clears the guess count.
- **Add-on token:** the auth store holds it, and `WebApiService` announces it to Supervisor (D5) once hassette is serving and again on Replace, when `is_addon_runtime()` (`src/hassette/config/helpers.py`) says it runs as the add-on. This replaces `docker/addon/discovery_announce.sh`; as there, a failed announcement at start is logged and never stops the add-on.

Out: more than one account, roles, email, OAuth/OIDC, two-factor, passkeys, and a page listing signed-in browsers.

## Posture

- **Failure handling:** loud failure. If the auth store can't be read or written, access is refused and the error names the file. No caller whose access depends on the store is let in; a trusted proxy's doesn't. One exception: when only the last-used date of an already checked session or token can't be saved, the failure is logged and the request goes on.
- **Compatibility:** a clean break before V1, with upgrade steps in the changelog and docs. The add-on must keep pairing with Home Assistant by itself.
- **Scope:** one account, API tokens created in the UI, and `hassette login`. No other users, roles, email or outside sign-in.
- **Rollout:** one breaking release. No setting keeps the old login.
- **Hardening:** raised for this change: passwords and tokens hashed at rest (except the add-on token, D5), login attempts limited.
- **Libraries:** known, maintained packages for security-critical work. Anything hand-written there needs a stated reason.
- **Altitude:** `build`; one session builds it soon after ratification, so file references hold.

## Decisions

### D1: How is the first account created on a fresh server?

**Situation:** Hassette usually starts unattended, in Docker or from systemd. Between that start and the operator opening the page, nobody owns the server. If the first visitor can simply create the account, a stranger on the network can take it, and hassette can control the house. Most self-hosted apps accept that risk. Portainer relied on a 5-minute limit, had it rated High, and added a code printed in the log.

**Deciding factor:** a stranger can't claim the server, and the operator still picks the username and password in the browser.

**Options:**
- **A:** Setup page that also asks for a one-time code printed in the startup log
- **B:** Hassette generates the password and prints it in the log
- **C:** Open setup page that closes 15 minutes after each start
- **D:** No setup page; create the account with a command on the server

| | A | B | C | D |
|---|---|---|---|---|
| Stranger can claim it | No | No | For 15 minutes | No |
| Operator picks the password up front | Yes | No, must change it | Yes | Yes |
| Needs the server's log or shell | Log, once | Log, once | No | Shell, once |
| What stays in the log | A used-up code | A working password until changed | Nothing | Nothing |
| Missed it? | Code is in the log | Password is in the log | Restart hassette | Run it any time |
| What peers do | Portainer | Frigate, Sonarr v5 | Music Assistant; open with no limit in Home Assistant, karakeep, Jellyfin | Gitea offers it |

**Recommendation:** A, because it's the only one that closes the window and lets the operator choose the login in the browser. The code is a long random value from `secrets`, too long to guess, made fresh on each start while there's no account, is kept in memory only, and stops working once the account exists. It goes only to the process's own output (the Docker, systemd or add-on log), never through hassette's stored logs, log API or live log stream, because a token holder could read it there and claim the account (D6).
**Pick B instead if** you'd rather not build a setup page. **Pick C instead if** no log reading matters more than the window. **Pick D instead if** a terminal step is fine for everyone.
**Reversibility:** easy (nothing stored depends on it)
**Ratified:** Chose a setup page with a one-time log code over a generated password, a timed open page and a server command, to keep strangers from claiming the server while the operator picks the login in the browser, accepting one trip to the startup log.

### D2: Which file holds the account, sessions and API tokens?

**Situation:** Hassette already has a rule for stored data, set by `design/research/2026-11-19-persistence-model/research.md` and used by the *DB as Source of Truth* milestone. `hassette.db` holds only observed data that can be regenerated, and recovery may delete it. Data hassette owns goes in separate files that recovery never deletes. Accounts are owned data, so `hassette.db` is out. The framework's owned file is `hassette-state.db`: it holds Home Assistant entity state now, and app config overrides are planned for it (#3285). It's opened by `EntityStore`, and a corrupt or newer file is refused as a whole.

**Deciding factor:** a problem in unrelated stored data can't lock the operator out of the UI they'd use to diagnose it.

**Options:**
- **A:** A new owned file, `hassette-auth.db`, in the data folder, added to the backup snapshots
- **B:** New tables in `hassette-state.db`

Ruled out: tables in `hassette.db`, which breaks the rule above.

| | A | B |
|---|---|---|
| Follows the owned-data rule | Yes | Yes |
| Damaged entity state locks you out | No | Yes |
| Damaged accounts stop apps with entities | No | Yes |
| Sharing the state file for debugging shares password and token hashes | No | Yes |
| Owned framework files to know about | Two | One |
| New code | Shared open/check code pulled out of `EntityStore`, plus a snapshot entry and an add-on exclude line | `EntityStore`'s connection moved to a shared owner |
| What peers do | Music Assistant (`auth.db`), Home Assistant (own auth file) | karakeep, Gitea, Portainer keep accounts with everything else |

**Recommendation:** A, because the state file is refused as a whole, so sharing it means one damaged row can stop both sign-in and apps. Spec 164 D2 left extracting the shared open/check flow to the third owned store, expected to be the overrides table (#3285). This store arrives first, so it does the extraction for the two framework stores and leaves the app stores to #3285. Restoring an old backup also brings back the password and tokens from that day, which the docs should say.
**Pick B instead if** one framework state file matters more than keeping failures apart.
**Reversibility:** hard (moving stored accounts needs a migration)
**Ratified:** Chose a separate owned file, hassette-auth.db, over sharing hassette-state.db, to keep damaged entity data from blocking sign-in and damaged account data from stopping apps, accepting a second framework state file to back up and document.

### D3: Does the server keep a record of each signed-in browser?

**Situation:** Today's session cookie is signed with the shared token, and the server keeps no record of it. There's no sign-out, and the only way to end one session is to change the token, which ends all of them.

**Deciding factor:** sign-out and a password change really end access, with the least security code of our own.

**Options:**
- **A:** Server-side sessions: a random id in the cookie, its hash in the auth store
- **B:** Signed cookies made with `itsdangerous`, tied to the current password

| | A | B |
|---|---|---|
| Sign out ends that session | Yes | Only clears the cookie |
| Password change ends the others | Yes | Yes |
| Session security code we own | Make, look up, expire | Which key signs, renewal, expiry |
| Database work | A lookup per request | None |
| What peers do | karakeep, Audiobookshelf, Gitea, Jellyfin, ESPHome, Music Assistant | Uptime Kuma, Sonarr v5, Frigate |

**Recommendation:** A, because a copied cookie stops working when you sign out. It also needs no signing at all, so the hand-written HMAC code goes away.
**Pick B instead if** a database lookup on every request turns out to be a problem.
**Reversibility:** easy (switching signs everyone out once)
**Ratified:** Chose server-side sessions over signed cookies, to make sign-out and password changes really end access with no signing code of our own, accepting a database lookup per request.

### D4: How long does a browser stay signed in, and is that a setting?

**Situation:** `web_api.session_ttl` defaults to an hour. An hour idle signs you out, which is a big part of why the login keeps coming back. It was kept short because expiry was the only way to end a leaked session, which D3 changes.

**Deciding factor:** you sign in about once per browser, with no extra setting to carry.

**Options:**
- **A:** 30 days since last use, no setting
- **B:** 30 days since last use, with the setting kept and renamed `session_ttl_seconds`
- **C:** 7 days since last use, no setting

| | A | B | C |
|---|---|---|---|
| Weekly user signs in again | No | No | Sometimes |
| Unused stolen cookie lasts | 30 days | 30 days, or as set | 7 days |
| Settings to document | None | One | None |
| Existing configs that set `session_ttl` | Remove the line | Rename the line | Remove the line |
| What peers do | karakeep, ESPHome, Music Assistant (also capped at 90 days): 30 days | Not checked | Sonarr, Node-RED: 7 days |

**Recommendation:** A, because sign-out and a password change now end sessions early, so the length no longer has to be tuned. It also makes #4012, which only renames the setting, unnecessary.
**Pick B instead if** you want to choose a shorter time on a shared computer. **Pick C instead if** 30 days feels long for something that controls the house.
**Reversibility:** easy
**Ratified:** Chose 30 days since last use with no setting over keeping a renamed setting or a 7-day limit, to sign in about once per browser with nothing to tune, accepting that a stolen cookie in regular use stays valid until sign-out or a password change, with no overall cap.

### D5: What happens to today's shared token, and how does the add-on pair?

**Situation:** Hassette always writes a full-access token to `<data_dir>/.web_api_token`, or uses `web_api.auth_token` from config. Scripts will use tokens created in the UI, so they no longer need it. The add-on still needs a token to pair: on every start `docker/addon/discovery_announce.sh` reads `web_api.token_file` and sends that token to Home Assistant through Supervisor. Music Assistant pairs the same way, but the token belongs to a built-in "Home Assistant Integration" user it creates itself. Hassette's integration already picks up a changed token by itself: when its token is rejected, it re-reads what its add-on announces (`follow_addon` in hass-hassette's `coordinator.py`).

**Deciding factor:** every token has a name and a purpose and can be revoked, and add-on users still type nothing.

**Options:**
- **A:** Hassette holds a "Home Assistant add-on" token in the auth store, only when it runs as the add-on, and announces it to Supervisor itself. On the first start after an upgrade it takes the value already in `/config/.web_api_token` and deletes that file; with no file, it creates one. The token's button in the UI is Replace, not Revoke: hassette announces a new token first, and drops the old one only once Supervisor has accepted it. If Supervisor doesn't, the old token stays and the UI says so. `web_api.auth_token` and `web_api.token_file` are removed.
- **B:** `web_api.token_file` becomes opt-in and API-only; the add-on keeps setting it. `web_api.auth_token` is removed.
- **C:** Keep both settings and the always-written file, as an API-only token

| | A | B | C |
|---|---|---|---|
| Full-access token nobody asked for, outside the add-on | No | No | Yes |
| Add-on users type nothing | Yes | Yes | Yes |
| Add-on token shows in the token list and can be changed there | Yes, by Replace | No, it's a file | No, it's a file |
| Upgrading never disconnects a paired add-on integration | Yes | Yes | Yes |
| Kinds of token to explain | One | Two | Two |
| Token setting for Docker secrets | No | Yes | Yes |
| Upgrade outside the add-on | Make a new token | New token, or one config line | Nothing |
| New code | One-time import of the file, and the announcement moves into hassette | Changed file rules | None |
| What peers do | Music Assistant, which also announces from its server and keeps the old token valid during a switch | None seen | Sonarr, Zigbee2MQTT keep one fixed token |

**Recommendation:** A, because it leaves one kind of token and removes two settings. The token's plain text stays in the auth store so the same one can be announced on each start, as Music Assistant does. Home Assistant and Supervisor already hold that same plain text. Every other token is stored only as a hash. Keeping the existing token on upgrade and replacing it in that order both matter for one reason: the integration asks the user for a token, and stops polling, if its token is rejected before a new one is announced.
**Pick B instead if** people need to hand hassette a token from a Docker secret. **Pick C instead if** breaking nobody on upgrade matters most.
**Reversibility:** easy
**Ratified:** Chose a built-in add-on token that hassette holds and announces itself, kept from the existing file on upgrade and changed through Replace, over an opt-in token file or keeping the shared token, to have one kind of token that is named and changeable without ever disconnecting a paired add-on integration, accepting a one-time import, that this one token is stored readable, that add-on scripts using the old token keep working until it's replaced, and that everyone outside the add-on makes a new token on upgrade.

### D6: Who can change the password and manage tokens?

**Situation:** Three kinds of caller get past the gate: a signed-in browser, a request through a trusted proxy (the add-on's sidebar, or a proxy with its own login), and an API token. If a token can create more tokens, a leaked one can make itself a replacement before you revoke it. Sidebar users have no hassette password to type.

**Deciding factor:** revoking a leaked token really ends its access, and sidebar users never need a password.

**Options:**
- **A:** Signed-in browsers and trusted proxies. API tokens can't. Trusted proxies also skip the setup code and the current-password question.
- **B:** Signed-in browsers only; sidebar users create an account first
- **C:** Any caller, API tokens included

| | A | B | C |
|---|---|---|---|
| Leaked token can make another | No | No | Yes |
| Add-on user can create a token from the sidebar | Yes | After making an account | Yes |
| Scripts can create tokens | No | No | Yes |
| Trusts the proxy with more than today | The account | No | The account |
| What peers do | karakeep blocks API keys from this; Music Assistant lets a Home Assistant admin claim it through ingress | Gitea: password or proxy login | None confirmed |

**Recommendation:** A, because a trusted proxy already has full control of hassette, so asking it for a password adds a step and no protection.
**Pick B instead if** people reach hassette through a proxy who shouldn't own it. **Pick C instead if** you want scripts that create tokens.
**Reversibility:** easy to loosen, harder to tighten
**Ratified:** Chose signed-in browsers and trusted proxies over browsers alone or any caller, so a leaked token can't replace itself and sidebar users never need a password, accepting that a trusted proxy controls the account; a signed-in browser still types the current password to change it.

### D7: Can an API token be limited or set to expire?

**Situation:** Today's token can do everything, forever. New tokens will have a name, a created date and a last-used date, are shown once, and are stored as a SHA-256 hash with a recognizable prefix. The question is whether they also get permissions or an expiry date.

**Deciding factor:** only what one operator would use.

**Options:**
- **A:** Full access, no expiry; revoke it when you're done
- **B:** Choose read-only or full access
- **C:** Optional expiry date

| | A | B | C |
|---|---|---|---|
| A leaked dashboard token can stop apps | Yes | No | Until it expires |
| Extra work | None | Mark every route as read or write | A date field and a check |
| Scripts that stop working by surprise | No | No | Yes |
| Can be added later | n/a | Yes | Yes |
| What peers do | Portainer | karakeep, Gitea | Gitea, Uptime Kuma; Music Assistant's always expire after a year |

**Recommendation:** A, because the last-used date and one-click revoke cover one operator, and either limit can be added later without breaking existing tokens.
**Pick B instead if** you want to give a token to something you don't fully trust. **Pick C instead if** you often make throwaway tokens.
**Reversibility:** easy
**Ratified:** Chose full-access tokens with no expiry over read-only tokens or optional expiry, to build only what one operator uses, accepting that a leaked token has full control until it's revoked.

### D8: How are password guesses limited?

**Situation:** Hassette counts failed sign-ins and logs a warning, but never slows them. That was fine for a token nobody could guess. Limiting by address is unreliable: behind a proxy everyone shares one address, and karakeep's per-address limit could be dodged with a faked header.

**Deciding factor:** guessing a password is hopeless, and the limit works the same behind any proxy.

**Options:**
- **A:** One limit for the whole server, using the `limits` package: 10 wrong passwords in 5 minutes pauses password sign-in until the window passes
- **B:** The same limit per address
- **C:** No limit; rely on the password

| | A | B | C |
|---|---|---|---|
| Works behind a proxy | Yes | No | n/a |
| Guesses a day | About 2,900 | About 2,900 per address | Unlimited |
| A stranger can block your sign-in | Yes, while they keep trying | Only from a shared address | No |
| Signed-in browsers and API tokens affected | No | No | No |
| What peers do | Audiobookshelf, Uptime Kuma | ESPHome, Sonarr v5 | Gitea, karakeep and Frigate by default |

**Recommendation:** A, because it can't be dodged by changing address. Being blocked is an annoyance: open sessions keep working, and resetting the password on the server (D13) clears it. A wrong username counts as a wrong guess. A wrong current password on the password form counts too, and the pause also blocks changing the password with the current one. Passwords need at least 8 characters, with no other rules.
**Pick B instead if** being blocked by a stranger worries you more than guessing. **Pick C instead if** every install sits behind another login.
**Reversibility:** easy
**Ratified:** Chose one server-wide limit of 10 wrong passwords in 5 minutes, using the `limits` package, over a per-address limit or none, so guessing can't be spread across addresses or dodged with headers, accepting that a stranger who can reach the page can pause password sign-in; passwords need at least 8 characters and have no other rules.

### D9: What does `hassette login` ask for?

**Situation:** The CLI needs its own API token for each server. It can get one by signing in for you, or you can create one in the UI and paste it. Add-on users who only use the sidebar may have no password at all.

**Deciding factor:** one command signs you in, and it works on every kind of install.

**Options:**
- **A:** Username and password, traded for a new token named after this computer; `--with-token` takes a pasted token instead
- **B:** Pasted token only
- **C:** Username and password only

| | A | B | C |
|---|---|---|---|
| Steps to sign in | One command | Open the UI, create, copy, paste | One command |
| Works with no hassette password | Yes | Yes | No |
| CLI stores the password | Never | Never | Never |
| `logout` can revoke the token | Yes, if it made it | No | Yes |
| New server routes | A token revoking itself | None | A token revoking itself |
| What peers do | tea; gh pairs a browser sign-in with a pasted token | karakeep, immich | Node-RED |

**Recommendation:** A, because it covers both installs and mostly reuses the routes the web UI needs: sign in, create a token, sign out. Logging in again to a saved server revokes the token `login` made before. When `logout` can't reach the server, it deletes the saved login anyway and warns that the token still works there.
**Pick B instead if** you want the smallest CLI. **Pick C instead if** add-on users don't need the CLI.
**Reversibility:** easy
**Ratified:** Chose username and password traded for a named token, with --with-token for a pasted one, over either alone, so one command works on every kind of install, accepting two ways to log in; for `hassette logout` to revoke its token, a token may revoke itself, the one exception to D6.

### D10: Where does the CLI keep saved logins?

**Situation:** The saved token gives full control of the server it belongs to. `keyring` is the known package for storing it in the operating system's password store. Hassette's CLI often runs over SSH, in containers and in WSL, where there's usually no such store.

**Deciding factor:** it works the same everywhere the CLI runs.

**Options:**
- **A:** A file only your user can read (mode 0600), in the user config folder, with one entry per server
- **B:** The system password store through `keyring`, falling back to that file

| | A | B |
|---|---|---|
| Works over SSH, in Docker, in WSL | Yes | Through the fallback |
| Token readable by other programs you run | Yes | Less often |
| New dependencies | None | `keyring` and its Linux packages |
| Places to look when it breaks | One | Two |
| What peers do | karakeep, immich, tea (pasted tokens) | gh |

**Recommendation:** A, because most hassette machines would use B's fallback file anyway. Writing a private file isn't cryptography, so this doesn't go against using known packages.
**Pick B instead if** you mostly run the CLI on a desktop.
**Reversibility:** easy (people log in again)
**Ratified:** Chose a 0600 file in the user config folder over the system password store, so saved logins work the same over SSH, in Docker and in WSL, accepting that other programs run by the same user can read it.

### D11: Which wins, a saved login or a token you configured?

**Situation:** The CLI already takes a token from `--token-file`, then `cli.token_file`, then `cli.auth_token` or its environment variable. Those go to whatever server you target. A saved login belongs to one server.

**Deciding factor:** an explicit setting is never silently ignored, and `login` never appears to work and then fails.

**Options:**
- **A:** Configured tokens win. `hassette login` refuses while one is set, and names it.
- **B:** `--token-file`, then the saved login, then the configured tokens

| | A | B |
|---|---|---|
| Environment variable overrides, as usual | Yes | No |
| Logging in always takes effect | Yes, or it says why not | Yes |
| One configured token sent to the wrong server | Still possible | Not where you've logged in |
| What peers do | gh | None confirmed |

**Recommendation:** A, because scripts and containers expect the environment to win, and the refusal removes the confusing case.
**Pick B instead if** you want to keep a general token set while logging in to particular servers.
**Reversibility:** easy
**Ratified:** Chose configured tokens winning, with `hassette login` refusing while one is set, over saved logins winning, so an explicit setting is never silently ignored, accepting that a general token can still be sent to the wrong server; which configured tokens remain is D15.

### D12: After you log in to a server, do plain commands go there?

**Situation:** With no `--server-url` and no `cli.server_url`, the CLI talks to this computer. After `hassette login http://nas:8126`, a plain `hassette status` would still try this computer and probably fail.

**Deciding factor:** the command after `login` does what you'd expect.

**Options:**
- **A:** Yes: the last server you logged in to is the default when `cli.server_url` isn't set
- **B:** No: the default changes only through `cli.server_url`

| | A | B |
|---|---|---|
| `login`, then `status` works | Yes | Needs a flag or setting |
| Plain command can hit a server you forgot about | Yes | No |
| Extra state | One "default" field | None |
| What peers do | tea keeps a default login; karakeep and immich save one server | gh defaults to github.com |

**Recommendation:** A, because it's what `login` implies. `login [URL]` and `logout [URL]` take the server as an argument; without one, they use the server a plain command would. `login` prints that this server is now the default, or, when `cli.server_url` is set, that the setting still decides. `logout` clears the default if it was that server.
**Pick B instead if** you'd rather never stop an app on the wrong server by accident.
**Reversibility:** easy
**Ratified:** Chose making the last login the default server over changing it only through `cli.server_url`, so the command after `login` works, accepting that a plain command can reach a server logged in to long ago.

### D13: How do you get back in after forgetting the password?

**Situation:** There's no email, so recovery has to rely on access to the server. The demo stack and scripted installs also need an account without going through the setup page. A command run on the server finds the accounts file from its own shell's settings, which can differ from the running service's (`src/hassette/config/locations.py`), so it can look in the wrong data folder.

**Deciding factor:** recovery and scripted installs both work from the server, and a reset in the wrong data folder fails with its path instead of seeming to work.

**Options:**
- **A:** Two commands, run on the server. `hassette account set-password` resets the password and signs out every browser; it fails when there's no account, naming the file it looked at. `hassette account create` makes the account, and fails when there is one; an empty data folder is normal for it, so there it makes the file. Both print the full path of the file they changed.
- **B:** One command, `hassette account set-password`, which fails with no account unless given `--create`
- **C:** One command, `hassette account set-password`, which creates the account or resets it, whichever is needed
- **D:** A config flag that resets the password at start and logs the new one
- **E:** Delete the auth file and set up again

| | A | B | C | D | E |
|---|---|---|---|---|---|
| Reset in the wrong data folder is caught | Yes, it fails | Yes, it fails | Only by reading the output | n/a | n/a |
| API tokens keep working | Yes | Yes | Yes | Yes | No |
| Needs a restart | No | No | No | Yes | Yes |
| Easy to leave in a bad state | `create` in the wrong folder leaves a stray account file | Same, with `--create` | Either use can leave a stray account file | Yes, resets every start while on | No |
| Also covers scripted installs | Yes, `create` | Yes, `--create` | Yes | No | No |
| What peers do | Home Assistant, Gitea | Uptime Kuma's reset fails with no user | None seen | Frigate | Music Assistant |

**Recommendation:** B, because a reset catches the wrong folder and there's still one command. It also clears a D8 pause. Add-on users can change the password from the sidebar without the old one (D6).
**Pick A instead if** two plainly named commands are easier to find. **Pick C instead if** scripted installs matter more than catching the mistake. **Pick D instead if** some users can edit config but can't run commands. **Pick E instead if** you want nothing extra to build.
**Reversibility:** easy
**Ratified:** Chose separate `hassette account create` and `hassette account set-password` commands over one command with a flag, one that does either, a reset flag in config, or deleting the file, to have plainly named commands where a reset fails in the wrong data folder, accepting a second command, that `create` in the wrong folder is noticed only by the path it prints, and that recovery needs a shell on the server.

### D14: Does revoking access close live connections?

**Situation:** The web UI and the integration hold an open WebSocket that streams events and logs. Access is checked only when it opens. That was accepted in 091, when nothing could be revoked. Now a revoked token or signed-out browser would keep receiving until it disconnected.

**Deciding factor:** "revoke" means access has ended.

**Options:**
- **A:** Close the open connections that used that token or session. Replacing the add-on token (D5) closes the old one's too.
- **B:** Leave them until they disconnect, and document it

| | A | B |
|---|---|---|
| Revoked token still receives logs | No | Until it disconnects |
| New code | Remember which credential opened each socket | None |
| Session that simply expires while a tab is open | Stays connected, as today | Stays connected |
| What peers do | Music Assistant | 091 accepted it |

**Recommendation:** A, because someone revoking a leaked token expects it to stop at once.
**Pick B instead if** you'd accept a restart as the way to cut someone off.
**Reversibility:** easy
**Ratified:** Chose closing open connections when their token or session is revoked over leaving them until they disconnect, so revoking ends access at once, accepting that hassette tracks which credential opened each connection; a session that simply expires doesn't close its connection.

### D15: Which token settings does the CLI keep besides saved logins?

**Situation:** The CLI takes a token three ways: the `--token-file` flag, `cli.token_file`, and `cli.auth_token` (usually set as `HASSETTE__CLI__AUTH_TOKEN`). `cli.token_file` exists mainly to point at the server's `.web_api_token`, which D5 removes. Saved logins cover people at a terminal. Scripts, containers and `docker exec` still need a way that doesn't involve logging in.

**Deciding factor:** one way for people and one for scripts.

**Options:**
- **A:** Keep `cli.auth_token` and its environment variable; remove `cli.token_file` and `--token-file`
- **B:** Keep `cli.auth_token` and the `--token-file` flag; remove `cli.token_file`
- **C:** Keep all three

| | A | B | C |
|---|---|---|---|
| Ways to give the CLI a token, with `login` | Two | Three | Four |
| Scripts and containers | Environment variable | Either | Any |
| Token kept in a file | `HASSETTE__CLI__AUTH_TOKEN=$(cat file)` | The flag | Flag or setting |
| Open question in #3992 (an empty `--token-file`) | Gone | Still to settle | Still to settle |
| What peers do | gh: login plus an environment variable | None confirmed | None confirmed |

**Recommendation:** A, because the file the other two were built for no longer exists, and a shell can already read a file into a variable.
**Pick B instead if** scripts often switch between several token files. **Pick C instead if** an unchanged CLI matters more than a smaller one.
**Reversibility:** easy
**Ratified:** Chose keeping only `cli.auth_token` (`HASSETTE__CLI__AUTH_TOKEN`) over keeping `--token-file` or all three, to leave one way for people and one for scripts, accepting that commands using `--token-file` or `cli.token_file` must change on upgrade.

### D16: How do the login and account commands take a password or token?

**Situation:** `hassette login`, `hassette account create` and `hassette account set-password` each need a secret. A person can type it at a hidden prompt. Scripted installs and the demo stack have nobody to type. A secret as a plain argument is already ruled out, because other users can see it (`docs/pages/cli/configuration.md`, Web API Token).

**Deciding factor:** scripts can use the commands without the password staying around afterwards.

**Options:**
- **A:** A hidden prompt at a terminal; otherwise the secret is read from standard input. `--username` gives the username.
- **B:** A hidden prompt, plus an environment variable for scripts

| | A | B |
|---|---|---|
| Works in scripts | Yes | Yes |
| Password stays in the environment | No | Yes |
| New settings | None | One |
| Can be set in Docker Compose alone | No | Yes, if hassette also reads it at start |
| What peers do | gh `--with-token` | Paperless and Portainer preset the admin password |

**Recommendation:** A, because it adds no setting and leaves no password behind.
**Pick B instead if** an account has to come from Docker Compose with no command run.
**Reversibility:** easy
**Ratified:** Chose a hidden prompt or standard input over adding an environment variable, so scripts work with no new setting and no password left in the environment, accepting that Docker Compose alone can't create the account.

## Assumed

- `argon2-cffi`'s `PasswordHasher` with its default profile hashes passwords; the Libraries stance settles this. It has wheels for amd64 and arm64, the only platforms the images target. Hashing runs off the event loop, one at a time, because each hash uses 64 MiB. Evidence: prior-art brief, Libraries and Hashing sections; `.github/workflows/build_and_publish_image.yml:167`.
- API tokens and session ids are random values from the standard library's `secrets`, stored as SHA-256 hashes. The add-on token is the one exception (D5). A slow hash isn't needed for values nobody can guess; karakeep and Gitea both moved to SHA-256. Evidence: prior-art brief, pattern 3.
- `web_api.auth_enabled = false` on a loopback host still turns the gate off. The store still opens and the Account page works, but no setup code is printed. Evidence: `src/hassette/core/web_api_service.py`, `on_initialize`.
- `trusted_proxies` matching doesn't change, and the add-on's sidebar still skips sign-in. Evidence: `docker/addon/run.sh:55`, `src/hassette/web/auth/__init__.py`.
- `docker/addon/run.sh` sets `HASSETTE__WEB_API__TOKEN_FILE` (line 59) and starts `discovery_announce.sh` in the background (line 125). Both go away.
- A paired add-on integration moves to a replaced token without the user, but only when the new one is announced before the old one is rejected: `follow_addon` re-reads the announcement after a 401, and an unchanged or unreadable one starts reauth and ends polling. Evidence: `follow_addon` in hass-hassette's `coordinator.py`; `test_rejected_token_without_a_usable_new_announcement_starts_reauth` in its `tests/test_discovery.py`.
- Supervisor stores a changed announcement at once and lists it only for an add-on that is already running and healthy, which holds whenever someone presses Replace. Evidence: Supervisor's `discovery/__init__.py` (`send`) and `api/discovery.py`.
- Outside the add-on, the integration already asks for a new token when its old one is rejected, so it needs no code change. Its wording about where to find a token changes in a separate hass-hassette PR after this ships. Evidence: `async_step_reauth` in hass-hassette's `config_flow.py`.
- The add-on's `backup_exclude` list lives in the `hassette-addon` repo, so excluding a new live file there needs a change in that repo too. It names `hassette-auth.db`, `hassette-auth.db-wal` and `hassette-auth.db-shm`, updates the text about the web API token in `config.yaml`'s port description, `translations/en.yaml` and `DOCS.md`, and merges before the hassette release: the release's `bump-addon` job changes only the version and changelog, and Supervisor reads the list when it installs that version. Evidence: `backup_exclude` in `hassette-addon/hassette/config.yaml`; `run` in `tools/release/bump_addon.py`; hassette's copy of the list, `ADDON_BACKUP_EXCLUDE` in `tests/unit/core/test_owned_state_snapshot.py`.
- `hassette-client` sends any bearer token it's given, so created tokens work with released clients. Evidence: `client/src/hassette_client/transport.py:109`.
- The demo tooling depends on the shared token in four places, all of which move in this change. `scripts/docker/ha-demo.yml:48` sets `web_api.auth_token`; `scripts/capture_screenshots.py` trades a token for a cookie in both its modes (`DEMO_AUTH_TOKEN` for the demo, and its own `--token-file` for `--against`), so both sign in with a username and password; `.mise/tasks/demo-verify` sends it as a bearer token, so it needs a created token; `.claude/rules/demo-and-screenshots.md` documents the `--against` command with `.web_api_token`. Evidence: those files. The demo gets its account from `hassette account create`, and its token through the new routes.
- Other in-repo users of the shared token also change: `tools/generate_client_compat_fixtures.py` (passes `auth_token` to `create_fastapi_app`), `tools/client_compat_coverage.py` (names `POST /api/auth/session`), `tools/wire_compat_ignore.txt` (the changed request body), and `src/hassette/testing/config.py` (`WEB_API_TEST_TOKEN`, `TEST_SESSION_TTL`). Evidence: those files.

- *DB as Source of Truth* doesn't block this change. #2992 replaces `create_fastapi_app`'s arguments with a `WebContext`, which this change also touches, so whichever lands second adapts. That milestone allows no release between the first and last of its consumer-facing PRs (#2806, #2992, #1446, #2993 to #2996), so if any of them merges first, this change can be built but not released until the last one lands. Evidence: `design/specs/132-db-source-of-truth/design.md` D10, its Release rule, and `design/roadmap.md` (Later).

## Build

- [x] Implementation and tests committed
- [x] Docs
- [ ] Ship-time challenge

**Calls made during the build:**

- `AuthStore` writes through an `asyncio.Lock` and a shielded task, not `WriteQueue`: `web` can't import `core`, and `hassette account` writes the same file from another process anyway.
- A WebSocket handshake saves a token's last use but not a session's. Saving a session's use is what renews its cookie, and a handshake can't carry one, so a browser that always opened the socket first would be signed out 30 days after sign-in.
- After tracking a new WebSocket connection, the route checks again that its credential still exists, because a revoke landing between the handshake and the tracking would find nothing to close.
- The server watches for a password reset in a background task every 3 seconds, not a scheduled job, because each run of a job is recorded in `hassette.db`.
- If anything fails after the auth store opens at startup, including taking over the add-on's old token file, the store is closed again. An open store without that token would answer the paired integration with a 401, which makes it stop.
- When Supervisor doesn't confirm a replaced add-on token, hassette announces the old token again before dropping the new one. If that fails too, both work until a later announcement gets through, and pressing Replace again announces the same new token.
- The add-on token can be revoked like any other when the database is used outside the add-on, where nothing pairs with it.
- With `auth_enabled = false`, everyone counts as a trusted proxy does: no setup code, and no current password to change it.
- Wrong setup codes have no guess limit: it is 128 random bits.
- `invalid_token` is removed from the API's error codes, since a token is no longer sent in a request body.
- Generated API tokens start with `hassette_`.
- Saved logins go in the unversioned `hassette` user config folder, not `v0` beside the config, so they outlive a major release.
- `localhost` and `127.0.0.1` count as two servers for saved logins, because matching them would send a token by guesswork.
- `hassette login` and `logout` in `--json` mode print one document, like every other command.

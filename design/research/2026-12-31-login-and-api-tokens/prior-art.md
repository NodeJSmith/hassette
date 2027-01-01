---
topic: "Username/password login, first-account creation and API tokens in self-hosted apps"
date: 2026-12-31
status: Draft
---

# Prior Art: Login and API Tokens

Research for issue #4682. It revisits `design/specs/091-web-api-auth/design.md`, which rejected passwords and multiple revocable tokens.

## The Problem

Hassette has one generated token in a file. The browser login, the CLI and the Home Assistant integration all use it, so signing in means finding a file on the server, and replacing the token breaks every client at once. The question is how comparable apps create the first account on an unattended start, and how they separate a person's login from the tokens that scripts use.

## How We Do It Today

- The token comes from `web_api.auth_token`, else `<data_dir>/.web_api_token`, else it is generated (`src/hassette/web/auth/tokens.py`).
- The browser exchanges it for a stateless HMAC cookie keyed by the token (`src/hassette/web/auth/session.py`). An hour idle ends the session. Nothing can end one session alone.
- `trusted_proxies` peers skip the check; the add-on lists Supervisor's ingress address there.
- The add-on's `docker/addon/discovery_announce.sh` sends the token file's contents to Home Assistant on every start, which is how the integration pairs.
- Failed attempts are logged, never limited.

## Patterns Found

### Home Assistant-adjacent projects

#### Generate the admin password and print it in the log
- **Used by**: Frigate
- **How it works**: no users exist at startup, so create `admin` with a random password and log it. A config flag reruns it for recovery.
- **Strengths**: no claimable window, works unattended, recovery uses the same path. Also covers upgrades from a no-auth install.
- **Weaknesses**: password sits in logs; no forced change on first login; the reset flag keeps resetting until turned off.
- **Example**: FR `frigate/app.py` (`init_auth`)
- **Read**: Frigate: `frigate/app.py`

#### First visitor claims the server
- **Used by**: Home Assistant, Music Assistant
- **How it works**: an unauthenticated setup endpoint works until a user exists. MA adds a 15-minute window per start and a lock so only one concurrent claim wins.
- **Strengths**: the operator chooses the password; nothing to copy from logs.
- **Weaknesses**: on an unattended start a stranger can claim it. HA leaves that open indefinitely; MA shortens it, at the cost of a restart when missed.
- **Example**: https://github.com/music-assistant/server/pull/7410
- **Read**: HA: `components/onboarding/views.py`; MA: `controllers/webserver/controller.py`

#### Auth off until the operator supplies a credential
- **Used by**: Node-RED, ESPHome, Zigbee2MQTT, AppDaemon
- **How it works**: the credential comes from a settings file, env var or CLI flag. There is no account creation.
- **Strengths**: no setup flow, no reset flow, no password database.
- **Weaknesses**: open by default. Only ESPHome was seen to print a warning banner.
- **Example**: ESP `__main__.py` (`_warn_if_unprotected`)
- **Read**: Node-RED: `editor-api/lib/auth/users.js`, securing docs; ESPHome: `controllers/config/settings.py`, `__main__.py`; Z2M: `lib/extension/frontend.ts`; AppDaemon: `http.py`

#### A separate listener for ingress, not a header or proxy check on the main port
- **Used by**: ESPHome, Music Assistant, Frigate
- **How it works**: ingress connects to its own port that the host does not publish. ESPHome and MA also require the TCP peer to be the Supervisor (ESPHome also loopback). MA additionally reads `X-Remote-User-*` there. Frigate relies on the port not being mapped.
- **Strengths**: the direct port never needs a bypass rule; spoofed headers on it mean nothing.
- **Weaknesses**: two listeners. Frigate's internal port grants admin to anyone who can reach it.
- **Example**: MA `controllers/webserver/helpers/auth_middleware.py` (`is_request_from_ingress_proxy`)
- **Read**: ESPHome: `helpers/auth.py` (`ingress_peer_guard`), `device_builder.py`; MA: `auth_middleware.py`; Frigate: `frigate/api/auth.py` (`auth`), add-on `config.yaml`

#### Named long-lived tokens, separate from login sessions
- **Used by**: Home Assistant, Music Assistant
- **How it works**: a signed-in user names a token; it is shown once, listed and revocable on its own.
- **Strengths**: one leaked script token can be revoked alone; password changes need not touch scripts.
- **Weaknesses**: needs a token table and management UI. Neither offers per-token scopes in the UI (MA has a single-resource claim used internally).
- **Example**: MA `controllers/webserver/auth.py` (`create_long_lived_token`)
- **Read**: HA: `auth/__init__.py`, `components/auth/__init__.py`, developer docs; MA: `auth.py`

#### Integration gets its credential without the user typing a password
- **Used by**: Music Assistant
- **How it works**: add-on posts a token for a dedicated system user to Supervisor discovery, rotating it before expiry; the main port rejects that user. Standalone: browser redirect to MA's login, then exchange for a long-lived token.
- **Strengths**: add-on users do nothing on upgrade; HA never stores the password.
- **Weaknesses**: more moving parts. Discovery-only reauth produced an upgrade bug (core PR 159372). The server keeps that system token in plaintext to re-announce it.
- **Example**: MA `controllers/discovery/controller.py` (`_announce_to_homeassistant`)
- **Read**: MA: `discovery/controller.py`, `auth.py`; HA `components/music_assistant/config_flow.py`

The contrasting choice is Frigate's: the integration stores a username and password and logs in (FRI `custom_components/frigate/api.py`).

#### Migrating an install that had no auth
- **Used by**: Frigate, Music Assistant
- **How it works**: Frigate added an authenticated port and left the old one open. MA made auth mandatory on the same port: existing data is kept, the operator gets the setup page, ingress and add-on integration continue automatically, standalone integrations need reauth.
- **Strengths**: Frigate broke nothing on upgrade. MA ends in one secured state.
- **Weaknesses**: Frigate users could not close 5000 for about a year because the integration lacked auth. MA broke older HA versions and third-party clients on upgrade.
- **Example**: https://github.com/blakeblackshear/frigate/releases/tag/v0.14.0
- **Read**: Frigate: release notes, discussion 14162, issue 812; MA: 2.7.0 release notes, core issue 159339, mass_queue issue 74

#### Password hashing with no compiled dependency
- **Used by**: Frigate, Music Assistant
- **How it works**: `hashlib.pbkdf2_hmac("sha256")`, per-user salt, constant-time compare. Frigate 600,000 iterations (its comment cites OWASP), MA 100,000 and hashes off the event loop with a concurrency cap of 2.
- **Strengths**: standard library only.
- **Weaknesses**: weaker against GPU attack than memory-hard functions; CPU cost matters on small hosts.
- **Example**: FR `frigate/api/auth.py` (`hash_password`)
- **Read**: Frigate: `api/auth.py`; MA: `helpers/auth_providers.py`

### General self-hosted apps

#### 1. Claim protection: preset credential, or a secret printed to the log
- **Used by:** Portainer, Sonarr v5, Paperless (env), Uptime Kuma 3.0 beta (env), Pi-hole (random password, secondary)
- **How it works:** Env/flag credential creates the account at boot; otherwise a random setup token (Portainer) or random password (Sonarr v5) goes to the log, so only someone who can read logs can claim.
- **Strengths:** Works for unattended starts with no window.
- **Weaknesses:** Operator must read logs; the secret sits in log retention (hassette's own log viewer would need excluding, my inference).
- **Example:** PT api/http/security/setuptoken/setuptoken.go
- **Read:** Portainer: that file, cmd/portainer/main.go; Sonarr: S5 InitialUserService.cs; Paperless: manage_superuser.py; UK: server/initial-admin.ts; Pi-hole: secondary (sudosecurity blog).

#### 2. Open first-run page, first visitor wins
- **Used by:** Karakeep, Audiobookshelf, Jellyfin, Uptime Kuma 2.5, Gitea install, Paperless without env, Sonarr v4
- **How it works:** No account yet means anyone can create it.
- **Strengths:** No friction; still the most common.
- **Weaknesses:** Takeover race. Sometimes reopens (Jellyfin). No in-the-wild exploitation was confirmed for these seven.
- **Read:** KK apps/web/server/auth.ts; ABS server/Server.js; JF StartupController.cs + FirstTimeSetupHandler.cs; UK server/server.js `setup`; GT routers/install/install.go and docker/root/etc/s6/gitea/setup; PL adapter.py; S4 ConfigFileProvider.cs.

#### 3. High-entropy tokens: show once, store a fast hash, prefix, last-used
- **Used by:** Karakeep, Portainer, Gitea (Uptime Kuma shows once but uses bcrypt)
- **How it works:** Random secret, SHA-256 at rest, list shows name and last-used (throttled writes: Karakeep 10 min, Gitea 1 min, Portainer 60 s). Karakeep embeds a lookup id (`ak2_<keyId>_<secret>`); Gitea indexes the last eight characters.
- **Strengths:** Cheap per request; Karakeep and Gitea both moved away from slow hashes.
- **Weaknesses:** Expiry is often absent (Karakeep, Portainer); scopes only in Karakeep and Gitea.
- **Read:** KK packages/trpc/auth.ts; PT api/apikey/service.go, security/bouncer.go; GT models/auth/access_token.go.

#### 4. Ending sessions on password change by binding the session to the hash
- **Used by:** Django/Paperless (HMAC of hash), Sonarr v5 (security stamp), Uptime Kuma (digest inside JWT), Gitea (salt in session). Others revoke explicitly (Audiobookshelf, Jellyfin, Karakeep client flag) or by timestamp (Portainer).
- **Strengths:** A few lines, no revocation table, works with stateless cookies.
- **Weaknesses:** No per-session revoke. API tokens are untouched everywhere read.
- **Read:** django contrib/auth/__init__.py (5.2.20); S5 SecurityStampService.cs; UK server/model/user.js; GT services/auth/session.go.

#### 5. Host access is the password reset
- **Used by:** Uptime Kuma, Gitea, Portainer, Jellyfin, Sonarr v5, Paperless, Karakeep (SQL)
- **How it works:** A CLI command, helper container, log token or file PIN. Email only in Karakeep and Paperless, and only if SMTP is set up.
- **Read:** UK extra/reset-password.mts/js; GT cmd/admin_user_change_password.go; portainer/helper-reset-password README; JF DefaultPasswordResetProvider.cs; S5 AuthenticationService.cs; PL: secondary (Django built-in); KK docs/docs/06-administration/02-FAQ.md.

#### 6. Failed-attempt limiter, global or per account rather than per IP
- **Used by:** Audiobookshelf (global, failures only), Uptime Kuma (global), Paperless and Karakeep (IP plus account)
- **How it works:** ABS comments "Do not key on client IP headers"; in-memory counter.
- **Strengths:** Immune to header spoofing and to everything appearing as the proxy's address.
- **Weaknesses:** A global bucket lets an attacker lock out the operator.
- **Read:** ABS server/utils/rateLimiterFactory.js; UK server/rate-limiter.js; allauth app_settings.py; KK apps/web/server/auth.ts.

#### 7. CLI: paste a UI-created token into a 0600 file
- **Used by:** Karakeep, immich; optional in tea and gh
- **How it works:** No password handling in the CLI. Password exchange exists in tea (basic auth mints a named token) and Karakeep's `apiKeys.exchange` (browser extension, rate limited 10/15 min), not its CLI. Browser/device flow only in gh and tea (OAuth), both requiring an OAuth server.
- **Strengths:** Smallest to build. **Weaknesses:** manual copy step.
- **Read:** KK apps/cli/src/commands/auth.ts; IM packages/cli/src/commands/auth.ts; TEA modules/task/login_create.go; GH login.go.

## Comparison Tables

### Home Assistant-adjacent projects

| Project | 1. First account, unattended start | 2. API tokens | 3. Forgotten password | 4. Sessions |
|---|---|---|---|---|
| **Frigate** | Auth on by default. Creates `admin` with a random password and logs it at INFO. No claim page | None. Clients reuse the login JWT as a Bearer. Long-lived token request [#13297](https://github.com/blakeblackshear/frigate/issues/13297) open since 2024-08 | `auth.reset_admin_password: true`, restart, read log. Resets on every start while the flag stays on | Stateless JWT cookie, 24 h, refreshed in last 30 min. Logout only deletes the cookie. Password change or user delete invalidates |
| **Music Assistant** | `/setup` page, first visitor becomes admin, open 15 min after each start. Log prints the URL. Via ingress an HA admin can claim any time | UI/API, named, 1 year, no renewal, JWT shown at creation, SHA-256 hash in DB, revocable. Not for guests. Scope follows the user's role | **None documented.** Docs: "no way to recover them"; delete `auth.db`. An admin can reset other users | JWT plus DB row. 30 d sliding, 90 d cap. Revocable per token |
| **HA core** | Onboarding page, first visitor becomes owner. No token, no time limit in the code | Profile page or websocket. Named (unique per user), lifespan in days (UI: 10 years), shown once, token not stored (its signing key is). Unscoped. Revocable | `hass --script auth change_password <user> <new>`, or another admin | 30-min access token, 90-d sliding refresh token, listed and revocable |
| **Node-RED** | Auth off by default. `adminAuth` in `settings.js`, written by hand or `node-red admin init` | No UI. Static `tokens` list or a `tokens()` function in config, plaintext | Edit the hash in `settings.js` (`hash-pw`), restart | Opaque 128-byte token, 7 d, stored raw in `.sessions.json`, `/auth/revoke` |
| **ESPHome device builder** | Env/CLI `ESPHOME_USERNAME`/`ESPHOME_PASSWORD`. Unset = open, with a warning banner. Add-on: ingress only, public port not bound | None | Change the env var, restart. Old sessions are not revoked (`revoke_all` has no caller) | Opaque token, 30 d sliding, stored raw in a 0600 file, logout revokes |
| **Zigbee2MQTT** | Auth off by default. First-run onboarding server on `0.0.0.0:8080` is unauthenticated | One static `frontend.auth_token`, plaintext in YAML, no UI issuance | Read or edit the YAML | None. Token kept in browser localStorage, sent as `?token=` on the websocket |
| **AppDaemon** | Open unless `http.password` set in `appdaemon.yaml` | None. API takes the password itself (`x-ad-access` header or `?api_password=`) | Edit YAML | Cookie is a bcrypt hash of the password, 1 year, revocable only by changing the password |

| Project | 5. Login limits (default) | 6. Hashing | 7. CLI login | 8. HA ingress, direct port, HA integration |
|---|---|---|---|---|
| **Frigate** | Optional SlowApi string, **off** by default. Failures logged, one UI notice per burst | PBKDF2-SHA256, 600,000 iterations, stdlib. Min 12 chars | none found | Add-on ingress targets unauthenticated port 5000. Authenticated port is 8971. Integration stores a typed username/password (or a proxy Basic/Bearer value) |
| **Music Assistant** | On. Delays by username: 30 s after 3 failures, 60 after 6, 120 after 10, 300 after 15; 30-min window | PBKDF2-SHA256, 100,000, stdlib. Min 8 | No CLI. Device-code sign-in for keyboardless devices (8-char code, 10 min) | Second listener (8094) on the internal network; `X-Remote-User-*` trusted only from the Supervisor IP, users auto-created. Direct port shows setup/login. Integration: Supervisor discovery sends a system-user token; standalone uses a redirect to MA login, then swaps for a long-lived token; manual paste fallback |
| **HA core** | `ip_ban_enabled` true but threshold -1, so **no bans** by default. Failures raise a notification | bcrypt cost 12 (compiled) | none researched | Not applicable (HA is the gateway) |
| **Node-RED** | On, fixed: 5 per IP+user and 50 per user, per 10 min | bcrypt, cost 8 in `hash-pw`/`init`; `@node-rs/bcrypt` with pure-JS `bcryptjs` fallback | `node-red admin login`: username/password to `/auth/token`; saves the token response in `~/.node-red/.cli-config.json`, **no file mode set** (umask) | not researched |
| **ESPHome** | 10 failures in 5 min per IP locks 5 min | Unsalted SHA-256, in memory only (password never persisted) | none | Separate trusted site, peer allowlist (Supervisor, loopback), no auth. Public port unbound unless two opt-ins, then no auth at all. HA's integration builds its client from a URL only, no credential |
| **Zigbee2MQTT** | None | None (plaintext compare) | none | Add-on forces port 8099 for ingress, direct mapping null. No ingress special case in the code, so a set `auth_token` applies there too. HA link is MQTT |
| **AppDaemon** | None | bcrypt 12 for the cookie only; password compared with `==` | none | not researched |

### General self-hosted apps

| Project | 1. First account, unattended | 2. API tokens | 3. Forgot password | 4. Sessions | 5. Attempt limits | 6. Password hash | 7. CLI login | 8. Proxy skip |
|---|---|---|---|---|---|---|---|---|
| Karakeep | Open signup, first user is admin; no token or timeout | UI; shown once; SHA-256; named (unique), scoped, last-used; no expiry; `ak2_` | Email link (1 h), another admin, or SQL edit | DB, 30 d sliding; web client revokes others on change; API keys survive | **Off by default**; login 10/15 min per IP, 50/15 min per email | bcrypt 10 | Paste API key; `~/.config/karakeep/config.json` 0600; one server | None found (OAuth instead) |
| Audiobookshelf | Open `/init`, first caller creates root; **empty root password allowed** | UI (admin); shown once; signed JWT, nothing secret stored; named, expiry, active flag; lastUsedAt column never written | None found (gap) | 1 h access + 30 d rotating refresh, DB rows; change revokes others | 40 failures/10 min, **one global bucket** | bcrypt 8 | n/a | None found |
| Paperless-ngx | `PAPERLESS_ADMIN_USER/PASSWORD`, else open signup while no users and no documents | UI; one per user; **plaintext**, readable again from profile; no name, expiry, last-used, prefix | Email, or Django `changepassword` (not confirmed in its docs) | Server-side, 3 weeks; change kills others (Django), API token survives | allauth: 10/min per IP, 5/5 min per account; token endpoint 5/min | PBKDF2-SHA256, 1,000,000 | n/a (token endpoint takes password) | `Remote-User` header, opt-in, API opted in separately; no peer check |
| Sonarr v4 (stable) | Auth method defaults to **None**; UI shows a required-auth modal, API open until set | One key, plaintext in config.xml, handed to the web UI; regenerate only | not verified | Cookie 7 d sliding; change does not end sessions | **None** | PBKDF2-SHA512, 10,000 | n/a | `External` method; "disabled for local addresses" |
| Sonarr v5 | Forms by default; env username/password, else generated password in log | same single key | One-time token in log (15 min), or env reset token | Cookie 7 d sliding, security stamp ends sessions on change | 5 failures then 5 min lockout per IP | PBKDF2-SHA512, 220,000 | n/a | same |
| Jellyfin | Open setup wizard until completed; no token or timeout | UI (admin); **plaintext**, listed again; named, created date; no expiry, scope, prefix | PIN written to a file in the data dir, local network only, 30 min | Opaque tokens in DB, no expiry seen; change revokes others | Per-user lockout that disables the account; **off by default** in UserPolicy | PBKDF2-SHA512, 210,000 | n/a (Quick Connect device flow for clients) | None found in core |
| Uptime Kuma 2.5 | Open setup page, first caller wins; no token or timeout | UI; shown once; bcrypt; named, optional expiry, disable; no scope or last-used; `uk<id>_` | `npm run reset-password` in the container | JWT with **no expiry**; carries password-hash digest, so change revokes | 20/min, **global** | bcrypt 10 | n/a | "Disable auth" switch |
| Portainer | **Setup token in log** (`X-Setup-Token`) + 5 min lockout; or `--admin-password(-file)`, `--setup-token`, `--no-setup-token` | UI; shown once; SHA-256; description, last-used; no expiry or scope; `ptr_` | Helper container against the stopped DB | JWT 8 h default; logout revokes; change invalidates older tokens | 10 requests/1 s per IP, then 1 h ban | bcrypt default (10) | n/a | None found |
| Gitea | Open install page while `INSTALL_LOCK=false`; CLI `admin user create` | UI; shown once; SHA-256; named, scoped, expiry, last-used; no prefix | `gitea admin user change-password` | Server-side, 24 h, remember-me 31 d; change ends sessions | **None built in**; fail2ban documented | PBKDF2-SHA256, 50,000 (argon2/scrypt/bcrypt selectable) | tea: below | Header auth; **no peer check**, docs require the proxy to be the only route |
| tea | | | | | | | Password (mints token `<host>-tea`, all scopes), pasted token, or OAuth PKCE; PAT in config.yml 0600, OAuth token via keyring/file store; several logins | |
| immich CLI | | | | | | | `login <url> <key>`; `~/.config/immich/auth.yml` 0600; one server per config dir | |
| gh | | | | | | | Browser/device flow or `--with-token`; OS keyring, falls back to hosts.yml 0600; several hosts and accounts | |

## Libraries

Checked on PyPI and GitHub, 2026-12-31. The maintainer asked for known, respected packages over hand-written code.

- **argon2-cffi** 25.1.0: production/stable, active. Argon2id is OWASP's first choice. Compiled wheels cover amd64 and arm64, the only platforms hassette's images target; there is no armv7l wheel, which matters only for a bare install on 32-bit ARM.
- **limits** 5.8.0: production/stable, active; the engine under `slowapi`.
- **itsdangerous** 2.2.0: Pallets, stable; signed values with timestamps.
- **pwdlib** 0.4.2: a thin wrapper over argon2/bcrypt, marked beta. `argon2-cffi`'s own `PasswordHasher` covers one algorithm without it.
- **fastapi-users** 15.0.5: its README says maintenance mode, no new features. Built around email accounts; ready-made adapters are SQLAlchemy and Beanie, and hassette uses aiosqlite directly.
- **authx** 1.8.1: active, marked beta, built around JWTs.
- **keyring** 25.7.0: stable; needs an OS credential store, which containers and headless servers often lack. `gh` uses it with a 0600 file fallback.

## Hashing Without a New Dependency

- `hashlib.scrypt` is compiled in by CPython 3.12 and 3.14 (`PY_OPENSSL_HAS_SCRYPT` is defined unconditionally, `Modules/_hashopenssl.c` line 47); `hashlib.py` still imports it inside `try` with the note "requires OpenSSL 1.1+". Treat it as present on normal CPython builds. Behavior under a FIPS provider or `no-scrypt` OpenSSL: not verified.
- OWASP current scrypt settings (N, r, p): 2^17/8/1 (128 MiB), 2^16/8/2 (64), 2^15/8/3 (32), 2^14/8/5 (16), 2^13/8/10 (8). Argon2id is preferred (19 MiB, t=2, p=1); PBKDF2-HMAC-SHA256 600,000 for FIPS; bcrypt is "legacy only", work factor 10+.
- Trap, reproduced on local CPython 3.14.11: N=2^17, r=8, p=1 with default `maxmem` raises `ValueError: memory limit exceeded` (OpenSSL's 32 MiB default); passing `maxmem=2**28` works.
- The C code releases the GIL, so `asyncio.to_thread` keeps the loop free. Inference: 128 MiB per concurrent attempt makes a concurrency or rate limit on login matter on small hosts.
- `hashlib.pbkdf2_hmac` is the other stdlib option.
- argon2-cffi 25.1.0: needs `argon2-cffi-bindings` (compiled; 26.2.0 has x86_64/aarch64 manylinux and musllinux, macOS, Windows wheels, **no armv7l**). Default profile RFC 9106 low memory: 64 MiB, t=3, p=4.
- bcrypt 5.x: wheels include armv7l; raises `ValueError` over 72 bytes. hassette lists it only in the `dev` dependency group (`pyproject.toml:82`), so it is not a runtime dependency. hassette images are amd64 and arm64 only.

## Anti-Patterns

### Home Assistant-adjacent projects

- Credential file written with no mode (node-red-admin `.cli-config.json`, NRA `lib/config.js`).
- Sessions that survive a password change (ESPHome, persisted sessions with no `revoke_all` caller).
- Cookie that is a hash of the password, valid a year (AppDaemon).
- Token in the websocket URL and localStorage (Zigbee2MQTT).
- No recovery path for the only admin (Music Assistant).

### General self-hosted apps

- Skipping auth by client address: CVE-2026-30975 (Sonarr). Skipping by header with no peer check (Paperless, Gitea) relies wholly on network topology; see GHSA-72w4-hxqq-c256 (title only: header auth worked even when disabled for API).
- Trusting `X-Forwarded-For` for limiter keys (Karakeep GHSA-cv6g).
- A time window as the only claim protection (Portainer, two advisories).
- Sessions with no expiry or no revocation on password change (Uptime Kuma advisories).
- Plaintext tokens readable again (Paperless, Jellyfin, Sonarr).

## Where Projects Do Not Bother

### Home Assistant-adjacent projects

- Frigate: no native OIDC, "not looking to increase the surface area" (PR 23693); rate limit off by default; long-lived tokens unbuilt for over two years; logout does not invalidate the JWT.
- HA: no IP banning by default; no time limit or secret on onboarding.
- ESPHome: declined HA-credential login on the public port (issue 85, PR 180); the add-on "front door open" option is wholly unauthenticated; no tokens.
- Node-RED: unsecured by default, documented as suitable "if you are running on a trusted network".
- Zigbee2MQTT: cleartext token, no limits, open onboarding.
- Music Assistant: no password recovery.

### General self-hosted apps

- Brute force: Gitea (fail2ban), Sonarr v4 (none), Karakeep (off by default), Jellyfin (lockout off by default).
- Open setup: Uptime Kuma 2.x, Jellyfin, Audiobookshelf, Karakeep have nothing.
- Token expiry/scope: Portainer, Karakeep (no expiry), Sonarr, Jellyfin, Paperless.
- Portainer's GHSA-57hg states network exposure of an uninitialised instance is the operator's responsibility.
- Audiobookshelf permits a passwordless root account.

## Emerging Trends

### Home Assistant-adjacent projects

Both projects that added auth recently have since tightened or widened it: MA added the setup window (2026-11), passkeys, OIDC and device sign-in; Frigate's maintainers name long-lived tokens as planned and hold the line on OIDC.

### General self-hosted apps

- First-run protection is being added, mostly in 2026: Portainer setup token (July), Jellyfin wizard reopen fix (July/Sept), Sonarr v5 default auth (Oct), Uptime Kuma 3.0 env admin (beta). Open-installer advisories are appearing for smaller projects.

## Check of Design 091

### Home Assistant-adjacent projects

- **Unattended-start objection to passwords** holds against a plain wizard (HA's). It did not weigh Frigate's generated-password-in-log, which has no claim window and no claim page, and it predates MA's 15-minute window. MA's concurrent-claim handling is an `asyncio.Lock` plus a "has users" check.
- **"Password hashing... real new complexity"**: two peers use stdlib PBKDF2 in a few lines.
- **Multiple revocable tokens as "genuinely the norm"** (091 cites Nextcloud, Gitea, Grafana, Immich, not checked here): among these HA-adjacent projects only HA core and Music Assistant have them. Frigate, Node-RED, ESPHome, Zigbee2MQTT and AppDaemon do not.
- **No rate limiting** was argued from a 256-bit token. That argument does not cover user-chosen passwords; MA, ESPHome and Node-RED throttle login by default.
- **Ingress**: peers use a dedicated listener (plus a peer check in ESPHome and MA), where 091 relies on `trusted_proxies` on one port.

### General self-hosted apps

- "setup wizard is open to whoever reaches it first" for unattended starts: true of the open-page model, but 091 weighed only loopback-only + CLI claim. A log setup token or env credential closes the window.
- "unlike Portainer's assumption of an interactive first run": out of date. Portainer now ships a setup token and supports preset passwords for unattended installs.
- "Multiple, revocable tokens is the norm (Nextcloud, Gitea, Grafana, Immich)": holds for Gitea (checked); Karakeep, Portainer, Audiobookshelf, Uptime Kuma agree. Not universal: Sonarr has one key, Paperless one per user. Nextcloud and Grafana not checked.
- Non-goal "rate limiting protects nobody against a 256-bit token": sound for tokens, stops applying once a human password exists.
- The 091 addendum on proxy-dependent per-IP throttles matches the Karakeep advisory.

## Gaps

### Home Assistant-adjacent projects

- Frigate's web UI setup wizard: the docs say it offers account creation; I did not read the frontend. The backend still generates and logs the admin password first.
- Music Assistant and HA frontends were not read: "shown once" and HA's 10-year UI lifespan rest on the backend API shape and HA developer docs.
- Whether an MA password change revokes existing tokens: the change path I read calls no revoke, but I did not trace every subscriber. Not claimed either way.

### General self-hosted apps

- Audiobookshelf forgotten-root-password: grep of server/ and top-level JS for reset-password found nothing; wiki not searched.
- Paperless reset command: docs grep for `changepassword` matched only changelog noise.
- Sonarr v4 lockout recovery: not verified.
- Confirmed real-world takeover of one of these apps through its setup page: searched with exa, found advisories and user reports, no confirmed incident.
- Search tool: exa-search and `gh`; no WebSearch fallback needed.

## Relevance to Us

- 091's objection was to an open setup page on an unattended start. A secret in the log, or a credential preset in the environment, closes that window, and both are now common.
- Two uses that hassette's single token merges are separate in every app with UI-created tokens: a person's session, and a named token per script.
- Hassette stores more session machinery by hand than peers with server-side sessions need: cookie signing, renewal and expiry math.
- The add-on is the odd case. Ingress users never need an account, but the integration still needs a credential delivered through discovery. Music Assistant does this with a system-user token.
- Per-IP login limits are unreliable behind a proxy. Audiobookshelf and Uptime Kuma use one global bucket instead.

## Recommendation

- **First account:** no open setup page without a secret. Use a value from the log or a preset credential.
- **API tokens:** follow Karakeep, Portainer and Gitea: named, shown once, SHA-256 at rest, prefixed, with a last-used time. Expiry and scopes are optional; most peers lack one or both.
- **Hashing:** `argon2-cffi` with its default profile.
- **Password reset:** a CLI command run on the host.
- **CLI login:** store a token in a 0600 file. Pasting one is the smallest version; exchanging a password for a named token is what tea does.
- **Login limits:** one small limiter on failures, not keyed on forwarded headers.

No surveyed app shows that a full account system (email, roles, several users) is needed for one operator.

## Sources

### Home Assistant-adjacent projects

Read 2026-12-31 from shallow clones of default branches (dev branches, so some behavior may be unreleased). Search used `exa-search`; no fallback was needed.

Permalink bases used below (append the path):

| Key | Base |
|---|---|
| FR | https://github.com/blakeblackshear/frigate/blob/904f588536/ |
| FRI | https://github.com/blakeblackshear/frigate-hass-integration/blob/28191db6f6/ |
| FRA | https://github.com/blakeblackshear/frigate-hass-addons/blob/4561765d44/ |
| MA | https://github.com/music-assistant/server/blob/7efee7bf8a/music_assistant/ |
| HA | https://github.com/home-assistant/core/blob/fa6bf8a762/homeassistant/ |
| NR | https://github.com/node-red/node-red/blob/3d7a7c4b74/packages/node_modules/@node-red/ |
| NRA | https://github.com/node-red/node-red-admin/blob/a5ef43cc98/ |
| ESP | https://github.com/esphome/device-builder/blob/f8fff9a00c/esphome_device_builder/ |
| Z2M | https://github.com/Koenkk/zigbee2mqtt/blob/11eb3b11ec/ |
| WF | https://github.com/Nerivec/zigbee2mqtt-windfront/blob/59cc08b7ba/ |
| AD | https://github.com/AppDaemon/appdaemon/blob/77e8bd32d1/appdaemon/ |

All "Opened: yes" rows were read as code or full text unless noted.

| URL | Type | Opened | Key takeaway | Relevance |
|---|---|---|---|---|
| FR `frigate/api/auth.py`, `frigate/app.py`, `frigate/config/auth.py` | code | yes | Generated admin password, stateless JWT, limit off | first account, sessions |
| FR `docker/main/rootfs/usr/local/nginx/templates/listen.gotmpl`, `docs/docs/configuration/authentication.md` | code/docs | yes | 5000 unauthenticated, 8971 authenticated | ingress, migration |
| FRA `frigate/config.yaml` | code | yes | `ingress_port: 5000` | ingress |
| FRI `custom_components/frigate/api.py`, `config_flow.py` | code (grep + excerpts) | yes | typed credentials, login then Bearer | integration credential |
| https://github.com/blakeblackshear/frigate/releases/tag/v0.14.0 | release notes | yes | auth added on a new port, 5000 kept for compatibility | migration |
| https://github.com/blakeblackshear/frigate/discussions/14162 | discussion | yes | users must keep 5000 open for the integration | complaint |
| https://github.com/blakeblackshear/frigate/discussions/12994 | discussion | yes (search text) | integration could not use 8971 | complaint |
| https://github.com/blakeblackshear/frigate-hass-integration/issues/812 | issue | yes (search text) | 401s on media over 8971 for about eight months | complaint |
| https://github.com/blakeblackshear/frigate/issues/25025 | issue | yes (search text) | wants service token beside proxy auth | token demand |
| https://github.com/blakeblackshear/frigate/pull/23693 | PR | yes (search text) | maintainers refuse native OIDC, "not looking to increase the surface area" | non-goal |
| MA `controllers/webserver/{auth.py,controller.py,device_sign_in.py,README.md}`, `helpers/{auth_providers.py,auth_middleware.py}`, `controllers/discovery/controller.py` | code | yes (targeted sections) | see table | all |
| https://github.com/music-assistant/server/pull/7410 | PR | yes | 15-minute setup window, merged 2026-11; first version forced ingress-only setup | first account |
| https://github.com/music-assistant/server/releases/tag/2.7.0 | release notes | yes | mandatory auth for existing installs | migration |
| https://www.music-assistant.io/first-run/ | docs | yes | lost password means rebuild | reset |
| HA `components/music_assistant/config_flow.py` | code | yes (excerpts) | discovery token, redirect flow, manual fallback | integration |
| https://github.com/home-assistant/core/pull/159372 | PR | yes (search text) | add-on users were sent to a reauth they could not complete | migration bug |
| https://github.com/home-assistant/core/issues/159339 | issue | yes (search text) | older HA could not set up the integration after upgrade | migration complaint |
| https://community.home-assistant.io/t/how-to-edit-music-assistant-new-password/958334 | forum | yes | stuck reconnect loop after upgrade, fixed by a later beta | complaint |
| https://github.com/droans/mass_queue/issues/74 | issue | yes (search text) | third-party client broke on mandatory auth | complaint |
| HA `components/onboarding/views.py`, `components/http/ban.py`, `auth/__init__.py`, `auth/auth_store.py`, `auth/const.py`, `auth/providers/homeassistant.py`, `scripts/auth.py`, `components/auth/__init__.py` | code | yes (targeted) | see table | all |
| https://developers.home-assistant.io/docs/auth_api | docs | yes | long-lived tokens: 10 years, not stored | tokens |
| https://www.home-assistant.io/docs/locked_out/ | docs | yes (first part) | reset paths | reset |
| NR `editor-api/lib/auth/{tokens,strategies,users}.js`, `runtime/lib/storage/localfilesystem/sessions.js` | code | yes | limits, sessions | sessions, limits |
| NRA `lib/config.js`, `lib/commands/{login,hash}.js`, `lib/commands/init/index.js` | code | yes | CLI credential storage | CLI |
| https://nodered.org/docs/user-guide/runtime/securing-node-red | docs | yes | "By default, the Node-RED editor is not secured" | accepted risk |
| ESP `helpers/auth.py`, `controllers/auth.py`, `controllers/config/settings.py`, `device_builder.py`, `__main__.py` | code | yes | see table | all |
| https://github.com/esphome/device-builder/issues/85 and https://github.com/esphome/device-builder/pull/180 | issue/PR | yes | HA-credential login on the public port declined by design | non-goal |
| HA `components/esphome/coordinator.py` | code | yes | `ESPHomeDashboardAPI(url, session)` only | integration |
| Z2M `lib/extension/frontend.ts`, `lib/util/onboarding.ts`; WF `src/pages/LoginPage.tsx`, `src/websocket/WebSocketManager.ts` | code | yes | static token, open onboarding | all |
| https://www.zigbee2mqtt.io/guide/configuration/frontend.html | docs | yes | token "disabled by default, cleartext" | accepted risk |
| https://github.com/zigbee2mqtt/hassio-zigbee2mqtt (`zigbee2mqtt/config.json`) | code | yes | ingress on, direct port null | ingress |
| AD `http.py`, `models/config/http.py` | code | yes | password cookie | all |

### General self-hosted apps

Code read 2026-12-31. Permalinks use these prefixes (default-branch HEAD unless noted, so behavior may be newer than the last release):

- KK = https://github.com/karakeep-app/karakeep/blob/77ea55346c/
- ABS = https://github.com/advplyr/audiobookshelf/blob/e37e387a6a/
- PL = https://github.com/paperless-ngx/paperless-ngx/blob/f62b625981/
- S4 = https://github.com/Sonarr/Sonarr/blob/bc54afbdd0/ (`main`, stable v4)
- S5 = https://github.com/Sonarr/Sonarr/blob/47a64489a6/ (v5-develop, releases marked pre-release)
- JF = https://github.com/jellyfin/jellyfin/blob/208076efc5/
- UK = https://github.com/louislam/uptime-kuma/blob/5cd15a390b/ (tag 2.5.14, stable; 3.0.0-beta replaces auth with better-auth)
- PT = https://github.com/portainer/portainer/blob/8c2f716474/
- GT = https://github.com/go-gitea/gitea/blob/d47227c53d/
- TEA = https://gitea.com/gitea/tea/src/commit/397e6300ec/
- IM = https://github.com/immich-app/immich/blob/9fb8ce76f5/
- GH = https://github.com/cli/cli/blob/fea3a83c66/

Radarr was not read; Sonarr stands for that family only.

| URL | Type | Opened | Key takeaway | Relevance |
|---|---|---|---|---|
| KK packages/trpc/auth.ts, routers/apiKeys.ts, apps/web/server/{auth,clientIp}.ts, apps/cli | code | yes | UI-created scoped keys; SHA-256 (moved from bcrypt, `ak1` to `ak2`); password-for-key `exchange` endpoint for extension | Closest model for "tokens like karakeep" |
| https://github.com/karakeep-app/karakeep/security/advisories/GHSA-cv6g-rxx2-rxhr | advisory | yes | Per-IP limiter keyed on spoofable `X-Forwarded-For` gave unlimited guesses | Limiter keying |
| ABS server/{auth/*,utils/rateLimiterFactory.js,models/ApiKey.js,controllers/ApiKeyController.js,Server.js} | code | yes | Global limiter bucket on purpose; JWT API keys | Simple limiter design |
| PL src/paperless/{settings,adapter,auth,views}.py, management/commands/manage_superuser.py, docs/configuration.md | code/docs | yes | Env bootstrap; plaintext token | |
| django 5.2.20 hashers.py, contrib/auth/__init__.py; django-allauth app_settings.py; DRF authtoken/models.py | code | yes | Source of Paperless's iterations, limits, session invalidation, token storage | |
| S4/S5 src/NzbDrone.Core/Authentication, src/Sonarr.Http/Authentication | code | yes | v5 added everything v4 lacks | Retrofit |
| https://github.com/Sonarr/Sonarr/pull/9013 (merged 2026-10-09) | PR body | yes | Forms auth by default, generated password, lockout, more iterations | Dates the change |
| https://github.com/Sonarr/Sonarr/security/advisories/GHSA-h5qx-5hjf-7c9r (CVE-2026-30975) | advisory | yes | Auth bypass via "disabled for local addresses" behind a misconfigured proxy | Address-based trust |
| JF Startup/ApiKey/User controllers, DefaultPasswordResetProvider.cs, CryptographyProvider.cs, AuthenticationManager.cs | code | yes | Open wizard; file PIN reset | |
| https://github.com/jellyfin/jellyfin/pull/17369 (merged 2026-07-21) | PR body | yes | Cleared wizard flag reopened unauthenticated admin setup | "Is it claimed?" must derive from the account, not only a flag |
| https://github.com/jellyfin/jellyfin/issues/9435 | issue | yes | Users report wizard reappearing; closed not planned | Incident report, cause unconfirmed |
| UK server/{server.js,auth.js,rate-limiter.js,model/*,socket-handlers/api-key-socket-handler.js}, extra/reset-password.js | code | yes | As in table | |
| https://github.com/louislam/uptime-kuma/security/advisories/GHSA-g9v2-wqcj-j99g and GHSA-88j4-pcx8-q4q3 | advisory | yes | Sessions survived password change; first fix was partial | Question 4 |
| https://github.com/louislam/uptime-kuma/issues/8165 , /7491 , /7490 | issues | yes | 8165 (first-run claim) auto-closed for template; 7491 about the visible page is open as feature request | Where they do not bother |
| https://github.com/louislam/uptime-kuma/blob/master/server/initial-admin.ts (3.0 beta) | code | yes | Adds `UK_INITIAL_ADMIN_USERNAME/PASSWORD` | Trend |
| PT setuptoken.go, adminmonitor, apikey/service.go, rate_limiter.go, jwt.go, auth handler | code | yes | Token + timeout | |
| https://github.com/portainer/portainer/security/advisories/GHSA-x626-fcwx-f5pc (2026-07) | advisory | yes | 5-minute window alone was rated High; setup token added in 2.39.4 / 2.43 | **Why a protection was added** |
| https://github.com/portainer/portainer/security/advisories/GHSA-57hg-3pv9-jf7g (2026-12) | advisory | yes | The timeout lockdown was bypassable with absolute-form request targets | Timeouts are fragile; token held |
| https://docs.portainer.io/faqs/installing/setup-token | docs | yes | Recommends preset admin password for unattended installs | |
| GT models/auth/access_token.go, modules/auth/password/hash, services/auth/session.go, custom/conf/app.example.ini, routers/install | code | yes | | |
| https://github.com/go-gitea/gitea/issues/3850 | issue | yes (last comments) | Brute-force protection left to fail2ban | Where they do not bother |
| TEA cmd/login/add.go, modules/task/login_create.go, modules/config | code | yes | | |
| IM packages/cli/src/{commands/auth.ts,utils.ts,index.ts} | code | yes | | |
| GH pkg/cmd/auth/login/login.go, internal/config/config.go; go-gh pkg/config/config.go | code | yes | | |
| https://sudosecurity.org/self-hosted-first-run-setup-admin-takeover/ (2026-12-19) | blog, own tests | yes | Uptime Kuma open, Portainer token, Pi-hole random password | Independent check |
| https://github.com/WWBN/AVideo/security/advisories/GHSA-2f9h-23f7-8gcx ; GHSA-h27v-ph7w-m9fp (nginx-ui, CVE-2026-42221); GHSA-8fq5-jv7q-7vhc (TastyIgniter); clusterzx/paperless-ai GHSA-qgr5-7f3c-qqm3 | advisories | **no** (search excerpts only) | Open first-run installers are now reported as vulnerabilities | Trend |
| https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html (markdown source) | standard | yes | See hashing section | |
| CPython Modules/_hashopenssl.c, Lib/hashlib.py, Doc/library/hashlib.rst (3.12, 3.14) | code/docs | yes | scrypt availability, maxmem | |
| PyPI JSON for argon2-cffi, argon2-cffi-bindings, bcrypt; argon2 profiles.py; bcrypt README | primary | yes | Wheels and defaults | |

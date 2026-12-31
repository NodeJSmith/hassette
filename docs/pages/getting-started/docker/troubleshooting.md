# Docker Troubleshooting

Each section below covers one symptom. Jump to the one that matches your situation.

## Container Keeps Restarting

The container starts, then stops and restarts every few minutes. Check the logs first:

```bash
--8<-- "pages/getting-started/docker/snippets/ts-check-logs.sh"
```

If the logs show a "HASSETTE CAN'T START" banner, Hassette hit an error it can't recover from by retrying: a configuration error, a dependency conflict, or a damaged image. It shows the same banner when an install times out or can't reach the package index, which a later retry can clear by itself. The banner states what failed and the remedy:

```text
─────────────────────────────────────────────────────────
  HASSETTE CAN'T START: the configuration is invalid (see above)

  Fix the setting named above (in its file or your compose environment), then run:
  docker compose up -d --force-recreate hassette

  Retrying in 300s (HASSETTE_DOCKER_RETRY_DELAY; 0 exits at once).
─────────────────────────────────────────────────────────
```

The container stays up showing the banner for the retry delay, then exits, and Docker restarts it. The wait keeps Docker from looping on the error (and repeating a dependency install). Set `HASSETTE_DOCKER_RETRY_DELAY` in the compose `environment:` block: the default is 300 seconds, and `0` exits at once.

After a config fix, run `docker compose up -d --force-recreate hassette`, whether you edited the compose file's `environment:` block or a file under `./config`. Without `--force-recreate`, Compose leaves the container alone unless the compose file or the image changed, so an edit under `./config` waits for the next retry. `docker restart` picks up an edit under `./config` but keeps the old environment, so it can't apply a compose change.

A config error includes a missing token and unknown settings. If you copied settings from an older version or a tutorial, a retired name such as `HASSETTE__APP_DIR` or `HASSETTE__INSTALL_DEPS` triggers it — see [Upgrading](../../operating/upgrading.md#config-paths-and-unknown-keys).

**Missing token.** The banner follows `HA token is required for server startup`. Hassette reads `HASSETTE__TOKEN` from `/config/.env` inside the container — that's the `./config/.env` file on your host. Open your `config/.env` file and confirm the line is present:

```
HASSETTE__TOKEN=your_long_lived_token_here
```

**No banner, but no connection.** An unreachable Home Assistant does not restart the container. Hassette stays up and retries in place, logging an ERROR line that starts with `Cannot reach Home Assistant` and ends with a hint to check `base_url`. Every 5 minutes after that, it logs a `still unreachable after` ERROR with the same hint. If those keep coming, check these two:

**Wrong base URL.** `HASSETTE__BASE_URL` must point to Home Assistant's HTTP interface. Use `http://homeassistant:8123` when HA runs as a container on the same Docker network (for example, in the same compose file); otherwise use your HA instance's IP address. Match the scheme to the URL you use for HA in your browser — `http://` or `https://`. Using `https://` when HA serves plain HTTP causes a connection failure.

**Network not reachable.** If the URL looks correct, test the connection from inside the container (substitute your `HASSETTE__BASE_URL` and token values from your `config/.env`):

```bash
--8<-- "pages/getting-started/docker/snippets/ts-curl-ha.sh"
```

A healthy response looks like `{"message": "API running."}`. An empty response or connection error means the container can't reach HA on that address.

## "Connected" But Apps Don't Load

Hassette reports a successful connection in the logs, but your apps never initialize.

**App missing from `hassette.toml`.** Hassette runs only the apps that have a `[hassette.apps.<key>]` section. At startup it warns about each app class it finds in the apps directory without one:

```bash
--8<-- "pages/getting-started/docker/snippets/ts-grep-unconfigured.sh"
```

The warning includes the section to add. See [App Configuration](../../core-concepts/apps/configuration.md).

**Apps directory missing or empty.** Hassette looks for apps in `apps/` inside the config directory, `/config/apps` in the container, and logs `Apps directory: <path>` at startup. It warns when that directory doesn't exist, or when it holds no apps and `hassette.toml` lists none. When `hassette.toml` lists an app whose file isn't there, the log shows `Failed to load app` with `Module path does not exist`. Verify the files are there:

```bash
--8<-- "pages/getting-started/docker/snippets/ts-ls-apps.sh"
```

If this returns an empty directory or an error, check that your apps are in `./config/apps` on the host and that `docker-compose.yml` mounts `./config:/config`.

If your compose file still mounts `./apps:/apps` from an earlier version, Hassette ignores that directory, and the log shows one of those messages for `/config/apps`. Move the files into `./config/apps/` and remove the `./apps:/apps` line. To keep the separate mount instead, add `- HASSETTE__APPS__DIRECTORY=/apps` to the compose `environment:` block.

**Syntax error in an app file.** A Python syntax error prevents that app from loading. Scan the logs for errors:

```bash
--8<-- "pages/getting-started/docker/snippets/ts-grep-errors.sh"
```

Look for a `SyntaxError` or `ImportError` with a file path. Fix the error in that file, press **Reload changed** on the apps page, then check the logs again to confirm the error is gone. If the file belongs to a package installed from outside the apps directory, run `docker compose restart hassette` instead, which [reinstalls it](dependencies.md).

## Dependencies Won't Install

Your app imports a third-party package, but Hassette reports an `ImportError` at startup.

The steps below are for `requirements.txt`. If you use `pyproject.toml` with a `uv.lock`, look for the `project install:` lines in `docker compose logs hassette`, which say whether it ran or why it was skipped. See [Using pyproject.toml](dependencies.md#using-pyprojecttoml).

The container's start script, not Hassette, installs from `requirements.txt`, and only when `HASSETTE_DOCKER_INSTALL_DEPS=1` is set in the compose `environment:` block. The name has a single underscore after `HASSETTE` because the start script reads it, while the double-underscore `HASSETTE__` namespace belongs to Hassette settings. Check your `docker-compose.yml`:

```yaml
--8<-- "pages/getting-started/docker/snippets/ts-install-deps-env.yml"
```

If the variable is set, confirm `requirements.txt` is readable inside the container. The start script installs each `requirements.txt` it finds up to five levels deep under the config directory, skipping hidden directories and anything an ignore file excludes. It also scans the apps directory when that's mounted outside the config directory. `./config/requirements.txt` is the usual place:

```bash
docker compose exec hassette ls /config/requirements.txt
```

Then check whether the install ran at startup:

```bash
--8<-- "pages/getting-started/docker/snippets/ts-dep-install-logs.sh"
```

If you see `requirements install: disabled`, `HASSETTE_DOCKER_INSTALL_DEPS` was not picked up or was not set to exactly `1`. If you set it to `true`, `yes` or `on`, the log also shows a warning that the value isn't recognized. Run `docker compose down && docker compose up -d` to reload the environment — `down` stops and removes the container (data in your mounted volumes is safe), and `up -d` recreates it from the current compose file.

## Can't Access the Web UI

You navigate to `http://your-host:8126` and get a connection refused error.

The port is not published unless your `docker-compose.yml` includes a `ports:` mapping for the Hassette service:

```yaml
services:
  hassette:
    ports:
      - "8126:8126"
```

If the port is listed but you still get connection refused, check the bind address. `"127.0.0.1:8126:8126"` only accepts connections from the host machine itself. Use `"8126:8126"` to accept connections from other devices on your network, like your phone.

After updating `docker-compose.yml`, run `docker compose up -d` to apply the change.

## Changes to Apps Don't Take Effect

You edit an app file on disk, but Hassette continues running the old version.

Automatic reloads are blocked in production mode by default. The **Reload** button restarts an app on the code already loaded, so it doesn't pick up edits either. Press [**Reload changed**](../../web-ui/manage-apps.md#reload-changed) on the apps page to load your changes, or run [`hassette app reload --changed`](../../cli/commands.md#hassette-app-reload-changed) from the CLI.

To apply every edit as you save it, set `allow_reload_in_prod = true` under `[hassette]` in your `hassette.toml` (in your `config/` directory), then run `docker compose restart hassette`. File watching itself is already on by default.

Each saved change to app code then restarts the apps that use the file. An edit to a package outside the apps directory still needs `docker compose restart hassette`. See [When Code Edits Take Effect](../../web-ui/manage-apps.md#when-code-edits-take-effect).

## Dashboard or API Returns 401 After Upgrading

**Symptom:** After upgrading to a newer Hassette version, the web UI shows a login screen — or a script that used to work now gets HTTP 401 — where no credential was needed before.

**Cause:** This is intentional, not a regression. Hassette now requires a credential for `/api/*` routes by default. The health probes and the login endpoint stay open. On the first restart after upgrading, with no `HASSETTE__WEB_API__AUTH_TOKEN` configured and no existing token file, Hassette generates a token, writes it to the token file, and logs one line naming that file — closing a real security gap where any peer on the network could reach mutation endpoints (start/stop/reload apps, trigger jobs) with no credential at all.

**Fix:** Read the token directly from the token file inside the container:

```bash
--8<-- "pages/getting-started/docker/snippets/read-web-api-token.sh"
```

Paste it into the login screen at `http://your-host:8126`, or attach it as `Authorization: Bearer <token>` for scripts.

To confirm a token was generated in the first place, the logs work — but only to confirm, not to retrieve the value:

```bash
--8<-- "pages/getting-started/docker/snippets/ts-grep-token.sh"
```

This shows a line like `Generated new web API auth_token, written to /data/.web_api_token. Open http://127.0.0.1:8126 to log in.` It names the file the token was written to, but never prints the token itself. The address in it works only on the machine running Docker. From another device, use that machine's address.

To pin a token of your own choosing instead of the generated one, set `HASSETTE__WEB_API__AUTH_TOKEN` in `config/.env` and restart. The `hassette` CLI doesn't read that setting, so give it the token separately, for example with `HASSETTE__CLI__AUTH_TOKEN`. See [CLI Configuration](../../cli/configuration.md#web-api-token).

## Hassette Restarts Whenever Home Assistant Goes Down

**Symptom:** Hassette keeps restarting in a loop whenever Home Assistant restarts or goes offline, even though Hassette itself is healthy.

**Cause:** Your `docker-compose.yml` has a `healthcheck:` pointed at `/api/health/ready`, and a tool such as `willfarrell/autoheal` restarts unhealthy containers. That endpoint returns HTTP 503 when Hassette can't reach Home Assistant, so every HA outage, including a routine HA restart, marks the container unhealthy and the tool restarts it. Docker and Compose don't restart an unhealthy container on their own, so without such a tool, look at [Container Keeps Restarting](#container-keeps-restarting) instead.

**Fix:** Point your healthcheck at `/api/health/live` instead. The liveness endpoint returns 200 whenever the Hassette event loop can respond, regardless of Home Assistant connectivity. Only a true process failure — Hassette itself crashed or stopped responding — makes a liveness probe fail.

```yaml
--8<-- "pages/getting-started/docker/snippets/ts-healthcheck-live.yml"
```

If a reverse proxy or load balancer needs to know when Hassette is fully connected, point it at `/api/health/ready` — but keep that endpoint out of any healthcheck that triggers restarts. See [Configure Health Checks](../../web-ui/health-endpoints.md) for the full reference.

## Getting Help

If none of the above resolved your issue:

- Search [GitHub Issues](https://github.com/NodeJSmith/hassette/issues) for your error message. Someone may have hit the same thing.
- Open a new issue with your `docker compose logs hassette` output and your `docker-compose.yml` (redact your token).

For problems not specific to Docker (app logic, bus subscriptions, scheduler behavior), see the main [Troubleshooting](../../troubleshooting.md) page.

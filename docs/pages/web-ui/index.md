# Web UI

The web UI shows app health, handler invocation history (a handler is a function your app runs when a Home Assistant event occurs), structured logs, and system configuration.

![Apps page](../../_static/web_ui_apps.png)

## Opening the Web UI

The web UI is always on. Open your browser to:

```
http://<host>:8126/
```

A fresh Hassette install shows empty tables and zero counts until automations run and handlers fire. As your apps react to Home Assistant activity, the tables fill in with timing data, log entries, and run history.

The default bind address is `0.0.0.0:8126`. The `host` and `port` fields under `[hassette.web_api]` in `hassette.toml` control the bind address.

The first visit asks you to create the server's account, with a code from Hassette's startup output. After that, it asks for your username and password. [Sign-in and API Tokens](sign-in.md) covers the account, tokens for scripts, forgotten passwords, and running behind a proxy with its own login.

Hassette answers any request with a body over 64 KiB with HTTP `413`. No endpoint accepts one that large.

## Serving under a sub-path

The UI can live under a path on your proxy, like `https://example.com/hassette/`,
instead of at the root of its own host. Skip this section if you open Hassette
at its own address, like `http://<host>:8126/`. The Home Assistant add-on works
this way out of the box: its sidebar panel goes through HA ingress, which needs
no setup.

For your own reverse proxy, three things make it work:

- **The proxy strips the prefix.** Hassette receives `/apps`, not `/hassette/apps`.
- **The proxy sends `X-Forwarded-Prefix`** with the prefix it stripped, on every
  request. Hassette uses it to point the page's links, API calls, and WebSocket at
  the prefix. Replace it (or clear it) unconditionally, so a value a browser sends
  can't pass through; a request carrying the header twice gets the
  [error page](#sub-path-errors).
- **The proxy is listed under `trusted_proxies`**, with `auth_enabled` left on.
  From any other peer, Hassette never trusts or parses the header's value and
  serves the [error page](#sub-path-errors) instead of the UI. Trusting the proxy also skips
  [Hassette's own login](sign-in.md#trusted-proxies), so put the login at the
  proxy.

=== "nginx"

    ```nginx
    --8<-- "pages/web-ui/snippets/subpath-nginx.conf"
    ```

=== "Traefik"

    ```yaml title="dynamic configuration"
    --8<-- "pages/web-ui/snippets/subpath-traefik.yml"
    ```

```toml title="hassette.toml"
--8<-- "pages/web-ui/snippets/subpath-trusted-proxies.toml"
```

The examples assume Hassette and the proxy run as Docker Compose services named
`hassette` and `nginx`, so each reaches the other by service name. Swap in your
own hostnames or IPs.

!!! warning "These examples add no login"
    Because the proxy is trusted, Hassette asks for no login on any
    request the proxy forwards. Anyone who can reach the proxy can use the UI
    until you add a login there, such as a
    [forward-auth layer](sign-in.md#trusted-proxies).

When it works, `https://example.com/hassette/` opens the dashboard, and its
links and live updates stay under `/hassette/`.

If the setup is off, the page names the problem and the setting to change instead
of loading blank: a proxy missing from `trusted_proxies`, `auth_enabled` turned
off, or a prefix that isn't a plain path like `/hassette` or `/tools/hassette`.
Hassette also logs a warning, naming the peer's address, the first time each
problem occurs for each peer.
{: #sub-path-errors }

When the session in front of Hassette ends, such as an expired Home Assistant
ingress session or a lapsed proxy sign-in, the UI shows a session-expired page.
Its **Reload** button reloads the whole page, so Home Assistant or the proxy can
start a new session.

![Session-expired page with a Reload button](../../_static/web_ui_session_expired.png)

## Configuration

??? "Configuration quick reference"

    | Setting | Type | Default | Description |
    |---------|------|---------|-------------|
    | `[hassette.web_api] host` | string | `"0.0.0.0"` | Bind host |
    | `[hassette.web_api] port` | int | `8126` | Bind port |
    | `[hassette.web_api] auth_enabled` | bool | `true` | Whether the web UI and API need a [login or a token](sign-in.md) |
    | `[hassette.web_api] trusted_proxies` | tuple | `()` | IPs, CIDRs, or hostnames [let in with no login](sign-in.md#trusted-proxies) |
    | `[hassette.web_api] cors_origins` | tuple | `("http://localhost:3000", "http://localhost:5173")` | Allowed CORS origins |

    See [Global Settings](../core-concepts/configuration/index.md) for the full reference.

## Layout

Every page has a sidebar, a top bar, and **Jump to**.

The **sidebar** holds the pages: Apps, Logs, Config, Diagnostics, and Account. Counts of dropped telemetry events and failed error handlers appear below them when there are any. The light and dark switch is beside the Hassette name at the top. The Hassette version and when it started are on Diagnostics.

![Sidebar](../../_static/web_ui_detail_sidebar.png)

The **top bar** holds the time range (Since restart, 1h, 24h, 7d), which scopes all history views, and the **Jump to** button. Config, Account, and an app's Config and Code tabs have no time range, since nothing on them depends on it. Below a top-level page, the start of the bar shows the way back.

![Top bar](../../_static/web_ui_detail_status_bar.png)

At the end of the bar, a dot shows the connection. It's green while everything is connected, and has words beside it otherwise. Selecting it opens Diagnostics.

| It says | What it means |
|---|---|
| Nothing, with a green dot | The browser is connected to Hassette, and Hassette is connected to Home Assistant |
| No Home Assistant | Hassette isn't connected to Home Assistant |
| Connecting... | The browser is making its first connection to Hassette |
| Reconnecting to Hassette..., Not connected to Hassette, or Can't reach Hassette | The browser has lost or can't reach Hassette, so the page may be out of date |

**Jump to** opens from the top bar, or with Ctrl+K (Cmd+K on macOS). With nothing typed, it lists the pages and these actions: reload changed apps, reload all apps, and open the docs. Reloading all apps asks first. A search finds apps and their instances, handlers, scheduled jobs, and the entities that apps called. **Enter** picks the first match and **Esc** closes the list. An entity shows how many calls it got in the selected time range, and picking it opens Apps with only those calls listed.

![Jump to](../../_static/web_ui_detail_jump_to.png)

On a phone, the sidebar becomes a header. The light and dark switch and the connection dot stay in it. The menu button opens the pages, and the search icon opens Jump to.

**Alert banners** appear below the top bar when something needs attention:

- A red banner says when Hassette rejected the last config edit. The Config page says so in its headline instead.
- An amber banner says when Hassette can't read its history: its health check against the database failed, so the file is unreachable, locked, or unresponsive, and what the page shows may be missing or old. The cause is in Hassette's log, in a `Telemetry health check failed` warning. Diagnostics says so in its headline instead.

Apps that failed are on the [Apps page](manage-apps.md), whose headline names them.

## Pages

- **[Sign-in and API Tokens](sign-in.md)**: create the account, make tokens for scripts, reset a password
- **[Manage Apps](manage-apps.md)**: start, stop, and reload apps; check health and status
- **[Debug a Failing Handler](debug-handler.md)**: find why a handler is not firing or is throwing errors
- **[Execution Detail](execution-detail.md)**: trigger, calls, logs and traceback of one run
- **[Read and Filter Logs](logs.md)**: search, filter, and stream logs in real time
- **[Inspect Configuration and Code](inspect-config-code.md)**: view global and per-app config, read app source
- **[Check Framework Health](diagnostics.md)**: see whether Hassette itself is working, what happened to it, and what it lost
- **[Configure Health Checks](health-endpoints.md)**: choose the right endpoint for restart automation, traffic routing, or monitoring

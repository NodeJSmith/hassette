# Web UI

The web UI shows app health, handler invocation history (a handler is a function your app runs when a Home Assistant event occurs), structured logs, and system configuration.

![Apps page](../../_static/web_ui_apps.png)

## Enabling and Accessing

The web UI is enabled by default. Open your browser to:

```
http://<host>:8126/
```

The default bind address is `0.0.0.0:8126`. The `host` and `port` fields under `[hassette.web_api]` in `hassette.toml` control the bind address.

!!! note "Authentication is on by default"
    Hassette requires a credential for every `/api/*` route except
    `GET /api/health/live`, `GET /api/health/ready`, and
    `POST /api/auth/session`, which stay reachable without one. A peer listed
    under `trusted_proxies` is the other exception — it reaches every
    `/api/*` route without a credential, as long as it sends no
    `Authorization` header. On first start with no token configured, Hassette
    generates one, writes it to `web_api.token_file` (default
    `<data_dir>/.web_api_token`, mode `0600`), and logs the file's location
    once; the token itself is never logged.
    [`data_dir`](../core-concepts/configuration/index.md#data-directory-and-upgrades)
    is `/data` in Docker and depends on the platform elsewhere. Open the dashboard and paste
    the generated token into the login screen, or send it as
    `Authorization: Bearer <token>` from a script. The `hassette` CLI doesn't
    find this token by itself: set `cli.token_file` to the same file once, as
    [CLI Configuration](../cli/configuration.md#web-api-token) describes.

    Setting `host = "127.0.0.1"` under `[hassette.web_api]` adds an extra layer
    for local-only access, but it isn't what stops an unauthenticated peer from
    reaching the API — the token does that regardless of bind address.

    Hassette caps every HTTP request body at 64 KiB. Oversized requests
    receive HTTP `413` (code `body_too_large`, see
    [API Error Responses](api-errors.md)) before route handling, while health checks and the
    WebSocket connection are unaffected. The cap matters most on
    `POST /api/auth/session`, the one route that takes a request body with no credential:
    without it, an unauthenticated peer could make Hassette buffer an
    arbitrarily large body before the token is ever compared. No endpoint
    accepts a payload near that size, so the cap is not configurable.

    Running a reverse proxy in front of Hassette — Caddy, Traefik, nginx, or
    the Home Assistant add-on's own ingress proxy — and listing its address
    under `trusted_proxies` relocates trust to that proxy: Hassette skips its
    own token check for requests from that peer. The Caddyfile below is a
    bare proxy hop and adds no login by itself — pair it with a forward-auth
    layer such as Authelia or tinyauth (or the add-on's own ingress auth) to
    put a login prompt at the gateway instead of Hassette's token:

    ```caddyfile title="Caddyfile"
    --8<-- "pages/web-ui/snippets/reverse-proxy-caddy.txt"
    ```

    ```toml title="hassette.toml"
    --8<-- "pages/web-ui/snippets/trusted-proxies.toml"
    ```

    `trusted_proxies` matches only the raw peer address of the request — never
    a client-suppliable header like `X-Forwarded-For` — so a bad actor on the
    same network can't spoof their way past it.

    Hostname entries resolve through DNS at startup and again every five
    minutes. A hostname that doesn't resolve yet doesn't block startup, which
    covers a Compose service that starts after Hassette. Hassette logs a
    warning and trusts no peer for that entry until a later lookup succeeds.
    After that, a failed lookup keeps the last addresses that resolved. A
    malformed entry, or one matching every address (`0.0.0.0/0`, `::/0`),
    stops startup instead.

    Peer trust covers only requests that send no `Authorization` header. A
    request carrying that header is always validated against the token,
    even from a trusted peer, and a wrong or malformed header gets a 401
    (code `not_authenticated`, see [API Error Responses](api-errors.md)) rather
    than falling back to the peer match. Both mechanisms therefore work on the
    same host: a browser arrives through the gateway with no `Authorization`
    header and is admitted by the peer match, while the CLI presents its bearer
    token and Hassette checks it.

    A gateway with a browser login usually rejects the `hassette` CLI's bearer
    token instead of passing it through — see [CLI Configuration: letting CLI
    traffic through a reverse proxy](../cli/configuration.md#letting-cli-traffic-through-a-reverse-proxy)
    for the additional route that lets both coexist.

The UI can be disabled independently while the REST API stays active:

```toml title="hassette.toml"
--8<-- "pages/web-ui/snippets/disable-ui.toml"
```

!!! note "First run"
    A fresh Hassette install shows empty tables and zero counts until automations
    run and handlers fire. As your apps react to Home Assistant activity, the
    tables fill in with timing data, log entries, and run history.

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
  Hassette's token check for it (see the note above), so put the login at the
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
    Because the proxy is trusted, Hassette skips its token check for every
    request the proxy forwards. Anyone who can reach the proxy can use the UI
    until you add a login there, such as the forward-auth layer described in
    the authentication note above.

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
    | `[hassette.web_api] run` | bool | `true` | Enables the web API service (REST API + UI backend) |
    | `[hassette.web_api] run_ui` | bool | `true` | Serves the web UI (requires `run = true`) |
    | `[hassette.web_api] host` | string | `"0.0.0.0"` | Bind host |
    | `[hassette.web_api] port` | int | `8126` | Bind port |
    | `[hassette.web_api] auth_enabled` | bool | `true` | Requires a credential for every `/api/*` route except the two health endpoints, `POST /api/auth/session`, and requests from a `trusted_proxies` peer that send no `Authorization` header |
    | `[hassette.web_api] auth_token` | string | *(generated)* | Bearer token; generated and persisted to `token_file` when unset |
    | `[hassette.web_api] token_file` | path | `<data_dir>/.web_api_token` | Where the server reads and writes its generated token. Ignored, with a warning, when `auth_token` is set |
    | `[hassette.web_api] trusted_proxies` | tuple | `()` | IPs, CIDRs, or hostnames exempt from the token check when the request sends no `Authorization` header |
    | `[hassette.web_api] session_ttl` | int | `3600` | Seconds before an *idle* browser session cookie expires; an actively used session is renewed past the halfway mark and never interrupted |
    | `[hassette.web_api] cors_origins` | tuple | `("http://localhost:3000", "http://localhost:5173")` | Allowed CORS origins |
    | `[hassette.web_api] ui_hot_reload` | bool | `false` | Live-reload on static file changes |

    See [Global Settings](../core-concepts/configuration/index.md) for the full reference.

## Layout

Every page has a sidebar, a top bar, and **Jump to**.

The **sidebar** holds the pages: Apps, Logs, Config, and Diagnostics. Counts of dropped telemetry events and failed error handlers appear below them when there are any. The light and dark switch is beside the Hassette name at the top. The Hassette version and when it started are on Diagnostics.

![Sidebar](../../_static/web_ui_detail_sidebar.png)

The **top bar** holds the time range (Since restart, 1h, 24h, 7d), which scopes all history views, and the **Jump to** button. Config and an app's Config and Code tabs have no time range, since nothing on them depends on it. Below a top-level page, the start of the bar shows the way back.

![Top bar](../../_static/web_ui_detail_status_bar.png)

At the end of the bar, a dot shows the connection. It's green while everything is connected, and has words beside it otherwise. Selecting it opens Diagnostics.

| It says | What it means |
|---|---|
| Nothing, with a green dot | The browser is connected to Hassette, and Hassette is connected to Home Assistant |
| No Home Assistant | Hassette isn't connected to Home Assistant |
| Connecting... | The browser is making its first connection to Hassette |
| Reconnecting to Hassette..., Not connected to Hassette, or Can't reach Hassette | The browser has lost or can't reach Hassette, so the page may be out of date |

**Jump to** opens from the top bar, or with Ctrl+K (Cmd+K on macOS). With nothing typed, it lists the pages and these actions: reload changed apps, reload all apps, stop all failing apps, and open the docs. Reloading all apps and stopping the failing ones ask first, and a partly running app has only its failed instances stopped. A search finds apps and their instances, handlers, scheduled jobs, and the entities that apps called. **Enter** picks the first match and **Esc** closes the list. An entity shows how many calls it got in the selected time range, and picking it opens Apps with those calls listed.

![Jump to](../../_static/web_ui_detail_jump_to.png)

On a phone, the sidebar becomes a header. The light and dark switch and the connection dot stay in it. The menu button opens the pages, and the search icon opens Jump to.

**Alert banners** appear below the top bar when something needs attention:

- A red banner says when Hassette rejected the last config edit. The Config page says so in its headline instead.
- An amber banner says when telemetry is degraded: Hassette's health check against the telemetry database failed, so the file is unreachable, locked, or unresponsive and some execution history may be missing. It also reports any writes dropped to queue overflow or failed writes. The cause is in Hassette's log, in a `Telemetry health check failed` warning. Diagnostics says so in its headline instead.

Apps that failed are on the [Apps page](manage-apps.md), whose headline names them.

## Pages

- **[Manage Apps](manage-apps.md)**: start, stop, and reload apps; check health and status
- **[Debug a Failing Handler](debug-handler.md)**: find why a handler is not firing or is throwing errors
- **[Execution Detail](execution-detail.md)**: trigger, calls, logs and traceback of one run
- **[Read and Filter Logs](logs.md)**: search, filter, and stream logs in real time
- **[Inspect Configuration and Code](inspect-config-code.md)**: view global and per-app config, read app source
- **[Check Framework Health](diagnostics.md)**: see whether Hassette itself is working, what happened to it, and what it lost
- **[Configure Health Checks](health-endpoints.md)**: choose the right endpoint for restart automation, traffic routing, or monitoring

# Configuration & Scripting

## Configuration

### Discovery Order

The CLI is a client that queries a running Hassette server. It resolves a target and a credential independently, each through its own precedence chain — the `__` double underscore in variable names separates nested config sections, so `HASSETTE__CLI__SERVER_URL` sets `cli.server_url`.

Target resolution runs highest precedence first:

1. **`--server-url` / `-s`** — a full base URL: scheme, host, port, and an optional path prefix, e.g. `https://hassette.example.com`
2. **`cli.server_url`** — the same value from `HASSETTE__CLI__SERVER_URL`, a `.env` file, or `[hassette.cli]` in [`hassette.toml`](../core-concepts/configuration/index.md)
3. **The server of the last [`hassette login`](#signing-in)**, until `hassette logout` removes that login
4. **Derived from `web_api.host`/`web_api.port`** — the last resort, used only when nothing above is set

Bind-all addresses are rewritten for the derived path: when `web_api.host` resolves to `0.0.0.0` the CLI connects to `127.0.0.1`, and `::` becomes `::1`. The server listens on all interfaces; the CLI talks to it over loopback.

An explicit `server_url` must include a scheme (`http://` or `https://`). It must not end in `/api` — command paths already start with `/api`, so a URL ending there would double to `/api/api/health`. A trailing slash is stripped automatically, and a path prefix survives through to every request: `--server-url https://hassette.example.com/hassette` reaches `https://hassette.example.com/hassette/api/health`.

!!! note
    `web_api.host` and `web_api.port` describe where a server started on this machine listens. `--server-url` and `hassette login` reach a server elsewhere.

### Signing In

`hassette login` saves a login for one computer, so later commands need no token:

```bash
hassette login http://nas:8126
```

It asks for the username and password of the web UI's [account](../web-ui/sign-in.md), creates an API token named after this computer, and saves the token. The password isn't saved. Without an address, it logs in to the server a plain command would use.

`--with-token` asks for an API token from the **Account** page instead. It suits an install with no Hassette password, where the web UI opens through Home Assistant or a proxy:

```bash
hassette login http://nas:8126 --with-token
```

A saved login is sent only to its own server. `hassette logout` deletes it, and revokes its token if `hassette login` created it. A pasted token keeps working until it is revoked on the Account page. The logins are kept in `hassette/logins.json` in the user config folder (`~/.config` on Linux).

!!! warning "Other programs can read a saved login"
    The file is readable only by its owner, but not encrypted. Any program running as that user can read it, and its token has full access to Hassette.

`hassette login --no-verify-ssl` accepts a self-signed certificate, and later commands to that server accept it too. `--verify-ssl` checks it anyway.

### Tokens for Scripts

Scripts and containers take a token from the environment, with no login:

```bash
--8<-- "pages/cli/snippets/script-token.sh"
```

The token comes from the [Account page](../web-ui/sign-in.md#api-tokens). `cli.auth_token` in `hassette.toml` does the same. A token set either way goes to whatever server the command targets and takes precedence over saved logins, so `hassette login` refuses to run while one is set.

No flag accepts an API token or the account's password directly, because other users on the machine could see it in the process list.

A server that trusts the proxy in front of it needs no token: see [Trusted Proxies](../web-ui/sign-in.md#trusted-proxies). With no token at all, the CLI sends the request anyway, and a server that wants one answers with a [401](#common-errors).

`HASSETTE__TOKEN` is something else: the Home Assistant token that `hassette run` connects with.

## Letting CLI Traffic Through a Reverse Proxy

A forward-auth gateway in front of Hassette authenticates browser traffic with its own login (see [Trusted Proxies](../web-ui/sign-in.md#trusted-proxies) for that setup). The same gateway usually rejects the CLI's API token, since it expects its own login flow instead. That mismatch is what produces the [redirect error](#common-errors) below.

The fix is a second route: one that matches `/api/*` on the same subdomain, skips the gateway's login middleware, and forwards straight to Hassette. The CLI's API token authenticates those requests once they arrive.

In Caddy, the bypass is a `handle` block placed ahead of the forward-auth catch-all, matching `/api/*` requests that carry a bearer token. Requests without one, including the web UI's own API calls, still go through the gateway. `authelia:9091` and its `uri` stand in for whichever gateway already guards the browser route:

```caddyfile title="Caddyfile"
--8<-- "pages/web-ui/snippets/reverse-proxy-caddy-cli-bypass.txt"
```

With the bypass in place, `hassette --server-url https://hassette.example.com status` returns the status panel instead of `Error 302`.

This works for subdomain routing, where `cli.server_url` points at a dedicated hostname (`https://hassette.example.com`) that proxies entirely to Hassette. Path-prefix routing — one hostname serving Hassette under a subpath like `/hassette` — is supported by `server_url` (the path prefix survives through to every request, see [Discovery Order](#discovery-order)), but no worked example ships here: it has not been verified end-to-end against a path-stripping proxy.

Add [`trusted_proxies`](../web-ui/sign-in.md#trusted-proxies) when the gateway's own login should stand in for Hassette's. Keep the bypass limited to requests that carry a bearer token, as the example above does: once Caddy is trusted, an `/api/*` request that skips the gateway with no `Authorization` header would be admitted as Caddy, unauthenticated.

## Output Modes

### Human-Readable (Default)

The CLI renders tables for collections and key-value panels for single objects. Colors and formatting apply when output goes to a terminal.

When output is piped to another command or a file, color codes are stripped and full untruncated values are shown:

```bash
hassette listener --app my-app | grep error
```

### JSON (`--json`)

`--json` writes a single JSON document to stdout, usually with more detail than the human output. Three commands leave something out:

- `hassette status --json` omits the list of app instances that need a Hassette restart. `hassette app --json` carries that flag instead, as `needs_restart` on each entry in `app.instances`. It is `null` for an instance that doesn't need one.
- [`hassette config`](commands.md#hassette-config) omits the config schema and schema defaults in both output modes, and `--json` also drops the `(default)` marks. `GET /api/config` returns the schema and defaults.
- `hassette app config <key>` omits the app's config schema in both output modes. `GET /api/apps/{key}/config` returns it.

```console
$ hassette status --json
{
  "status": "ok",
  "websocket_connected": true,
  "bootstrap_released": true,
  "uptime_seconds": 45.15,
  "entity_count": 103,
  "app_count": 3,
  "services": [
    {"name": "EventStreamService", "status": "running", ...},
    ...
  ],
  "version": "0.72.0",
  "api_schema_version": 8,
  "boot_issues": [],
  "log_queue_drops": 9,
  "db_write_queue_drops": 2,
  "log_persistence_active": true,
  "pending_wait_for_count": 0
}
```

In `--json` mode:

- stdout contains exactly one JSON document, either the success result or an error object. Argument parse errors are the exception: an invalid flag or unknown command leaves stdout empty and exits `2` (see [Exit Codes](#exit-codes)).
- Exit code distinguishes success (`0`) from failure (`1` for HTTP and usage errors, `2` for network and argument parse errors)
- No Rich formatting or human-readable text appears on stdout
- On success, stderr shows a `Target:` line naming a non-loopback instance that answered. It also shows a warning whenever `cli.verify_ssl = false` or a login saved with `--no-verify-ssl` turns off TLS verification, for any target. On failure, these move into the error object as `target` and `tls_verified` (see [JSON Error Format](#json-error-format)). Human mode prints both lines on stderr on success and on HTTP errors. Human-mode network errors print only the TLS warning, not the `Target:` line.

### `NO_COLOR`

`NO_COLOR=1` disables all ANSI color output regardless of TTY detection:

```bash
NO_COLOR=1 hassette status
```

## Shell Completion

Hassette provides tab completion for commands and flags via [cyclopts](https://github.com/BrianPugh/cyclopts).

### Generate to stdout

`--generate-completion` prints the completion script to stdout:

```bash
# Zsh
mkdir -p ~/.zsh/completions
hassette --generate-completion zsh > ~/.zsh/completions/_hassette

# Bash
hassette --generate-completion bash > ~/.local/share/bash-completion/completions/hassette

# Fish
hassette --generate-completion fish > ~/.config/fish/completions/hassette.fish
```

### Install to default location

`--install-completion` writes the completion script to the shell's default completion directory:

```bash
hassette --install-completion --shell zsh
```

For Zsh, `--install-completion` writes to `~/.zsh/completions`, the same directory as the example above. Zsh loads completions only from directories on `fpath`, and Hassette never edits `~/.zshrc`. Add the directory to `fpath` in `~/.zshrc`, above the line that runs `compinit`:

```zsh
fpath=(~/.zsh/completions $fpath)
autoload -Uz compinit && compinit
```

Under oh-my-zsh, `--install-completion` writes to its custom completions directory instead, which is already on `fpath`.

Omitting `--shell` from either command triggers auto-detection of the current shell. Reload your shell config afterward (`source ~/.zshrc` for Zsh, `source ~/.bashrc` for Bash) or restart the terminal. To confirm it works, type `hassette ` and press Tab — available commands appear. Subcommand-specific flags complete alongside top-level commands.

## Error Handling

### Exit Codes

| Code | Meaning                                                                                                        |
| ---- | -------------------------------------------------------------------------------------------------------------- |
| `0`  | Success                                                                                                        |
| `1`  | Server error (4xx/5xx) or Hassette usage error (unknown instance name, conflicting config)                     |
| `2`  | Network error (connection refused or request timed out) or argument parse error (invalid flag, unknown command) |

The CLI parser rejects an invalid flag or unknown command before any Hassette code runs. It prints the error to stderr and exits `2`, even in `--json` mode. Scripts that need to tell a parse error from a network error check stdout: a network error writes a JSON error object there, a parse error writes nothing.

### Common Errors

**Connection refused:**

```
Network error: Connection refused: http://127.0.0.1:8126 ([Errno 111] Connection refused)
```

Hassette is not running, or the configured address is wrong. The address comes from environment variables, `.env`, or `hassette.toml` — see [Discovery Order](#discovery-order) for which wins.

**Request timed out:**

```
Network error: Request timed out after 10.0s connecting to http://127.0.0.1:8126
```

The server accepted the connection but did not respond in time, or the connection itself timed out. A connect timeout usually means an unreachable address, such as a firewalled host. A server that accepted the connection may be blocked; its logs may show blocking operations. The 10-second request timeout is not configurable. [`hassette app reload --changed`](commands.md#hassette-app-reload-changed) and [`--all`](commands.md#hassette-app-reload-all) apply it only to connecting, then wait until the reload finishes.

**Port already in use (on `hassette run`):**

```
Web API could not bind to 0.0.0.0:8126 — is the port already in use (another hassette instance running?) or the host not a local address?
```

Another process — usually a second Hassette instance — holds the web API port. Stop it, or change `port` under `[hassette.web_api]`. Hassette shuts down cleanly, records the session as failed, and `run` exits with code 1.

**Unknown instance name:**

```
Usage error: Instance 'office' not found for app 'my-app'. Available instances: 'default', 'kitchen'
```

The instance name is required and unique for every configured instance, and must match an existing instance name exactly. [`hassette app instances <key>`](commands.md#hassette-app-instances-key) lists each instance by name. A number isn't a name: `--instance 0` fails the same way, listing the available instances.

**Authentication failure (401):**

A 401 says which token the CLI sent, or that it sent none. A wrong password at `hassette login` says only that.

A token was sent and rejected:

```text
Error 401: Not authenticated (the credential sent came from hassette login (saved in
/home/me/.config/hassette/logins.json), and it was rejected. It may have been revoked,
or belong to another server. To fix it, run `hassette login`, or set
HASSETTE__CLI__AUTH_TOKEN to an API token from the web UI's Account page. See
https://hassette.readthedocs.io/en/stable/pages/cli/configuration/#signing-in)
```

The server's Account page lists the tokens that still work. If a forward-auth proxy sits in front of the server, the proxy may have sent the 401 itself.

No token was sent:

```text
Error 401: Not authenticated (no credential was sent: none of the CLI's credential
sources (cli.auth_token, hassette login) has one for this server. To sign in, run
`hassette login`, or set HASSETTE__CLI__AUTH_TOKEN to an API token from the web UI's
Account page. See
https://hassette.readthedocs.io/en/stable/pages/cli/configuration/#signing-in)
```

[Logging in](#signing-in) to that server fixes it. The address must match the one in the login: `localhost` and `127.0.0.1` count as two servers.

**Userinfo and token both configured:**

```text
Usage error: server_url carries user:password credentials and a hassette token is also
configured; a request can carry only one Authorization header. Remove one of them.
```

The resolved `server_url` contains `user:password@` (or just `user@` or `:password@`), and there is also a [configured token](#tokens-for-scripts) or a saved login for that server. Drop the userinfo when Hassette expects its API token. Drop the token when a proxy in front of the target authenticates with Basic auth instead.

**Redirect response (3xx):**

```text
Error 302:  (this response is a redirect — likely a forward-auth login page in front of
the target, not Hassette itself. See the reverse-proxy section of the CLI configuration
docs.)
```

The text after `Error 302:` is the response body, not a reason phrase. A redirect body is often empty, as above, or an HTML page. A gateway in front of the target redirected the request instead of passing it through — usually a forward-auth login page. See [Letting CLI Traffic Through a Reverse Proxy](#letting-cli-traffic-through-a-reverse-proxy) above.

### JSON Error Format

When `--json` is active, errors are written to stdout as a JSON object. Scripts can detect failures without parsing stderr.

Network error:

```json
{"error": true, "status": null, "detail": "Connection refused: http://127.0.0.1:8126 ([Errno 111] Connection refused)"}
```

Server error with HTTP status:

```json
{"error": true, "status": 503, "detail": "Service unavailable"}
```

### Debug Mode (`--debug`)

`--debug` appends the full HTTP response to error output. It applies to any command and affects only error responses. Successful responses are unchanged.

Human mode prints the request method, URL, and response body below the error message:

```
Error 500: Internal Server Error
  URL:    GET http://127.0.0.1:8126/api/health
  Body:   {"type":"about:blank","title":"Internal Server Error","status":500,"detail":"Internal Server Error","code":"internal_error"}
```

JSON mode adds a `debug` key to the error object:

```json
{"error": true, "status": 500, "detail": "Internal Server Error", "debug": {"url": "http://127.0.0.1:8126/api/health", "method": "GET", "body": "{\"type\":\"about:blank\",\"title\":\"Internal Server Error\",\"status\":500,\"detail\":\"Internal Server Error\",\"code\":\"internal_error\"}"}}
```

Connection-refused and timeout errors include the target address in the default output. `--debug` does not change the format of any network error.

The body is the server's problem details response. [API Error Responses](../web-ui/api-errors.md) lists every `code` it can carry.

## Related Pages

- [CLI Overview](index.md): installation and quick start
- [Commands](commands.md): all commands and flags
- [Workflows](workflows.md): scripting patterns and `jq` recipes

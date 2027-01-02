# Sign-in and API Tokens

A Hassette server has one account, with a username and password, for people. Scripts and the [Home Assistant integration](../getting-started/home-assistant-integration.md) use API tokens instead, which you create on the web UI's Account page.

## Create the Account

The first start prints a setup code in Hassette's own output (the terminal, `docker compose logs hassette`, or the journal):

```text
--8<-- "pages/web-ui/snippets/setup-code-output.txt"
```

Open the web UI, enter the code, and choose a username and password. The password needs at least 8 characters.

The code proves that you can read the server's output, so nobody else on the network can claim the server first. It works once. If you've lost it, restart Hassette to get a new one.

To create the account without a browser, run this on the server. It asks for the password:

```bash
hassette account create --username jess
```

In a script, the password comes from standard input: `printf '%s' "$PASSWORD" | hassette account create --username jess`.

A browser stays logged in until 30 days pass without using it. **Log out** on the Account page ends that browser's session at once.

## Reset a Forgotten Password

Run this on the server, as the user Hassette runs as:

```bash
hassette account set-password
```

It signs out every browser. API tokens keep working. The command prints the file it changed, and fails if that file holds no account. In that case it looked in another data folder than the server uses: pass the same `--config-dir` or `HASSETTE__DATA_DIR` as the server.

In Docker, run `docker compose exec hassette hassette account set-password`. In the Home Assistant add-on, open Hassette from the sidebar and change the password on the Account page, which doesn't ask for the old one there.

## API Tokens

An API token lets a program use Hassette without the password.

![Account page with the password form and API tokens](../../_static/web_ui_account.png)

To make one:

1. Open **Account** in the web UI.
2. Under **API tokens**, name the token after what will use it, then choose **Create token**.
3. Copy the token. It isn't shown again.

A program sends it in a header:

```bash
--8<-- "pages/web-ui/snippets/api-token-request.sh"
```

Each token shows the day it was last used. **Revoke** ends its access at once, including any open live connection.

!!! warning "Every token has full access"
    A token can start and stop apps and read every log, and it never expires. It can't change the password or create other tokens. Give each program its own token, so you can revoke one without breaking the rest.

The `hassette` command line makes its own token when you run [`hassette login`](../cli/configuration.md#signing-in).

## Too Many Wrong Passwords

Ten wrong passwords within five minutes pause password sign-in for the whole server until the five minutes are over. Browsers that are already logged in and API tokens keep working. [`hassette account set-password`](#reset-a-forgotten-password) ends the pause.

## Trusted Proxies

A proxy listed under `trusted_proxies` lets its visitors in with no Hassette login, for a proxy that has a login of its own:

```toml title="hassette.toml"
--8<-- "pages/web-ui/snippets/trusted-proxies.toml"
```

Each entry is an IP address, a CIDR range, or a hostname. Hassette compares it with the address the request really came from, never with a header like `X-Forwarded-For`. A hostname is looked up at startup and again every five minutes, and trusts nobody until it resolves.

!!! warning "A trusted proxy controls the account"
    Anyone who gets through the proxy can use the whole UI, change the password without knowing the old one, and create API tokens. Hassette adds no login behind it. This Caddyfile adds none either, so pair it with a forward-auth layer such as Authelia or tinyauth:

    ```caddyfile title="Caddyfile"
    --8<-- "pages/web-ui/snippets/reverse-proxy-caddy.txt"
    ```

A request that carries an `Authorization` header is always checked as an API token, even from a trusted proxy. A browser and a script can therefore share the proxy: the browser gets in through the proxy's login, and the script with its token. A gateway with a browser login usually blocks the script's request first. [Letting CLI Traffic Through a Reverse Proxy](../cli/configuration.md#letting-cli-traffic-through-a-reverse-proxy) shows the extra route it needs.

## What Needs No Sign-in

These routes answer anyone: `GET /api/health/live`, `GET /api/health/ready`, `GET /api/auth/status`, `POST /api/auth/setup` and `POST /api/auth/session`. The page itself loads too, since the login form is part of it. Every other `/api/*` route needs a login, a token, or a trusted proxy.

`auth_enabled = false` under `[hassette.web_api]` turns sign-in off. Hassette refuses to start that way unless `host` is a loopback address such as `127.0.0.1`.

## Where the Account Is Kept

The account and tokens are in `hassette-auth.db`, in [`data_dir`](../core-concepts/configuration/index.md#data-directory-and-upgrades). Only Hassette's user can read it. The password, sessions and tokens are stored as hashes, except the Home Assistant add-on's own token.

Back this file up with the rest of `data_dir`. Restoring an old copy brings back the password and tokens from that day, including any you've revoked since.

If Hassette can't read the file, your apps keep running, but every login and token is refused with a `503`. See [Account File Refused](../troubleshooting.md#account-file-refused).

## See Also

- [CLI Configuration: Signing In](../cli/configuration.md#signing-in): `hassette login` and tokens for scripts
- [Call the API from Python](python-client.md): use a token from your own code
- [Configure Health Checks](health-endpoints.md): the endpoints a monitor can call with no token

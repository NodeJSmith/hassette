# Quickstart

Install Hassette, write a one-file app that logs a greeting on startup, and see it connect to Home Assistant. For a containerized setup, see [Docker Setup](docker/index.md) instead. On Home Assistant OS or Supervised, install the [Hassette add-on](addon/index.md) instead.

## Prerequisites

- **Python 3.12 or later**: check with `python --version`.
- **[uv](https://docs.astral.sh/uv/getting-started/installation/)**: this guide uses `uv` to install Hassette.
- **A running Home Assistant instance**: you'll need its URL and a long-lived access token (a token that does not expire, generated in HA).

## 1. Install Hassette

```bash
uv tool install hassette
```

## 2. Create a Home Assistant token

[Create a long-lived access token](ha_token.md) from the Home Assistant UI (Profile → Security → Long-Lived Access Tokens).

## 3. Set up a project directory

Create an empty directory with an `apps/` folder, then create a `.env` file inside it:

```bash
mkdir -p my-hassette/apps && cd my-hassette
```

```bash
--8<-- "pages/getting-started/snippets/env_file.sh"
```

Replace the token value with the one you created in step 2. Update `HASSETTE__BASE_URL` to your Home Assistant address without any page path, typically `http://homeassistant.local:8123` or `http://<your-ip>:8123`. The double underscores in `HASSETTE__TOKEN` and `HASSETTE__BASE_URL` are required. Hassette uses them to separate configuration namespaces.

## 4. Create your first app

Your app methods use `async def`, and calls to Hassette services need `await` in front of them. The rule: write `async def` for all your app methods, and add `await` before any call to `self.api`. Registering a listener or a job (`self.bus.on_*`, `self.scheduler.run_*`) is a plain call with no `await`. Regular calls like `self.logger.info()` do not need `await`. That covers everything in this guide.

```python
--8<-- "pages/getting-started/snippets/first_app.py"
```

Save this as `apps/main.py`. Then tell Hassette to run it: create `hassette.toml` in `my-hassette/`, next to `.env`:

```toml
--8<-- "pages/getting-started/snippets/first_app.toml"
```

Each app gets a `[hassette.apps.<key>]` section. The key, `my_app`, is a name you choose. `filename` is the file inside `apps/`, and `class_name` is the class to run. Hassette runs only the apps listed here. If you forget the section, startup logs a warning with the section to paste.

`MyAppConfig` declares your app's settings as typed class attributes. Hassette loads values from environment variables and [`hassette.toml`](../core-concepts/configuration/index.md) automatically. `App[MyAppConfig]` ties the config to the app so `self.app_config` is always the right type.

Every app inherits five objects from Hassette: `self.logger` (Python logger), `self.bus` (listens for things happening in Home Assistant, like a light turning on), `self.scheduler` (runs functions on a timer), `self.api` (sends commands to Home Assistant), and `self.states` (reads current entity states from a local cache). Hassette creates them at startup. You just use them.

## 5. Run Hassette

```bash
hassette run -e .env
```

Hassette logs each startup step. Two lines matter:

```
--8<-- "pages/getting-started/snippets/run_output.txt"
```

The `Connected to Home Assistant` line confirms your URL and token work. The `Hello from Hassette!` line comes from your `on_initialize` method. If you change the `greeting` field in `MyAppConfig` and restart, you see your new text.

Because this is the first start, Hassette also prints a setup code. You need it in the next step:

```text
--8<-- "pages/web-ui/snippets/setup-code-output.txt"
```

## 6. Create your account

The running instance serves a web UI. Open <http://127.0.0.1:8126/> in a browser. Enter the setup code, then choose a username and password.

![Apps page](../../_static/web_ui_apps.png)

The dashboard shows app health, per-handler run history, structured logs, and the resolved configuration. See [Web UI](../web-ui/index.md) for the full tour, and [Sign-in and API Tokens](../web-ui/sign-in.md) for forgotten passwords and tokens for scripts.

## 7. Check it from the terminal

The `hassette` command can query the running instance too. Open a second terminal in `my-hassette/` and log in with the same username and password:

```bash
hassette login
```

This is Hassette's own account, not the Home Assistant token in `.env`. You log in once per computer.

Now check on the instance:

```bash
hassette status
```

```console
╭─────────────────────── System Status ────────────────────────╮
│  status               ok                                     │
│  websocket_connected  true                                   │
│  bootstrap_released   true                                   │
│  uptime_seconds       4s                                     │
│  entity_count         312                                    │
│  app_count            1 tracked instance                     │
│  …                                                           │
╰──────────────────────────────────────────────────────────────╯
```

```bash
hassette app
```

```console
┏━━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━┳━━━━━━━┳━━━━━━━━━━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━┓
┃ App    ┃ Status  ┃ Display Name ┃ Instances ┃ Restart ┃ Debug ┃ Invocations/1h ┃ Enabled ┃ Autostart ┃ File    ┃
┡━━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━╇━━━━━━━╇━━━━━━━━━━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━┩
│ my_app │ running │ my_app       │ 1         │         │       │ 0              │ True    │ True      │ main.py │
└────────┴─────────┴──────────────┴───────────┴─────────┴───────┴────────────────┴─────────┴───────────┴─────────┘
```

`websocket_connected: true` confirms the Home Assistant connection. `my_app` shows `running`. `Invocations/1h` counts how many times your app's handlers have fired in the last hour. Zero is normal — the app logs a greeting at startup but does not react to anything in Home Assistant yet. The next guide covers that.

To query another instance, such as one on a server or in Docker, log in to it by address: `hassette login http://192.168.1.10:8126`. See [CLI Configuration: Signing In](../cli/configuration.md#signing-in).

!!! tip "Having trouble?"
    If Hassette fails to connect, check `HASSETTE__BASE_URL` in your `.env` and confirm the token is correct. See [Troubleshooting](../troubleshooting.md) for common issues.

## Next steps

- [Your First Automation](first-automation.md): react to state changes, get typed event data automatically, and schedule recurring jobs
- [Web UI](../web-ui/index.md): app health, invocation history, and logs in the browser
- [Docker Setup](docker/index.md): deploy Hassette in production with Docker Compose

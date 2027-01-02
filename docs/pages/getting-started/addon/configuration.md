# Add-on Configuration

The add-on reads settings from three places: the **Configuration** tab, `hassette.toml`, and settings the add-on pins. Pinned settings and options both outrank `hassette.toml`.

## Config Folder

The add-on's config folder is mounted at `/config` inside the container. From Samba, File editor or Studio Code Server, it is the folder ending in `_hassette` under `app_configs/`.

| Path | Holds |
|---|---|
| `hassette.toml` | Hassette's settings |
| `apps/` | Your apps |
| `.env` | Optional environment overrides for Hassette settings; pinned settings still win |
| `pyproject.toml` and `uv.lock` | An optional locked project, installed on every start (see [Dependencies](#dependencies)) |
| `data/` | Hassette's stored state: `hassette-state.db`, `hassette-auth.db` and each app's store (see [Data Folder](#data-folder)) |

At start, an empty config folder gets a commented `hassette.toml` and an `apps/` folder with one example app. A folder that holds anything, hidden files included, is left alone.

Hassette's history (`hassette.db`) and the package cache live in the add-on's private `/data` folder. Samba and the editors can't see it, and nothing there needs editing.

### Data Folder

`data/` is Hassette's `data_dir`. It holds the values of the entities apps declare (`hassette-state.db`), the [account and API tokens](../../web-ui/sign-in.md#where-the-account-is-kept) (`hassette-auth.db`), and one store folder per app instance (`<app_key>/<instance_name>/store/store.db`). Hassette creates it at the first start.

These are live databases, so leave them alone while the add-on runs. Stop the add-on before you restore or delete one, as [Store File Refused](../../troubleshooting.md#store-file-refused) describes. If you keep the config folder in git, add `data/` to your `.gitignore`.

Backups leave out the live files and carry the snapshot beside each one (see [Backups](operating.md#backups)).

!!! warning "Some of your own files can be left out of backups"
    The exclusions match by name anywhere in the config folder. A file or folder of your own named `uv_cache`, `hassette.db`, `hassette-state.db` or `hassette-auth.db`, or a database at `<folder>/store/store.db`, is left out of backups too, and so is the store of an app key, instance or [`store_key`](../../core-concepts/store/index.md#instance-scoped-directories) named `uv_cache`. Use another name for anything you want backed up.

## Add-on Options

Set these on the add-on's **Configuration** tab.

| Option | Accepts | When unset | Effect |
|---|---|---|---|
| `log_level` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` | `logging.log_level` from `hassette.toml`, else `INFO` | Sets Hassette's log level, overriding `hassette.toml` |
| `python_packages` | Plain requirement specifiers, one per entry | Empty list | Installed on every start, after the `uv.lock` project |

In YAML, the options look like this:

```yaml
--8<-- "pages/getting-started/addon/snippets/config-options.yaml"
```

`python_packages` accepts plain requirement specifiers only, such as `requests`, `requests[socks]` or `httpx>=0.27`. Supervisor, the part of Home Assistant that runs add-ons, rejects URL and VCS specifiers (`git+https://...`) and markers with quoted values (`; python_version > '3.11'`) when you save. For those, use a `uv.lock` project (see [Dependencies](#dependencies)).

## hassette.toml

Every other setting goes in `hassette.toml`. The [configuration reference](../../core-concepts/configuration/index.md) lists the settings and the order Hassette resolves sources in. [App Configuration](../../core-concepts/apps/configuration.md) covers per-app settings.

Every app in `apps/` needs a `[hassette.apps.<key>]` section, where `<key>` is a name you choose. `filename` and `class_name` are required, and `config` must set an [`instance_name`](../../core-concepts/apps/configuration.md#instance-names) and can hold the app's own settings. An app without a section doesn't run; startup logs a warning with the section to paste. The starter file ships the example app's section, with a commented-out `config` line that adds a setting:

```toml
--8<-- "pages/getting-started/addon/snippets/config-app-section.toml"
```

## Settings the Add-on Owns

Nothing in this table needs setting: the add-on handles it. It sets these as environment variables on every start. Environment variables outrank `hassette.toml` and `/config/.env`, so changing these settings in either file has no effect.

| Setting | Value | Why |
|---|---|---|
| `base_url` | `http://supervisor/core` | Hassette reaches Home Assistant through Supervisor's proxy. |
| `token` | Supervisor's token | The proxy authenticates with it, so there is no token to paste. |
| `web_api.host` | `0.0.0.0` | The sidebar, health check and discovery rely on this address. |
| `web_api.port` | `8126` | Ingress, the health check and discovery use this port. |
| `web_api.auth_enabled` | `true` | The direct port always needs a login or a token. |
| `web_api.trusted_proxies` | `["172.30.32.2"]` | Supervisor's ingress gateway. Sidebar requests from it need no login. |
| `data_dir` | `/config/data` | Samba and the editors can reach the stored state, so you can fix a damaged file by hand. |
| `database.path` | `/data/hassette.db` | Backups leave out this file. See [Backups](operating.md#backups). |
| `logging.log_format` | `compact` | The **Log** tab shows readable lines, trimmed for phone screens. Supervisor gives the add-on no terminal, so `auto` would pick JSON. |

## Dependencies

The add-on installs dependencies on every start, in this order:

1. A `uv.lock` project.
2. The `python_packages` option.

Installs are cached. If the package index is unreachable, the add-on falls back to the cache. See [Startup](operating.md#startup) for what happens when that fails too. A package that conflicts with Hassette's own pins stops the add-on; see [the troubleshooting table](operating.md#the-add-on-stops-with-a-hassette-cant-start-banner).

To add a package:

1. Open the add-on's **Configuration** tab.
2. Add the requirement to `python_packages`.
3. Save, then restart the add-on from its page.
4. Check the **Log** tab for `python_packages install: complete`.

To install a locked project, put its `pyproject.toml` and `uv.lock` in the config folder or in `apps/`. The add-on uses the first `pyproject.toml` it finds, starting in `apps/`. A `pyproject.toml` without a `uv.lock` is skipped, and the log says to run `uv lock`. Run it on your own computer, then copy both files into the config folder. [Managing Dependencies](../docker/dependencies.md) covers creating the project and running `uv lock`.

Unlike the Docker image, the add-on never installs `requirements.txt` files. List those packages in `python_packages` or move them into a `uv.lock` project.

## Web UI and Direct Port

The sidebar entry serves the UI through Home Assistant ingress, behind Home Assistant's own login. Hassette asks for no login of its own there.

!!! warning "The admin-only sidebar entry doesn't restrict access"
    The sidebar entry is shown to admins only, but that only hides it. Any logged-in Home Assistant user with the ingress URL gets the full UI. That includes starting, stopping and reloading apps, and creating API tokens. Give Home Assistant accounts only to people you trust with your apps.

### Direct port (optional)

The direct port maps the add-on's port `8126` to a host port you choose. It serves the same UI and API to the `hassette` CLI and to browsers outside Home Assistant. It is off until you enter a host port, and it always needs a Hassette [account or API token](#account-and-api-tokens).

To turn it on:

1. Open the add-on's **Configuration** tab and find the **Network** section.
2. In the field labeled **Direct web UI and API (Hassette login)**, enter a port number, such as `8126`.
3. Save, then restart the add-on.

At each start, the log shows the mapping, such as `Port mappings: 8126/tcp -> host port 8126`, or `none (ingress only)`. Log the CLI in with `hassette login http://<home-assistant-host>:<host port>`; see [Signing In](../../cli/configuration.md#signing-in).

## Account and API Tokens {#account-and-api-tokens}

The sidebar needs no Hassette account. You need one only to log in through the direct port. Create it from the sidebar: open **Account**, then choose **Create an account**. You can change its password there later without knowing the old one.

The same page lists your API tokens, for scripts and for an integration you added by hand. [Sign-in and API Tokens](../../web-ui/sign-in.md#api-tokens) covers creating and revoking them.

One token is there from the start: **Home Assistant add-on**, which a Discovered-card integration uses. Choose **Replace** to change it, for example if it leaked. The integration gets the new one by itself. Any script you gave that token stops working.

The account and tokens are part of the add-on's [backups](operating.md#backups).

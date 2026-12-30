# Inspect Configuration and Code

The web UI shows what configuration Hassette is running with and what the app code looks like. No SSH access needed.

## Check Running Configuration

### Global Configuration

![Global configuration page](../../_static/web_ui_config.png)

The **Config** page, in the sidebar, is read-only. It opens with a headline that says whether Hassette is using your latest edit:

| Headline | What it means |
|---|---|
| Hassette is using your latest settings. | It also says when they were last read and how many are overridden. |
| Your last edit isn't being used. | A reload rejected the edit, so Hassette kept the settings it had. The page shows the file and the mistake. |
| Your last edit hasn't been read. | A config file was saved or deleted since Hassette last read its settings. Pick [Reload changed](manage-apps.md#reload-changed) on Apps. |
| 1 change needs a restart. | A setting changed that only takes effect at startup. Its row shows the value in use, with the new one under it. |

Under the headline are two lists. **Overrides** holds every setting that a config file, an environment variable, a command-line flag, or the code that starts Hassette has set, with its default underneath where there is one. **Defaults** holds the rest, in closed groups such as `Home Assistant`, `History`, and `Logs`. Open a group to see its settings.

Each setting goes by a plain name. Open it to see what it does, its name in `hassette.toml`, and, for an override, where it was set. A secret that is set reads `Set, hidden`: the value never reaches the browser.

The search box covers every setting by plain name, name in `hassette.toml`, description, and value.

Values reflect the configuration loaded at startup, at the most recent [Reload changed](manage-apps.md#reload-changed) or [Reload all](manage-apps.md#reload-all), or at the most recent automatic reload when the file watcher picks up a saved change. Automatic reloads need [`dev_mode`](../core-concepts/configuration/index.md#development-and-debugging) or [`allow_reload_in_prod`](../core-concepts/configuration/index.md#development-and-debugging) to be on. The **Reload** button on a single app does not re-read `hassette.toml`. Without automatic reloads, an edit to an app's config needs **Reload changed**. An edit to any setting other than `apps` and `only_apps` needs a Hassette restart, and the page keeps showing the running value until then ([What a Reload Applies](../core-concepts/configuration/index.md#what-a-reload-applies)). The Config page updates by itself when Hassette re-reads its settings.

See [Configuration](../core-concepts/configuration/index.md) for the full settings reference.

### Per-App Configuration

![Per-app configuration tab](../../_static/web_ui_app_detail_config.png)

The **Config** tab on an app detail page shows the configuration values Hassette loaded for the app, with a section for each configured instance. Secret fields (`SecretStr`), and any value Hassette [can't tell is not a secret](../core-concepts/apps/index.md#secret-fields), are masked server-side and displayed as `🔒 ••••••••`. The plaintext never reaches the browser. When a schema is available for the app's `AppConfig`, the tab uses the shared schema renderer (with top-level fields split into **App Settings** and **Hassette Settings** sections); apps without a schema fall back to a flat key-value table.

The tab shows the `config` values Hassette loaded for the app: `hassette.toml` plus any `HASSETTE__APPS__<APP_KEY>__CONFIG__<FIELD>` environment overrides. It omits [`AppConfig`](../core-concepts/apps/index.md) field defaults and values read through `env_prefix`, the prefix an `AppConfig` uses to read environment variables directly. Hassette applies those when it validates the app's config, so a field that relies on one reads `not set` in the tab, or is missing from the table of an app without a schema. Validation still happens at startup — missing required fields and wrong types surface as startup errors rather than silent misconfiguration.

The tab is on the app detail page, accessible by selecting an app on the Apps page.

If a `HASSETTE__APPS__<APP_KEY>__CONFIG__<FIELD>` override doesn't appear in the tab, its name doesn't match the app key and field (see [App Configuration](../core-concepts/apps/configuration.md)). The tab can't confirm an `env_prefix` variable (see [Environment Variables](../core-concepts/apps/index.md#environment-variables)). A value set in `hassette.toml` takes precedence over an `env_prefix` variable. To check what the app received, log `self.app_config.<field>` in `on_initialize`.

## Read App Source Code

![Code tab](../../_static/web_ui_app_detail_code.png)

The **Code** tab on an app detail page displays the Python source of the app as deployed. The view is read-only and syntax-highlighted.

**Go to a handler** lists the handlers and jobs registered in that file, with the line that registers each one. Picking one scrolls there and marks the line. **Copy path** copies the file's path.

If Hassette runs in Docker, the container's app directory may differ from your local copy. The Code tab shows what is on disk inside the running container, without needing a shell.

The tab is on the same app detail page as the Config tab.

## See Also

- [Web UI Overview](index.md): enabling, accessing, and layout
- [Configuration](../core-concepts/configuration/index.md): all available settings and how to change them
- [Apps](../core-concepts/apps/index.md): `AppConfig` fields and environment variable conventions

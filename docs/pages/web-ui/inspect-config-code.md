# Inspect Configuration and Code

The web UI shows what configuration Hassette is running with and what the app code looks like. No SSH access needed.

## Check Running Configuration

### Global Configuration

![Global configuration page](../../_static/web_ui_config.png)

The **Config** page, in the sidebar, is read-only. The top of the page says whether Hassette is using your latest edit:

| It says | What it means |
|---|---|
| Hassette is using your latest settings. | It also says when they were last read and how many are overridden. |
| Your last edit isn't being used. | A reload rejected the edit, so Hassette kept the settings it had. The page shows the file and the mistake. |
| hassette.toml has edits that aren't in use. | You saved the file since Hassette loaded it. Pick **Reload changed** beside it. The same line names [app files](manage-apps.md#edits-that-arent-in-use) you edited. |
| 1 change needs a restart. | A setting changed that only takes effect at startup. Its row shows the value in use, with the new one under it. |

Below that are two lists. **Overrides** holds every setting that a config file, an environment variable, a command-line flag, or the code that starts Hassette has set to something other than its default, with the default underneath where there is one. A setting with a change waiting for a restart is listed there too. **Defaults** holds the rest, in closed groups such as `Home Assistant`, `History`, and `Logs`. Open a group to see its settings. A setting that was set to its default value stays in **Defaults**, with a note such as "Also set in hassette.toml".

Each setting goes by a plain name. Open it to see what it does, its name in `hassette.toml`, and, when something set it, where. A setting that accepts only a few values lists them. One that takes its value from another setting names it, such as `INFO (from Log level)`. A secret that is set reads `Set, hidden`: the value never reaches the browser.

The search box covers every setting by plain name, name in `hassette.toml`, description, and value.

Values reflect the configuration loaded at startup, at the most recent [Reload changed](manage-apps.md#reload-changed) or [Reload all](manage-apps.md#reload-all), or at the most recent automatic reload when the file watcher picks up a saved change. Automatic reloads need [`dev_mode`](../core-concepts/configuration/index.md#development-and-debugging) or [`allow_reload_in_prod`](../core-concepts/configuration/index.md#development-and-debugging) to be on. The **Reload** button on a single app does not re-read `hassette.toml`. Without automatic reloads, an edit to an app's config needs **Reload changed**. An edit to any setting other than `apps` and `only_apps` needs a Hassette restart, and the page keeps showing the running value until then ([What a Reload Applies](../core-concepts/configuration/index.md#what-a-reload-applies)). The Config page updates by itself when Hassette re-reads its settings.

See [Configuration](../core-concepts/configuration/index.md) for the full settings reference.

### Per-App Configuration

![Per-app configuration tab](../../_static/web_ui_app_detail_config.png)

The **Config** tab on an app's page is read-only. It lists the app's settings by their names in code, each with the description its author wrote on the field, then the settings every app has, such as `log_level` and `autostart`.

**Overrides** holds what someone set to something other than its default, plus what the app requires, since that has no default. Each row shows the value, with the default under it when there is one, and says where it was set when that isn't the config file. A setting that was set to its default value stays in **Defaults**, with a note that it's also set. A setting that accepts only a few values lists them when you open it. `autostart` is listed there only when it's off, and its row doesn't say where it was set. **Defaults** holds the rest. A level or behavior the app leaves unset shows what Hassette uses, such as `INFO (Hassette default)`. With every instance picked in the page's Instance dropdown, a row lists each instance with its own value where they differ. With one picked, the tab shows only that instance.

A running instance shows every declared field with the value it is using, including values read from environment variables through `env_prefix`. An instance that isn't running shows what its config entry sets, with the rest at their defaults, and the tab says so.

A secret reads `Set, hidden`. Only [secret types](../core-concepts/apps/index.md#secret-fields) are hidden: a key the app's `AppConfig` doesn't declare shows its value, a misspelled secret key included. Declare each secret as `SecretStr`, and match its key in the config file, to hide it. A hidden value's plaintext never reaches the browser. If Hassette hasn't loaded the app's code, it can't tell which fields are secret, so it hides everything but on/off and empty values.

If a `HASSETTE__APPS__<APP_KEY>__CONFIG__<FIELD>` override doesn't take effect, check its name. A wrong field name appears as a row of its own under **Overrides**, and a wrong app key doesn't appear on this app's tab (see [App Configuration](../core-concepts/apps/configuration.md)). Hassette validates an app's config each time the app starts or reloads. A missing required field or a wrong type makes that instance fail, with the reason in the log and the app's error message.

## Read App Source Code

![Code tab](../../_static/web_ui_app_detail_code.png)

The **Code** tab on an app detail page displays the app's Python file as it is on disk now. After an edit, that can be newer than the code Hassette is running ([When Code Edits Take Effect](manage-apps.md#when-code-edits-take-effect)). The view is read-only and syntax-highlighted.

**Go to a handler** lists the handlers and jobs registered in that file, with the line that registers each one. Picking one scrolls there and marks the line. **Copy path** copies the file's name as the app's `filename` setting gives it, such as `my_app.py`.

If Hassette runs in Docker, the container's app directory may differ from your local copy. The Code tab shows what is on disk inside the running container, without needing a shell.

## See Also

- [Web UI Overview](index.md): enabling, accessing, and layout
- [Configuration](../core-concepts/configuration/index.md): all available settings and how to change them
- [Apps](../core-concepts/apps/index.md): `AppConfig` fields and environment variable conventions

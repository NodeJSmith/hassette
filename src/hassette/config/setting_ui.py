"""How each Hassette setting is presented: the group it's listed under and the name people read.

Every field of `HassetteConfig` and its nested models carries `setting_ui`, and the first paragraph of its
docstring is the one-sentence description the Config page shows.
"""

from enum import StrEnum

from pydantic import JsonValue


class SettingGroup(StrEnum):
    """Hassette's parts, by what they do. The web UI lists the same names (``utils/hassette-parts.ts``)."""

    HOME_ASSISTANT = "Home Assistant"
    EVENTS = "Events and handlers"
    SCHEDULER = "Scheduler"
    APPS = "App loading"
    HISTORY = "History"
    LOGS = "Logs"
    WEB = "Web UI and API"
    CLI = "Command line"
    HASSETTE = "Hassette itself"


def setting_ui(
    group: SettingGroup, label: str, *, unit: str | None = None, unset: str | None = None, follows: str | None = None
) -> dict[str, JsonValue]:
    """Return the ``json_schema_extra`` for one setting.

    Args:
        group: Where the setting is listed.
        label: Its plain name.
        unit: What follows a number: "30 days".
        unset: Stands for an empty value.
        follows: The official name of the setting this one takes its value from until someone sets it.
    """
    hints = {"unit": unit, "unset": unset, "follows": follows}
    return {"ui": {"group": group.value, "label": label, **{key: value for key, value in hints.items() if value}}}

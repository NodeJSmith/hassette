"""How each Hassette setting is presented: the group it's listed under and the name people read.

Every field of `HassetteConfig` and its nested models carries `setting_ui`, and the first paragraph of its
docstring is the one-sentence description the Config page shows.
"""

from hassette_wire import HassettePart
from pydantic import JsonValue


def setting_ui(
    group: HassettePart, label: str, *, unit: str | None = None, unset: str | None = None, follows: str | None = None
) -> dict[str, JsonValue]:
    """Return the ``json_schema_extra`` for one setting.

    Args:
        group: The part of Hassette it's listed under.
        label: Its plain name.
        unit: What follows a number: "30 days".
        unset: Stands for an empty value.
        follows: The official name of the setting this one takes its value from until someone sets it.
    """
    hints = {"unit": unit, "unset": unset, "follows": follows}
    return {"ui": {"group": group.value, "label": label, **{key: value for key, value in hints.items() if value}}}

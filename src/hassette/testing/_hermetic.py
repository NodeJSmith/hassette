"""Hermetic settings sources shared by the app and Hassette config test builders."""

from typing import Any

from pydantic_settings import PydanticBaseSettingsSource


class HermeticSources:
    """Settings mixin that reads only the values passed to the constructor.

    No environment, ``.env``, TOML, or secrets files. Because the values are constructor arguments,
    each construction validates only its own input, and `HassetteConfig.reload` replays it.

    List it before the settings base class so its `settings_customise_sources` replaces the base's sources.
    """

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type,  # noqa: ARG003 - pydantic-settings passes it by keyword, so it keeps its name
        init_settings: PydanticBaseSettingsSource,
        *_args: Any,
        **_kwargs: Any,
    ) -> tuple[PydanticBaseSettingsSource]:
        return (init_settings,)

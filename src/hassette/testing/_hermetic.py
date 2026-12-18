"""Hermetic settings construction shared by the app and Hassette config test builders.

A hermetic settings class reads its values only from the input given to `build_hermetic`: no
environment, ``.env``, TOML, or secrets files. The input travels in a `ContextVar`, so builds running
at the same time in other threads or asyncio tasks each read their own input without a lock.
"""

from collections.abc import Callable
from contextvars import ContextVar
from typing import Any, TypeVar

from pydantic_settings.sources import InitSettingsSource

T = TypeVar("T")

HERMETIC_INPUT: ContextVar[dict[str, Any]] = ContextVar("hermetic_input")


class HermeticSources:
    """Settings mixin whose only source is the input of the enclosing `build_hermetic` call.

    List it before the settings base class so its `settings_customise_sources` replaces the base's sources.
    Construct such a class only through `build_hermetic`.
    """

    @classmethod
    def settings_customise_sources(cls, settings_cls: type, *_args: Any, **_kwargs: Any) -> tuple[InitSettingsSource]:
        try:
            settings_input = HERMETIC_INPUT.get()
        except LookupError:
            raise RuntimeError(f"{settings_cls.__name__} must be constructed through build_hermetic()") from None
        return (InitSettingsSource(settings_cls, init_kwargs=settings_input),)  # pyright: ignore[reportArgumentType]


def build_hermetic(settings_cls: Callable[..., T], settings_input: dict[str, Any], **init_args: Any) -> T:
    """Construct a `HermeticSources` settings class whose values come only from `settings_input`.

    Args:
        settings_cls: A settings class with `HermeticSources` first in its bases.
        settings_input: The setting values to validate.
        **init_args: Constructor arguments that aren't setting values (e.g. ``config_file=[]``).

    Returns:
        The validated settings instance.
    """
    token = HERMETIC_INPUT.set(settings_input)
    try:
        return settings_cls(**init_args)
    finally:
        HERMETIC_INPUT.reset(token)

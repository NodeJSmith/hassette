"""App factory for creating app instances with config validation."""

import inspect
from difflib import get_close_matches
from logging import getLogger
from typing import TYPE_CHECKING
from warnings import warn

from pydantic import AliasChoices, AliasPath
from pydantic.fields import FieldInfo

from hassette.app.app_config import AppConfig
from hassette.app.config_sources import app_setting_sources
from hassette.app.loader import cached_load_error, load_app_class_from_manifest
from hassette.core.app_lifecycle.common import CLASS_LOAD_FAILED_PREFIX, failure_reason
from hassette.schemas.app_config_shape import INSTANCE_NAME_KEY, configs_by_name
from hassette.utils.exception_utils import get_short_traceback

SUGGESTION_CUTOFF = 0.5
"""``difflib`` similarity a declared key needs to be offered as a "did you mean" suggestion.

Looser than difflib's 0.6 default: a wrong guess costs a glance, a missing one leaves the user hunting."""

if TYPE_CHECKING:
    from collections.abc import Collection

    from hassette import Hassette
    from hassette.app import App
    from hassette.config.classes import AppManifest
    from hassette.core.app_lifecycle.common import ActionOutcomes
    from hassette.core.app_lifecycle.registry import AppRegistry


class AppFactory:
    """Creates app instances from manifests with config validation.

    Handles class loading, caching, and Pydantic validation.
    """

    def __init__(self, hassette: "Hassette", registry: "AppRegistry") -> None:
        self.hassette = hassette
        self.registry = registry
        self.logger = getLogger(f"{__name__}.AppFactory")

    def create_instances(
        self, app_key: str, manifest: "AppManifest", names: "Collection[str]", *, outcomes: "ActionOutcomes"
    ) -> "dict[str, App[AppConfig] | Exception]":
        """Create the named instances of an app; writes nothing to the registry.

        The caller picks names that are configured and neither running nor flagged as needing a Hassette restart.

        Args:
            app_key: The app key from configuration.
            manifest: The app manifest with config.
            names: The instances to create.
            outcomes: The app's outcomes; each failure is recorded there.

        Returns:
            Each name's new ``App``, or the exception that stopped it. A class that fails to load fails every name
            with the same exception. The caller writes each result's status and initializes the new instances.
        """
        app_class = self.load_class(app_key, manifest)
        if app_class is None:
            load_error = self.get_load_error(manifest)
            for name in names:
                outcomes.failed(name, f"{CLASS_LOAD_FAILED_PREFIX}{failure_reason(load_error)}")
            return dict.fromkeys(names, load_error)
        return {
            name: self.create_single_instance(app_key, manifest, name, app_class, outcomes=outcomes) for name in names
        }

    def create_single_instance(
        self,
        app_key: str,
        manifest: "AppManifest",
        instance_name: str,
        app_class: "type[App[AppConfig]]",
        *,
        outcomes: "ActionOutcomes",
    ) -> "App[AppConfig] | Exception":
        """Create a single app instance under the given name; writes nothing to the registry.

        A config that fails validation, or a constructor that raises, is recorded as the instance's
        failure in ``outcomes`` and returned.

        Args:
            app_key: The app key from configuration
            manifest: The app manifest with config
            instance_name: The name to create; ``manifest`` must configure it
            app_class: The already-loaded app class to instantiate
            outcomes: The app's outcomes

        Returns:
            The new instance, or the exception that stopped it.
        """
        # Each instance config's name is set by AppManifest.model_post_init (resolve_instance_name).
        config_dict = configs_by_name(manifest.app_config)[instance_name]

        try:
            validated = app_class.app_config_cls.model_validate(config_dict)
            if validated.instance_name != instance_name:
                # The registry files an app under its own name, and callers read it back by the configured one.
                raise ValueError(
                    f"{app_class.app_config_cls.__name__} resolved instance_name to {validated.instance_name!r} from "
                    f"{instance_name!r}; a config class must not alias or transform instance_name"
                )
            warn_unrecognized_config_keys(
                app_key=app_key,
                manifest=manifest,
                instance_name=instance_name,
                config_dict=config_dict,
                validated=validated,
            )
            self.record_setting_sources(app_key, config_dict, validated)
            return app_class(
                hassette=self.hassette,
                app_config=validated,
                app_key=app_key,
                app_manifest=manifest,
                debug_capture=self.registry.is_debug_captured(app_key, instance_name),
            )
        except Exception as exc:
            self.logger.error(
                "Failed to validate/init config for %s (%s):\n%s",
                instance_name,
                app_class.__name__,
                get_short_traceback(),
            )
            outcomes.failed(instance_name, failure_reason(exc))
            return exc

    def record_setting_sources(self, app_key: str, config_dict: dict, validated: AppConfig) -> None:
        """Note on ``validated`` where each of its settings came from, for the web API.

        A failure is logged and leaves the sources empty: it must not stop the app from starting.
        """
        config = self.hassette.config
        try:
            validated._setting_sources = app_setting_sources(
                validated,
                config_dict,
                lambda key: config.state.source_of(f"apps.{app_key}.config.{key}"),
                config.boot_environ,
            )
        except Exception:
            self.logger.warning("Can't work out where the settings of '%s' came from", app_key, exc_info=True)

    def load_class(self, app_key: str, manifest: "AppManifest") -> "type[App[AppConfig]] | None":
        """Return the app's class from the code currently loaded, or None if it can't be loaded."""
        # The loader would re-raise this cached failure; checking here keeps it from being logged at ERROR again.
        if cached_load_error(manifest.full_path, manifest.class_name) is not None:
            self.logger.debug("Not creating '%s': its class already failed to load from this code", app_key)
            return None

        try:
            return load_app_class_from_manifest(manifest, config=self.hassette.config)
        except Exception:
            self.logger.error("Failed to load app class for '%s':\n%s", app_key, get_short_traceback())
            return None

    def get_load_error(self, manifest: "AppManifest") -> Exception:
        """Get the error that caused class loading to fail."""
        if (error := cached_load_error(manifest.full_path, manifest.class_name)) is not None:
            return error
        return RuntimeError(f"Unknown error loading class for {manifest.class_name}")


def warn_unrecognized_config_keys(
    app_key: str,
    manifest: "AppManifest",
    instance_name: str,
    config_dict: dict,
    validated: AppConfig,
) -> None:
    """Warn about config keys a typed ``AppConfig`` subclass absorbed as extras.

    ``AppConfig`` allows extras so a bare ``App[AppConfig]`` can take arbitrary config. A subclass
    that declares its own fields signals the app expects a known shape, so a leftover extra there
    is almost always a typo that would otherwise leave the intended field silently at its default.

    Only keys from the instance's own config are considered: pydantic-settings also folds
    unrecognized ``.env`` entries into ``model_extra``, and those are not the user's app config.
    """
    config_cls = type(validated)
    if not declares_own_fields(config_cls) or not validated.model_extra:
        return

    # ``instance_name`` is required under its literal name, so it can land in extras when an alias renames the field.
    unrecognized = [key for key in validated.model_extra if key in config_dict and key != INSTANCE_NAME_KEY]
    if not unrecognized:
        return

    accepted_keys = accepted_config_keys(config_cls)
    lines = []
    for key in unrecognized:
        if key in accepted_keys:
            # An accepted key left in extras either heads an ``AliasPath`` whose nested value is missing, or lost to
            # an earlier ``AliasChoices`` source present in the same config. Suggesting the key itself would be noise.
            lines.append(
                f"  {key!r} (accepted key, but its value went unused: check the nested path, or whether "
                "another alias for the same field took precedence)"
            )
            continue
        matches = get_close_matches(key, accepted_keys, n=1, cutoff=SUGGESTION_CUTOFF)
        lines.append(f"  {key!r} (did you mean {matches[0]!r}?)" if matches else f"  {key!r}")

    msg = (
        f"{config_cls.__name__} - {manifest.display_name} ({app_key}, instance {instance_name!r}) - "
        "Unrecognized configuration key(s) don't match any declared field:\n"
        + "\n".join(lines)
        + f"\nCheck the spelling against the fields declared on {config_cls.__name__}."
    )
    warn(msg, stacklevel=2)


def declares_own_fields(config_cls: type[AppConfig]) -> bool:
    """Whether a class not in ``AppConfig``'s own MRO declares a field, new or overriding an inherited one.

    Plain mixins count too, on either side of ``AppConfig`` in the bases: pydantic collects field
    annotations from every class in the MRO.
    """
    appconfig_mro = set(AppConfig.__mro__)
    own_classes = [klass for klass in config_cls.__mro__ if klass not in appconfig_mro]
    return any(name in config_cls.model_fields for klass in own_classes for name in inspect.get_annotations(klass))


def accepted_config_keys(config_cls: type[AppConfig]) -> list[str]:
    """Return the top-level keys ``config_cls`` actually populates its fields from.

    A field with an alias is populated by that alias, not by its attribute name, unless the model
    enables ``validate_by_name``; suggesting the attribute name there would point at another extra.
    """
    model_config = config_cls.model_config
    # Pydantic's two switches: aliases are honored unless ``validate_by_alias=False``; attribute names are
    # honored for aliased fields only when ``validate_by_name`` (or its older spelling ``populate_by_name``)
    # is set; an explicit ``validate_by_name`` wins over the legacy flag. Turning aliases off makes the attribute
    # name the only key that works.
    by_alias = model_config.get("validate_by_alias", True)
    by_name = model_config.get("validate_by_name", model_config.get("populate_by_name", False))

    keys: list[str] = []
    for name, field in config_cls.model_fields.items():
        aliases = field_alias_keys(field) if by_alias else []
        if not aliases:
            keys.append(name)  # unaliased field, or aliases disabled: the attribute name is the key
            continue
        keys.extend(aliases)
        if by_name:
            keys.append(name)
    return keys


def field_alias_keys(field: FieldInfo) -> list[str]:
    """Top-level config keys a field's validation alias (or plain alias) accepts."""
    alias = field.validation_alias if field.validation_alias is not None else field.alias
    choices = alias.choices if isinstance(alias, AliasChoices) else [alias]
    keys: list[str] = []
    for choice in choices:
        if isinstance(choice, str):
            keys.append(choice)
        elif isinstance(choice, AliasPath) and isinstance(choice.path[0], str):
            keys.append(choice.path[0])
    return keys

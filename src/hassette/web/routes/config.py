"""Configuration endpoint."""

from typing import TYPE_CHECKING, Any

from fastapi import APIRouter
from hassette_wire import ConfigSchemaResponse

from hassette.config import HassetteConfig
from hassette.config.defaults import get_defaults_dict
from hassette.web.config_view import build_config_view, mask_app_config, resolve_app_config_cls
from hassette.web.dependencies import HassetteDep
from hassette.web.mappers import config_reload_error_from, pending_restart_from, unread_files_from

if TYPE_CHECKING:
    from hassette import Hassette

router = APIRouter(tags=["config"])


@router.get("/config", response_model=ConfigSchemaResponse)
async def get_config(hassette: HassetteDep) -> ConfigSchemaResponse:
    """Return the complete Hassette configuration as a JSON schema plus current values.

    ``config_schema`` is the fully-inlined JSON schema derived from the
    ``HassetteConfig`` class (all ``$ref``/``$defs`` resolved server-side).
    ``config_values`` is the current configuration serialized to JSON with
    any ``SecretStr`` field replaced by a masked placeholder — the plaintext
    value is never sent over the wire. Every setting and nested group is present;
    only ``apps.apps``, the app tables as written, is left out. ``config_defaults``
    mirrors the shape of ``config_values`` and holds each field's default for the
    running mode, omitting fields that have none.
    """
    schema = HassetteConfig.model_json_schema()
    # apps.apps is the app tables as written, secrets and all; apps.manifests carries the same entries, masked below
    values = hassette.config.model_dump(mode="json", exclude={"apps": {"apps"}})
    view = build_config_view(schema, values)
    view["config_values"] = _mask_manifest_configs(hassette, view["config_values"])
    view["config_defaults"] = _with_mode_defaults(view["config_defaults"], dev=hassette.config.dev_mode)
    state = hassette.config.state
    return ConfigSchemaResponse(
        **view,
        pending_restart=pending_restart_from(state),
        reload_error=config_reload_error_from(state.rejected),
        config_sources=state.setting_sources(),
        last_read_at=state.loaded_at.timestamp(),
        unread_files=unread_files_from(state),
    )


def _with_mode_defaults(defaults: dict[str, Any], *, dev: bool) -> dict[str, Any]:
    """Return the schema defaults overlaid with the dev or production ones, which apply to an unset setting."""
    merged = dict(defaults)
    for key, value in get_defaults_dict(dev=dev).items():
        merged[key] = {**merged.get(key, {}), **value} if isinstance(value, dict) else value
    return merged


def _mask_manifest_configs(hassette: "Hassette", config_values: dict[str, Any]) -> dict[str, Any]:
    """Mask ``app_config`` inside each manifest so secrets never leak via the global endpoint.

    ``HassetteConfig`` types ``app_config`` as ``dict[str, Any]``, so the schema-driven
    masking in ``build_config_view`` has no ``writeOnly``/``format: password`` markers to
    act on. This post-processing step resolves each app's real config class via
    ``resolve_app_config_cls`` and re-masks with the type-accurate schema. When no schema
    is available, every value is masked as a safe floor.
    """
    manifests = config_values.get("apps", {}).get("manifests")
    if not manifests:
        return config_values

    masked_manifests = {}
    for app_key, manifest_dict in manifests.items():
        raw_config = manifest_dict.get("app_config")
        if raw_config is None:
            masked_manifests[app_key] = manifest_dict
            continue
        app_config_cls = resolve_app_config_cls(hassette, app_key)
        masked_manifests[app_key] = {**manifest_dict, "app_config": mask_app_config(app_config_cls, raw_config)}

    return {**config_values, "apps": {**config_values["apps"], "manifests": masked_manifests}}

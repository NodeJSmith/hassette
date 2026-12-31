"""App management endpoints."""

import asyncio
from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from http import HTTPStatus
from logging import getLogger
from typing import TYPE_CHECKING, Any, assert_never

from fastapi import APIRouter, Depends, Request
from fastapi.types import DecoratedCallable
from hassette_wire import (
    ActionResponse,
    AppAction,
    AppConfigResponse,
    AppInstanceSettings,
    AppListResponse,
    AppSource,
    AppSummary,
    DebugCaptureRequest,
    DebugCaptureResponse,
    EntityCommandResponse,
    InstanceDebugCapture,
    InstanceOutcome,
    ProblemCode,
    ReloadRequest,
    ReloadResponse,
)

from hassette.app.app_config import AppConfig
from hassette.config.classes import AppManifest
from hassette.exceptions import (
    AppActionsClosedError,
    AppBlockedError,
    AppBootstrapNotReleasedError,
    AppRemovedError,
    ReloadConfigInvalidError,
)
from hassette.integration.declarations import CommandDispatchResult, IntegrationPlatform
from hassette.schemas.app_config_shape import INSTANCE_NAME_KEY, configured_instance_names, normalize_app_config
from hassette.schemas.app_outcomes import InstanceOutcome as CoreInstanceOutcome
from hassette.schemas.app_outcomes import OutcomeResult
from hassette.schemas.app_snapshots import AppFullSnapshot
from hassette.types.enums import DEFAULT_BLOCKING_IO_BEHAVIOR
from hassette.web.config_view import (
    app_instance_settings,
    by_field_name,
    deref_schema,
    mask_setting_values,
    resolve_app_config_cls,
)
from hassette.web.dependencies import HassetteDep, RuntimeDep, TelemetryDep, require_valid_app_key
from hassette.web.errors import (
    WebApiError,
    app_not_found,
    instance_not_found,
    problem_responses,
    source_not_found,
)
from hassette.web.mappers import (
    app_list_response_from,
    app_summary_from,
    instance_outcome_from,
    reload_response_from,
)
from hassette.web.utils import peer_address_or_unknown

if TYPE_CHECKING:
    from hassette import Hassette
    from hassette.config.config import HassetteConfig

LOGGER = getLogger(__name__)

#: Past-tense verb for each action's success log line.
ACTION_PAST_TENSE: dict[AppAction, str] = {"start": "Started", "stop": "Stopped", "reload": "Reloaded"}

#: ``AppManifest`` fields injected into the config view's schema (see ``_build_app_config_schema``).
MANIFEST_FIELDS = ("enabled", "autostart")
#: The manifest field described in the schema. Not ``enabled``, so an app's own field by that name stands alone.
MANIFEST_SCHEMA_FIELDS = ("autostart",)
MANIFEST_FIELD_SCHEMAS: dict[str, dict[str, Any]] = {
    name: schema
    for name, schema in AppManifest.model_json_schema()["properties"].items()
    if name in MANIFEST_SCHEMA_FIELDS
}

# Base AppConfig fields are already in the schema via class inheritance; manifest fields
# are served beside them. The Config tab keeps its own list of these (``EVERY_APP`` in ``config-model.ts``).
FRAMEWORK_FIELDS: list[str] = sorted(set(AppConfig.model_fields.keys()) | set(MANIFEST_FIELDS))


# Operation-specific problem codes each shared validator or helper can raise. Routes compose their
# ``problem_responses(...)`` from these, so a helper that starts raising a new code changes one
# tuple here; the test-time check in tests/support/problem_codes.py catches a missed one.
APP_KEY_CODES = (ProblemCode.INVALID_APP_KEY,)
"""Codes ``require_valid_app_key`` raises."""

KNOWN_APP_CODES = (ProblemCode.APP_NOT_FOUND,)
"""Codes ``_require_known_app`` raises."""

DEBUG_CAPTURE_CODES = (*APP_KEY_CODES, *KNOWN_APP_CODES)
"""Codes the app-wide debug-capture route raises."""

INSTANCE_DEBUG_CAPTURE_CODES = (*DEBUG_CAPTURE_CODES, ProblemCode.INSTANCE_NOT_FOUND)
"""Codes the instance debug-capture route raises."""

INSTANCE_ROUTE_CODES = (
    *APP_KEY_CODES,
    *KNOWN_APP_CODES,
    ProblemCode.INSTANCE_NOT_FOUND,
)
"""Codes ``require_valid_app_key`` and ``_require_addressable_instance`` raise."""

STOP_ACTION_CODES = (
    *APP_KEY_CODES,
    *KNOWN_APP_CODES,
    ProblemCode.NEEDS_RESTART,
    ProblemCode.ACTION_FAILED,
)
"""Codes ``require_valid_app_key`` and ``_run_app_action`` raise for ``stop``, which never awaits bootstrap
release or checks the ``--app`` filter. Instance routes also declare ``INSTANCE_ROUTE_CODES``."""

ENTITY_COMMAND_CODES = (
    *APP_KEY_CODES,
    ProblemCode.APP_NOT_FOUND,
    ProblemCode.INSTANCE_NOT_FOUND,
    ProblemCode.INSTANCE_NOT_RUNNING,
    ProblemCode.ENTITY_NOT_DECLARED,
)
"""Codes ``require_valid_app_key`` and ``send_entity_command`` raise."""

ACTION_CODES = (*STOP_ACTION_CODES, ProblemCode.BOOTSTRAP_NOT_RELEASED, ProblemCode.APP_BLOCKED)
"""Codes ``require_valid_app_key`` and ``_run_app_action`` raise for ``start`` and ``reload``.

Instance routes also declare ``INSTANCE_ROUTE_CODES``.
"""


RELOAD_CODES = (ProblemCode.BOOTSTRAP_NOT_RELEASED, ProblemCode.RELOAD_CONFIG_INVALID)
"""The operation-specific codes ``reload_apps`` raises. Each means no app was reloaded."""


router = APIRouter(prefix="/apps", tags=["apps"])


def action_route(path: str, *codes: ProblemCode) -> Callable[[DecoratedCallable], DecoratedCallable]:
    """Register an app lifecycle action route: a POST answering 200 with an ``ActionResponse`` once it finishes."""
    return router.post(
        path,
        response_model=ActionResponse,
        responses=problem_responses(*codes),
        dependencies=[Depends(require_valid_app_key)],
    )


def _orphan_app_permitted(app_key: str, hassette: HassetteDep, action: AppAction) -> bool:
    """Return whether an app with no manifest may proceed with ``action``.

    An app with no manifest is only ever treated as "known" via its still-running instances
    for ``stop`` — ``AppLifecycleService.stop_instance()``/``stop_app()`` are
    deliberately permissive for an orphaned app (manifest gone from config, but the registry
    still has running instances), so the route lets the request through to match. ``start`` and
    ``reload`` are NOT extended the same permissiveness: there is nothing to start without a
    manifest, and their service-layer counterparts raise ``AppRemovedError`` for one, so admitting an
    orphaned app there would only delay the same 404.
    """
    return action == "stop" and bool(hassette.app_handler.registry.get_instances(app_key))


def _orphan_instance_permitted(app_key: str, instance_name: str, hassette: HassetteDep, action: AppAction) -> bool:
    """Whether ``instance_name`` is a still-tracked instance outside the app's current config.

    When an instance leaves the config while it is still running, it is orphaned until the pass stops it, and
    ``build_manifest_info`` keeps reporting it in ``instances``, after the configured ones. Only
    ``stop`` is permitted through, for the same reason as ``_orphan_app_permitted``:
    ``AppLifecycleService.stop_instance()`` matches this permissiveness, while
    ``start_instance``/``reload_instance`` report an unconfigured name as a failed outcome, so
    admitting them here would turn a clear 404 into a 500.
    """
    return action == "stop" and instance_name in hassette.app_handler.registry.get_instances(app_key)


def _require_known_app(app_key: str, hassette: HassetteDep, action: AppAction) -> None:
    """Validate that ``app_key`` is known, or is an orphaned app that ``action`` still permits."""
    if hassette.app_handler.registry.get_manifest(app_key) is not None:
        return
    if _orphan_app_permitted(app_key, hassette, action):
        return
    raise app_not_found(app_key)


def _require_manifest(app_key: str, hassette: HassetteDep) -> AppManifest:
    """Return the manifest for ``app_key``, or reject with ``app_not_found`` (orphans included)."""
    manifest = hassette.app_handler.registry.get_manifest(app_key)
    if manifest is None:
        raise app_not_found(app_key)
    return manifest


def _require_addressable_instance(app_key: str, instance_name: str, hassette: HassetteDep, action: AppAction) -> None:
    """Validate that ``app_key`` is known and ``instance_name`` is addressable for ``action``.

    ``_run_app_action`` runs this before the action so an unknown name returns a fast 404 without waiting for a
    pass. The pass checks the name again, since the config can change while the action waits.

    A name outside the config is admitted only for ``stop``, on an orphaned app that ``action`` still
    permits (see ``_orphan_app_permitted``'s docstring for the rationale) or a still-tracked instance
    whose config block was removed (see ``_orphan_instance_permitted``).
    """
    manifest = hassette.app_handler.registry.get_manifest(app_key)
    if manifest is None and not _orphan_app_permitted(app_key, hassette, action):
        raise app_not_found(app_key)
    configured = manifest is not None and instance_name in configured_instance_names(manifest.app_config)
    if not configured and not _orphan_instance_permitted(app_key, instance_name, hassette, action):
        raise instance_not_found(app_key, instance_name)


async def _run_app_action(
    action: AppAction,
    app_key: str,
    hassette: HassetteDep,
    request: Request,
    operation: Callable[[], Awaitable[Sequence[CoreInstanceOutcome]]],
    instance_name: str | None = None,
) -> ActionResponse:
    """Run one app lifecycle action behind the shared validation, error mapping, and logging.

    Every start/stop/reload endpoint goes through this. The action finishes before the response is
    sent, and ``operation()`` returns what it did to each instance it targeted. It may wait first, behind
    whatever apps Hassette is already starting or stopping, and it runs even if the client stops waiting.
    The worst outcome sets the status (spec 140): any ``failed`` instance gives
    500 ``action_failed``, otherwise any ``refused`` one gives 409 ``needs_restart``, otherwise 200.
    Both error bodies list every instance's outcome, as the 200 body does.

    ``AppBootstrapNotReleasedError`` maps to a retryable 409. It is only reachable from
    start/reload — ``stop_app`` never awaits bootstrap release.

    ``AppBlockedError`` also maps to a non-retryable 409: the app is excluded by the ``--app``
    filter, so start/reload was rejected outright. An instance the pass stopped on the way rides
    along in the body.
    ``AppRemovedError`` (the manifest vanished while the action waited) maps to ``app_not_found`` the same way.

    ``instance_name`` is set by the instance routes. It selects ``_require_addressable_instance`` over
    ``_require_known_app``, and is echoed back on the response as-is so a caller can confirm the server
    acted on the instance it intended. The app key's format is already checked: ``action_route`` attaches
    ``require_valid_app_key`` to every route that calls this.
    """
    if instance_name is not None:
        _require_addressable_instance(app_key, instance_name, hassette, action)
    else:
        _require_known_app(app_key, hassette, action)
    outcomes = await _await_operation(app_key, operation)
    wire_outcomes = [instance_outcome_from(outcome) for outcome in outcomes]
    if (code := _problem_code_for(outcomes)) is not None:
        raise WebApiError(code, action_detail(action, app_key, outcomes), outcomes=wire_outcomes)
    LOGGER.info("%s app %s (source=%s)", ACTION_PAST_TENSE[action], app_key, peer_address_or_unknown(request))
    return ActionResponse(app_key=app_key, action=action, instance_name=instance_name, outcomes=wire_outcomes)


@contextmanager
def _actions_unavailable_as_problems() -> Iterator[None]:
    """Map the errors that mean no app action can run right now, whichever app it is for."""
    try:
        yield
    except AppBootstrapNotReleasedError as exc:
        raise WebApiError(
            ProblemCode.BOOTSTRAP_NOT_RELEASED, "App bootstrap prerequisites are not ready yet; retry later"
        ) from exc
    except AppActionsClosedError as exc:
        raise WebApiError(ProblemCode.INTERNAL_ERROR, str(exc)) from exc


async def _await_operation(
    app_key: str, operation: Callable[[], Awaitable[Sequence[CoreInstanceOutcome]]]
) -> Sequence[CoreInstanceOutcome]:
    """Await ``operation`` and map the exceptions it can raise to their problem codes.

    See ``_run_app_action`` for why each mapping exists.
    """
    try:
        with _actions_unavailable_as_problems():
            return await operation()
    except AppBlockedError as exc:
        raise WebApiError(
            ProblemCode.APP_BLOCKED,
            f"App {app_key!r} is blocked by the --app filter",
            outcomes=_wire_outcomes_or_none(exc.outcomes),
        ) from exc
    except AppRemovedError as exc:
        raise app_not_found(app_key, outcomes=_wire_outcomes_or_none(exc.outcomes)) from exc


def _wire_outcomes_or_none(outcomes: Sequence[CoreInstanceOutcome]) -> list[InstanceOutcome] | None:
    """The wire outcomes of an action rejected partway, or ``None`` when it acted on no instance."""
    return [instance_outcome_from(outcome) for outcome in outcomes] or None


def _problem_code_for(outcomes: Sequence[CoreInstanceOutcome]) -> ProblemCode | None:
    """The problem code the worst outcome calls for, or ``None`` when every instance succeeded."""
    if any(outcome.result is OutcomeResult.FAILED for outcome in outcomes):
        return ProblemCode.ACTION_FAILED
    if any(outcome.result is OutcomeResult.REFUSED for outcome in outcomes):
        return ProblemCode.NEEDS_RESTART
    return None


def action_detail(action: AppAction, app_key: str, outcomes: Sequence[CoreInstanceOutcome]) -> str:
    """The problem ``detail`` of an action that didn't succeed on every instance.

    Names each instance that didn't succeed, with its reason, after a count of what the others did
    when the action targeted more than one. The CLI and the web UI's toast show only this line, so
    it is their whole view of a partial outcome.
    """
    not_succeeded = [outcome for outcome in outcomes if outcome.result is not OutcomeResult.SUCCEEDED]
    parts = [describe_not_succeeded(outcome) for outcome in not_succeeded]
    if len(outcomes) > 1:
        left = [f"{outcome.instance_name!r} left stopped" for outcome in outcomes if outcome.left_stopped]
        done = len(outcomes) - len(not_succeeded) - len(left)
        verb = ACTION_PAST_TENSE[action]
        parts = [f"{verb} {done} of {len(outcomes)} instances of app {app_key!r}", *left, *parts]
    return "; ".join(parts)


def describe_not_succeeded(outcome: CoreInstanceOutcome) -> str:
    """One instance's part of ``action_detail``: its name and why it failed or was refused."""
    if outcome.result is OutcomeResult.REFUSED:
        return f"{outcome.instance_name!r} {outcome.reason or 'needs a hassette restart'}"
    restart = "; it needs a hassette restart" if outcome.needs_restart else ""
    return f"{outcome.instance_name!r} failed: {outcome.reason}{restart}"


def _build_config_response(
    app_key: str,
    manifest: AppManifest,
    config_schema: dict[str, Any] | None,
    instances: list[AppInstanceSettings],
    hassette_defaults: dict[str, str | None],
) -> AppConfigResponse:
    return AppConfigResponse(
        app_key=app_key,
        filename=manifest.filename,
        class_name=manifest.class_name,
        enabled=manifest.enabled,
        autostart=manifest.autostart,
        framework_fields=FRAMEWORK_FIELDS,
        config_schema=config_schema,
        instances=instances,
        hassette_defaults=hassette_defaults,
    )


def hassette_defaults_for(config: "HassetteConfig") -> dict[str, str | None]:
    """What the app settings that fall back to Hassette's own come to while an app leaves them unset."""
    logs = config.logging
    # The levels of the loggers an app instance owns: its lifecycle logger and those of its child resources.
    levels = {logs.app_handler, logs.bus_service, logs.scheduler_service, logs.api, logs.state_proxy, logs.task_bucket}
    return {
        "log_level": logs.apps,
        "framework_log_level": next(iter(levels)) if len(levels) == 1 else None,
        "blocking_io_behavior": str(config.blocking_io.behavior or DEFAULT_BLOCKING_IO_BEHAVIOR),
    }


def _instance_settings(
    hassette: "Hassette", app_key: str, manifest: AppManifest, app_config_cls: type[AppConfig] | None
) -> list[AppInstanceSettings]:
    """Each configured instance's settings: all of them for a running one, else what its config entry sets."""
    settings: list[AppInstanceSettings] = []
    for entry in normalize_app_config(manifest.app_config):
        name = str(entry.get(INSTANCE_NAME_KEY, ""))
        app = hassette.app_handler.registry.get(app_key, name)
        config = getattr(app, "app_config", None)  # None for an instance that has no live app
        if app is not None and isinstance(config, AppConfig) and config._setting_sources:
            settings.append(app_instance_settings(app_config_cls, app))
            continue
        sources = {key: hassette.config.state.source_of(f"apps.{app_key}.config.{key}") for key in entry}
        settings.append(
            AppInstanceSettings(
                instance_name=name,
                complete=False,
                values=by_field_name(app_config_cls, mask_setting_values(app_config_cls, entry)),
                sources=by_field_name(app_config_cls, sources),
            )
        )
    return settings


def _build_app_config_schema(app_config_cls: type[AppConfig]) -> dict[str, Any]:
    """Build the deref'd schema of an app config, keyed by field name, with its defaults masked like its values.

    Only each field's own default is served. A default nested inside a model's schema isn't shown anywhere, and
    masking it would need the nested model's types, so it is left out. The manifest's ``autostart`` is injected
    so the Config tab can describe it alongside config fields.
    """
    # merge_ref_siblings keeps the default and docstring a field writes beside an enum or model $ref
    plain_schema = deref_schema(app_config_cls.model_json_schema(by_alias=False), merge_ref_siblings=True)
    config_props: dict[str, Any] = {}
    for name, node in plain_schema.get("properties", {}).items():
        served = _without_defaults(node)
        if "default" in node:
            served["default"] = mask_setting_values(app_config_cls, {name: node["default"]})[name]
        config_props[name] = served
    return {**plain_schema, "properties": {**MANIFEST_FIELD_SCHEMAS, **config_props}}


def _without_defaults(node: Any) -> Any:
    """Return a schema node with no ``default`` keyword at any depth. A property *named* default stays."""
    if isinstance(node, list):
        return [_without_defaults(item) for item in node]
    if not isinstance(node, dict):
        return node
    return {
        key: {name: _without_defaults(sub) for name, sub in value.items()}
        if key in ("properties", "patternProperties")
        else _without_defaults(value)
        for key, value in node.items()
        if key != "default"
    }


@router.get(
    "",
    response_model=AppListResponse,
    responses=problem_responses(ProblemCode.TELEMETRY_UNAVAILABLE),
)
async def get_apps(runtime: RuntimeDep, telemetry: TelemetryDep) -> AppListResponse:
    """Return every app in the current config, plus a removed one while an instance is flagged needs-restart.

    The app spine is queried from the ``app_manifests`` DB table (``telemetry_unavailable`` on
    failure) and overlaid with live runtime state via
    ``RuntimeQueryService.overlay_listed_manifest_rows()``, which leaves out the other removed apps
    (see ``listed_apps``). ``GET /apps/{app_key}`` still answers for any of them.
    """
    db_rows = await telemetry.get_all_app_manifests()
    listing = runtime.app_listing(runtime.overlay_listed_manifest_rows(db_rows))

    full_snapshot = AppFullSnapshot(
        manifests=listing.manifests,
        only_apps=tuple(runtime.get_registry_only_apps()),
    )
    return app_list_response_from(full_snapshot, boot_id=listing.boot_id, entity_revision=listing.entity_revision)


@router.get(
    "/{app_key}",
    response_model=AppSummary,
    responses=problem_responses(*APP_KEY_CODES, ProblemCode.TELEMETRY_UNAVAILABLE, ProblemCode.APP_NOT_FOUND),
    dependencies=[Depends(require_valid_app_key)],
)
async def get_app(app_key: str, runtime: RuntimeDep, telemetry: TelemetryDep) -> AppSummary:
    """Return a single persisted app, overlaid with live runtime state.

    Queries the ``app_manifests`` DB table directly instead of the in-memory registry, so an
    app with historical telemetry but no loaded manifest returns 200 instead of 404. A DB
    failure answers ``telemetry_unavailable``; a genuinely unknown ``app_key`` answers
    ``app_not_found``.
    """
    db_row = await telemetry.get_app_manifest(app_key)
    if db_row is None:
        raise app_not_found(app_key)

    return app_summary_from(runtime.overlay_manifest_rows([db_row])[0])


@router.post("/reload", response_model=ReloadResponse, responses=problem_responses(*RELOAD_CODES))
async def reload_apps(hassette: HassetteDep, request: Request, body: ReloadRequest | None = None) -> ReloadResponse:
    """Load edited app code and config, and restart every running or failed app, or only the affected ones.

    Without a body, or with ``changed_only`` false, all app code is imported again and the apps restart even when
    nothing changed. With ``changed_only`` true, only the edited files and the files that import them are, and only the
    apps an edit affects restart. An app stopped by hand stays stopped. Answers 200 once every restart has finished or
    failed: see ``counts``. When the config is invalid, answers 409 and reloads nothing.
    """
    changed_only = body is not None and body.changed_only
    handler = hassette.app_handler
    try:
        with _actions_unavailable_as_problems():
            reloads = await (handler.reload_changed() if changed_only else handler.reload_all())
    except ReloadConfigInvalidError as exc:
        raise WebApiError(ProblemCode.RELOAD_CONFIG_INVALID, str(exc)) from exc
    response = reload_response_from(reloads)
    LOGGER.info(
        "Reloaded %s apps: %d succeeded, %d failed, %d refused (source=%s)",
        "changed" if changed_only else "all",
        response.counts.succeeded,
        response.counts.failed,
        response.counts.refused,
        peer_address_or_unknown(request),
    )
    return response


@action_route("/{app_key}/start", *ACTION_CODES)
async def start_app(app_key: str, hassette: HassetteDep, request: Request) -> ActionResponse:
    """Start every instance of the app, and report what the start did to each one."""
    return await _run_app_action("start", app_key, hassette, request, lambda: hassette.app_handler.start_app(app_key))


@action_route("/{app_key}/stop", *STOP_ACTION_CODES)
async def stop_app(app_key: str, hassette: HassetteDep, request: Request) -> ActionResponse:
    """Stop every instance of the app, and report what the stop did to each one."""
    return await _run_app_action("stop", app_key, hassette, request, lambda: hassette.app_handler.stop_app(app_key))


@action_route("/{app_key}/reload", *ACTION_CODES)
async def reload_app(app_key: str, hassette: HassetteDep, request: Request) -> ActionResponse:
    """Restart the app's instances on the code already loaded, and report the result for each.

    An instance stopped by hand is left stopped, and its outcome has ``left_stopped`` set.
    """
    return await _run_app_action("reload", app_key, hassette, request, lambda: hassette.app_handler.reload_app(app_key))


@action_route("/{app_key}/instances/{instance_name}/start", *INSTANCE_ROUTE_CODES, *ACTION_CODES)
async def start_instance(app_key: str, instance_name: str, hassette: HassetteDep, request: Request) -> ActionResponse:
    """Start one instance of the app by name, and report what the start did to it."""
    return await _run_app_action(
        "start",
        app_key,
        hassette,
        request,
        lambda: hassette.app_handler.start_instance(app_key, instance_name),
        instance_name=instance_name,
    )


@action_route("/{app_key}/instances/{instance_name}/stop", *INSTANCE_ROUTE_CODES, *STOP_ACTION_CODES)
async def stop_instance(app_key: str, instance_name: str, hassette: HassetteDep, request: Request) -> ActionResponse:
    """Stop one instance of the app by name, and report what the stop did to it."""
    return await _run_app_action(
        "stop",
        app_key,
        hassette,
        request,
        lambda: hassette.app_handler.stop_instance(app_key, instance_name),
        instance_name=instance_name,
    )


@action_route("/{app_key}/instances/{instance_name}/reload", *INSTANCE_ROUTE_CODES, *ACTION_CODES)
async def reload_instance(app_key: str, instance_name: str, hassette: HassetteDep, request: Request) -> ActionResponse:
    """Restart one instance on the code already loaded, and report what the reload did to it.

    One stopped by hand is left stopped, and its outcome has ``left_stopped`` set.
    """
    return await _run_app_action(
        "reload",
        app_key,
        hassette,
        request,
        lambda: hassette.app_handler.reload_instance(app_key, instance_name),
        instance_name=instance_name,
    )


@router.put("/{app_key}/debug", response_model=DebugCaptureResponse, responses=problem_responses(*DEBUG_CAPTURE_CODES))
async def set_app_debug_capture(
    app_key: str, body: DebugCaptureRequest, hassette: HassetteDep, request: Request
) -> DebugCaptureResponse:
    """Turn debug capture on or off for every instance of the app, and report each instance's capture state.

    ``enabled: true`` captures every configured instance; ``enabled: false`` ends capture for every instance of the
    app. Answers while a start, stop or reload is running, without waiting for it.
    """
    require_valid_app_key(app_key)
    _require_manifest(app_key, hassette)
    return _set_debug_capture(app_key, None, body.enabled, hassette, request)


@router.put(
    "/{app_key}/instances/{instance_name}/debug",
    response_model=DebugCaptureResponse,
    responses=problem_responses(*INSTANCE_DEBUG_CAPTURE_CODES),
)
async def set_instance_debug_capture(
    app_key: str, instance_name: str, body: DebugCaptureRequest, hassette: HassetteDep, request: Request
) -> DebugCaptureResponse:
    """Turn debug capture on or off for one configured instance, running or not, and report its capture state.

    A stopped instance gets its DEBUG levels when it next starts. A name outside the app's config is a 404, as for
    ``start``: a running orphan can only be stopped.
    """
    require_valid_app_key(app_key)
    manifest = _require_manifest(app_key, hassette)
    if instance_name not in configured_instance_names(manifest.app_config):
        raise instance_not_found(app_key, instance_name)
    return _set_debug_capture(app_key, instance_name, body.enabled, hassette, request)


def _set_debug_capture(
    app_key: str, instance_name: str | None, enabled: bool, hassette: HassetteDep, request: Request
) -> DebugCaptureResponse:
    """Apply a validated debug-capture change and build its response."""
    capture_by_instance = hassette.app_handler.set_debug_capture(app_key, instance_name, enabled)
    state = "on" if enabled else "off"
    target = app_key if instance_name is None else f"{app_key} instance {instance_name}"
    LOGGER.info("Set debug capture %s for app %s (source=%s)", state, target, peer_address_or_unknown(request))
    return DebugCaptureResponse(
        app_key=app_key,
        instance_name=instance_name,
        instances=[
            InstanceDebugCapture(instance_name=name, debug_capture=captured)
            for name, captured in capture_by_instance.items()
        ],
    )


@router.get(
    "/{app_key}/config",
    response_model=AppConfigResponse,
    responses=problem_responses(*APP_KEY_CODES, ProblemCode.APP_NOT_FOUND),
    dependencies=[Depends(require_valid_app_key)],
)
async def get_app_config(app_key: str, hassette: HassetteDep) -> AppConfigResponse:
    """Return each configured instance's settings and the app config's schema, secrets masked.

    A value is replaced by a masked placeholder where the config class's type for it can reach
    ``SecretStr``, ``SecretBytes`` or ``Secret[...]``. Other values are shown, keys the class
    doesn't declare included, except under a key spelled like a declared secret field.
    Plain ``str`` fields are never masked for having a secret-sounding name of their own.
    The ``config_schema`` is fully inlined (no ``$ref`` nodes remain) and keyed by field name,
    like ``instances[].values``.

    The config class comes from the running instance when the app is active, otherwise from
    the app class if it has already been loaded. When it can't be had (a disabled app whose
    class was never loaded), every value is masked and there is no schema. A class whose schema
    can't be generated has no schema either, though its values are masked by type as usual.
    """
    manifest = _require_manifest(app_key, hassette)

    app_config_cls = resolve_app_config_cls(hassette, app_key, manifest)
    config_schema = None
    if app_config_cls is not None:
        try:
            config_schema = _build_app_config_schema(app_config_cls)
        except Exception:
            LOGGER.warning("Failed to generate config schema for %s", app_key, exc_info=True)

    instances = _instance_settings(hassette, app_key, manifest, app_config_cls)
    return _build_config_response(app_key, manifest, config_schema, instances, hassette_defaults_for(hassette.config))


@router.get(
    "/{app_key}/source",
    response_model=AppSource,
    responses=problem_responses(
        *APP_KEY_CODES,
        ProblemCode.APP_NOT_FOUND,
        ProblemCode.SOURCE_UNAVAILABLE,
        ProblemCode.PATH_TRAVERSAL,
        ProblemCode.SOURCE_NOT_FOUND,
    ),
    dependencies=[Depends(require_valid_app_key)],
)
async def get_app_source(app_key: str, hassette: HassetteDep) -> AppSource:
    """Return the source code of the app file for the given app key."""
    manifest = _require_manifest(app_key, hassette)

    # Path traversal protection: full_path must resolve within the manifest's app_dir
    try:
        resolved = manifest.full_path.resolve()
        app_dir_resolved = manifest.app_dir.resolve()
    except (OSError, RuntimeError) as exc:
        LOGGER.warning("Failed to resolve paths for app %s", app_key, exc_info=True)
        raise WebApiError(ProblemCode.SOURCE_UNAVAILABLE, "Failed to resolve app path") from exc

    if not resolved.is_relative_to(app_dir_resolved):
        LOGGER.warning(
            "Path traversal attempt for app %s: %s is not within %s",
            app_key,
            resolved,
            app_dir_resolved,
        )
        raise WebApiError(ProblemCode.PATH_TRAVERSAL, "Path traversal not allowed")

    try:
        content = await asyncio.to_thread(resolved.read_text, encoding="utf-8")
    except FileNotFoundError as exc:
        raise source_not_found(app_key) from exc
    except (OSError, UnicodeDecodeError) as exc:
        LOGGER.warning("Failed to read source for app %s", app_key, exc_info=True)
        raise WebApiError(ProblemCode.SOURCE_UNAVAILABLE, "Failed to read app source") from exc

    return AppSource(
        app_key=app_key,
        filename=manifest.filename,
        content=content,
        line_count=len(content.splitlines()),
    )


def entity_command_route(path: str) -> Callable[[DecoratedCallable], DecoratedCallable]:
    """Register a declared-entity command route: a POST answering 202 once the command is dispatched."""
    return router.post(
        path,
        status_code=HTTPStatus.ACCEPTED,
        response_model=EntityCommandResponse,
        responses=problem_responses(*ENTITY_COMMAND_CODES),
        dependencies=[Depends(require_valid_app_key)],
    )


@entity_command_route("/{app_key}/instances/{instance_name}/buttons/{key}/press")
async def press_button(
    app_key: str, instance_name: str, key: str, hassette: HassetteDep, request: Request
) -> EntityCommandResponse:
    """Press a button an app instance declared, running its ``on_press`` handler."""
    return await send_entity_command(hassette, request, app_key, instance_name, key, IntegrationPlatform.BUTTON, None)


@entity_command_route("/{app_key}/instances/{instance_name}/switches/{key}/turn_on")
async def turn_on_switch(
    app_key: str, instance_name: str, key: str, hassette: HassetteDep, request: Request
) -> EntityCommandResponse:
    """Turn on a switch an app instance declared, running its ``on_toggle`` handler with ``True``."""
    return await send_entity_command(hassette, request, app_key, instance_name, key, IntegrationPlatform.SWITCH, True)


@entity_command_route("/{app_key}/instances/{instance_name}/switches/{key}/turn_off")
async def turn_off_switch(
    app_key: str, instance_name: str, key: str, hassette: HassetteDep, request: Request
) -> EntityCommandResponse:
    """Turn off a switch an app instance declared, running its ``on_toggle`` handler with ``False``."""
    return await send_entity_command(hassette, request, app_key, instance_name, key, IntegrationPlatform.SWITCH, False)


async def send_entity_command(
    hassette: HassetteDep,
    request: Request,
    app_key: str,
    instance_name: str,
    key: str,
    platform: IntegrationPlatform,
    value: bool | None,
) -> EntityCommandResponse:
    """Dispatch a press or toggle to the owning instance's handler, answering once its command event is published.

    ``IntegrationService.dispatch_command`` alone decides admission. Only after it refuses for ``not_running``
    does ``command_target_not_found`` look at config, to answer a target that doesn't exist with a 404 rather
    than "not running".
    """
    target = f"{app_key}/{instance_name}"
    result = await hassette.integration_service.dispatch_command(app_key, instance_name, key, platform, value)
    match result:
        case CommandDispatchResult.DISPATCHED:
            pass
        case CommandDispatchResult.NOT_DECLARED:
            raise WebApiError(
                ProblemCode.ENTITY_NOT_DECLARED,
                f"App instance '{target}' declares no {platform} {key!r}",
            )
        case CommandDispatchResult.NOT_RUNNING:
            not_found = command_target_not_found(app_key, instance_name, hassette)
            if not_found is not None:
                raise not_found
            raise WebApiError(ProblemCode.INSTANCE_NOT_RUNNING, f"App instance '{target}' isn't running")
        case _:
            assert_never(result)
    LOGGER.info(
        "Sent a %s command for %r of app instance %r (source=%s)",
        platform,
        key,
        target,
        peer_address_or_unknown(request),
    )
    return EntityCommandResponse(app_key=app_key, instance_name=instance_name, key=key, platform=platform.value)


def command_target_not_found(app_key: str, instance_name: str, hassette: HassetteDep) -> WebApiError | None:
    """The 404 for a refused command whose app or instance doesn't exist, or ``None`` when it exists.

    Runs only after admission refused the command, so it only chooses between a 404 and ``instance_not_running``
    and never decides whether a command runs. An app exists when it has a manifest or a tracked instance; an
    instance exists when its app's config names it or the registry still tracks it. Not the pre-dispatch helpers
    above (``_require_addressable_instance`` and the orphan rules), which check config before anything runs.
    """
    registry = hassette.app_handler.registry
    tracked = registry.get_instances(app_key)
    if registry.get_manifest(app_key) is None and not tracked:
        return app_not_found(app_key)
    if instance_name not in registry.configured_names(app_key) and instance_name not in tracked:
        return instance_not_found(app_key, instance_name)
    return None

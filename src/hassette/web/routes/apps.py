"""App management endpoints."""

import asyncio
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from logging import getLogger
from typing import Annotated, Any, assert_never

import tomli_w
from fastapi import APIRouter, Query, Request
from fastapi.types import DecoratedCallable
from hassette_wire import (
    ActionResponse,
    AppAction,
    AppConfigResponse,
    AppListResponse,
    AppSource,
    AppSummary,
    DebugCaptureRequest,
    DebugCaptureResponse,
    EntityCommandResponse,
    InstanceDebugCapture,
    InstanceOutcome,
    ProblemCode,
    ReloadAllResponse,
)

from hassette.app.app_config import AppConfig
from hassette.config.classes import AppManifest
from hassette.exceptions import (
    AppBlockedError,
    AppBootstrapNotReleasedError,
    AppRemovedError,
    ReloadBusyError,
    ReloadConfigInvalidError,
    ReloadSyntaxError,
)
from hassette.integration.declarations import CommandDispatchResult, IntegrationPlatform
from hassette.schemas.app_config_shape import configured_instance_names
from hassette.schemas.app_outcomes import InstanceOutcome as CoreInstanceOutcome
from hassette.schemas.app_outcomes import OutcomeResult, worst_result
from hassette.schemas.app_snapshots import AppFullSnapshot, tally_app_statuses
from hassette.web.auth.trusted_proxies import peer_address_or_unknown
from hassette.web.config_view import deref_schema, mask_app_config, mask_values, resolve_app_config_cls
from hassette.web.dependencies import HassetteDep, RuntimeDep, TelemetryDep
from hassette.web.errors import WebApiError, problem_responses
from hassette.web.mappers import (
    app_list_response_from,
    app_summary_from,
    instance_outcome_from,
    reload_all_response_from,
)

LOGGER = getLogger(__name__)

MAX_APP_KEY_LENGTH = 128
VALID_APP_KEY = re.compile(rf"^[a-zA-Z_][a-zA-Z0-9_.]{{0,{MAX_APP_KEY_LENGTH - 1}}}$")

#: Past-tense verb for each action's success log line.
ACTION_PAST_TENSE: dict[AppAction, str] = {"start": "Started", "stop": "Stopped", "reload": "Reloaded"}

#: ``AppManifest`` fields injected into the config view's schema (see ``_build_app_config_view``).
MANIFEST_FIELDS = ("enabled", "autostart")
MANIFEST_FIELD_SCHEMAS: dict[str, dict[str, Any]] = {
    name: schema for name, schema in AppManifest.model_json_schema()["properties"].items() if name in MANIFEST_FIELDS
}

# Base AppConfig fields are already in the schema via class inheritance; manifest fields
# are injected by _build_app_config_view. Both groups land in the frontend's "Hassette Settings" section.
FRAMEWORK_FIELDS: list[str] = sorted(set(AppConfig.model_fields.keys()) | set(MANIFEST_FIELDS))


# Operation-specific problem codes each shared helper below can raise. Routes compose their
# ``problem_responses(...)`` from these, so a helper that starts raising a new code changes one
# tuple here; the test-time check in tests/support/problem_codes.py catches a missed one.
APP_KEY_CODES = (ProblemCode.INVALID_APP_KEY,)
"""Codes ``_validate_app_key`` raises."""

KNOWN_APP_CODES = (ProblemCode.APP_NOT_FOUND,)
"""Codes ``_require_known_app`` raises."""

DEBUG_CAPTURE_CODES = (*APP_KEY_CODES, *KNOWN_APP_CODES)
"""Codes the app-wide debug-capture route raises: no ``action_in_progress``, since it takes no lifecycle lock."""

INSTANCE_DEBUG_CAPTURE_CODES = (*DEBUG_CAPTURE_CODES, ProblemCode.INSTANCE_NOT_FOUND)
"""Codes the instance debug-capture route raises."""

INSTANCE_ROUTE_CODES = (
    *APP_KEY_CODES,
    *KNOWN_APP_CODES,
    ProblemCode.ACTION_IN_PROGRESS,
    ProblemCode.INSTANCE_NOT_FOUND,
)
"""Codes ``_require_addressable_instance`` raises."""

STOP_ACTION_CODES = (
    *APP_KEY_CODES,
    *KNOWN_APP_CODES,
    ProblemCode.ACTION_IN_PROGRESS,
    ProblemCode.NEEDS_RESTART,
    ProblemCode.ACTION_FAILED,
)
"""Codes ``_run_app_action`` raises for ``stop``, which never awaits bootstrap release or checks the
``--app`` filter."""

ENTITY_COMMAND_CODES = (
    *APP_KEY_CODES,
    ProblemCode.APP_NOT_FOUND,
    ProblemCode.INSTANCE_NOT_FOUND,
    ProblemCode.INSTANCE_NOT_RUNNING,
    ProblemCode.ENTITY_NOT_DECLARED,
)
"""Codes ``send_entity_command`` raises."""

ACTION_CODES = (*STOP_ACTION_CODES, ProblemCode.BOOTSTRAP_NOT_RELEASED, ProblemCode.APP_BLOCKED)
"""Codes ``_run_app_action`` raises for ``start`` and ``reload``."""

BOOTSTRAP_NOT_RELEASED_DETAIL = "App bootstrap prerequisites are not ready yet; retry later"
"""The ``bootstrap_not_released`` detail every app action route answers with."""

WORST_RESULT_CODES: dict[OutcomeResult, ProblemCode | None] = {
    OutcomeResult.FAILED: ProblemCode.ACTION_FAILED,
    OutcomeResult.REFUSED: ProblemCode.NEEDS_RESTART,
    OutcomeResult.SUCCEEDED: None,
}
"""The problem code an app action answers with for its worst instance result (``worst_result``)."""

RELOAD_ALL_CODES = (
    ProblemCode.ACTION_IN_PROGRESS,
    ProblemCode.BOOTSTRAP_NOT_RELEASED,
    ProblemCode.RELOAD_CONFIG_INVALID,
    ProblemCode.RELOAD_SYNTAX_ERROR,
)
"""Codes the reload-all route raises: each a refusal before anything was stopped."""


router = APIRouter(tags=["apps"])


def action_route(path: str, *codes: ProblemCode) -> Callable[[DecoratedCallable], DecoratedCallable]:
    """Register an app lifecycle action route: a POST answering 200 with an ``ActionResponse`` once it finishes."""
    return router.post(path, response_model=ActionResponse, responses=problem_responses(*codes))


def app_not_found(app_key: str) -> WebApiError:
    """Build the 404 error raised when no app is registered under ``app_key``."""
    return WebApiError(ProblemCode.APP_NOT_FOUND, f"App {app_key!r} not found")


def instance_not_found(app_key: str, instance_name: str) -> WebApiError:
    """Build the 404 error raised when ``app_key``'s config has no instance named ``instance_name``."""
    return WebApiError(ProblemCode.INSTANCE_NOT_FOUND, f"Instance {instance_name!r} not found for app {app_key!r}")


def source_not_found(app_key: str) -> WebApiError:
    """Build the 404 error raised when an app's source file cannot be found."""
    return WebApiError(ProblemCode.SOURCE_NOT_FOUND, f"Source file not found for app {app_key!r}")


def _validate_app_key(app_key: str) -> None:
    if not VALID_APP_KEY.match(app_key):
        raise WebApiError(ProblemCode.INVALID_APP_KEY, f"Invalid app_key: {app_key!r}")


def _require_no_action_in_progress(app_key: str, hassette: HassetteDep, action: AppAction) -> None:
    """Raise ``ACTION_IN_PROGRESS`` when another action holds or is queued for ``app_key``'s lock.

    A start or reload also refuses while the reconcile lock is busy. Every instance-creating path runs under that
    lock, so such a request would only queue behind the running one; this gives the caller the fail-fast answer
    instead. A stop creates nothing, takes no part in the lock, and needs no such check.

    Runs before any existence or instance-range check: an in-flight action can mutate the
    registry those checks read (a stop in flight removes each instance's entry as its teardown ends),
    so checking existence first could turn a concurrent request into a spurious 404 instead of
    the 409 it should get.
    """
    if hassette.app_handler.is_action_in_progress(app_key):
        raise WebApiError(ProblemCode.ACTION_IN_PROGRESS, f"Another action on app {app_key!r} is still running")
    if action != "stop" and hassette.app_handler.is_reload_running():
        raise WebApiError(ProblemCode.ACTION_IN_PROGRESS, "An app start or reload is still running")


def _orphan_app_permitted(app_key: str, hassette: HassetteDep, action: AppAction) -> bool:
    """Return whether an app with no manifest may proceed with ``action``.

    An app with no manifest is only ever treated as "known" via its still-running instances
    for ``stop`` — ``AppLifecycleService.stop_instance()``/``_stop_app_unlocked()`` are
    deliberately permissive for an orphaned app (manifest gone from config, but the registry
    still has running instances), so the route lets the request through to match. ``start`` and
    ``reload`` are NOT extended the same permissiveness: there is nothing to start without a
    manifest, and their service-layer counterparts raise ``AppRemovedError`` for one, so admitting an
    orphaned app there would only delay the same 404.
    """
    return action == "stop" and bool(hassette.app_handler.registry.get_instances(app_key))


def _orphan_instance_permitted(app_key: str, instance_name: str, hassette: HassetteDep, action: AppAction) -> bool:
    """Whether ``instance_name`` is a still-tracked instance outside the app's current config.

    When an instance leaves the config while it is still running, it is orphaned —
    ``AppRegistry.stale_failed_names`` covers stale *failed* entries only, never running ones, and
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

    Runs before ``_run_app_action`` so an unknown name returns a fast 404 without waiting for lock
    acquisition. ``AppLifecycleService`` re-validates the name itself after acquiring the per-app-key
    lock (see ``_instance_in_config``) — this route-level check is a fast path, not a substitute for
    that authoritative re-check under concurrent config changes.

    Rejects with ``action_in_progress`` before any of that, for the reason
    ``_require_no_action_in_progress`` gives.

    A name outside the config is admitted only for ``stop``, on an orphaned app that ``action`` still
    permits (see ``_orphan_app_permitted``'s docstring for the rationale) or a still-tracked instance
    whose config block was removed (see ``_orphan_instance_permitted``).
    """
    _validate_app_key(app_key)
    _require_no_action_in_progress(app_key, hassette, action)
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
    sent, and ``operation()`` returns what it did to each instance it targeted, decided under the
    app's lifecycle lock. The worst outcome sets the status (spec 140): any ``failed`` instance gives
    500 ``action_failed``, otherwise any ``refused`` one gives 409 ``needs_restart``, otherwise 200.
    Both error bodies list every instance's outcome, as the 200 body does.

    ``AppBootstrapNotReleasedError`` maps to a retryable 409. It is only reachable from
    start/reload — ``stop_app`` never awaits bootstrap release.

    ``AppBlockedError`` also maps to a non-retryable 409: the app is excluded by the ``--app``
    filter, so start/reload was rejected outright (see ``AppLifecycleService``'s blocked-app
    guards). A reload's stop half has already run by then, so its outcomes ride along in the body.
    ``AppRemovedError`` (the manifest vanished while the action waited for the lock, or during a
    reload's stop half) maps to ``app_not_found`` the same way.

    ``action_in_progress`` (409) answers at once when another action holds or is queued for this
    app's lifecycle lock (``AppKeyLock.busy``, which stays true across a release-to-waiter
    handoff). Waiting for the lock would run the action late, after a client with a request
    timeout has already given up on it. It runs before ``_require_known_app`` for the reason
    ``_require_no_action_in_progress`` gives. The check is race-free because ``operation()`` reaches
    the lock without suspending: under the default ``REJECT_IF_UNRELEASED`` admission,
    ``_admit_start()`` is awaited but only does a synchronous release check, and an uncontended
    lock is acquired without yielding. ``AppLifecycleService``'s tests pin this.

    ``instance_name`` is echoed back on the response as-is (already validated by
    ``_require_addressable_instance`` before this function is called) so a caller can confirm
    the server acted on the instance it intended.
    """
    _validate_app_key(app_key)
    _require_no_action_in_progress(app_key, hassette, action)
    _require_known_app(app_key, hassette, action)
    outcomes = await _await_operation(app_key, operation)
    wire_outcomes = [instance_outcome_from(outcome) for outcome in outcomes]
    if (code := _problem_code_for(outcomes)) is not None:
        raise WebApiError(code, action_detail(action, app_key, outcomes), outcomes=wire_outcomes)
    LOGGER.info("%s app %s (source=%s)", ACTION_PAST_TENSE[action], app_key, peer_address_or_unknown(request))
    return ActionResponse(app_key=app_key, action=action, instance_name=instance_name, outcomes=wire_outcomes)


async def _await_operation(
    app_key: str, operation: Callable[[], Awaitable[Sequence[CoreInstanceOutcome]]]
) -> Sequence[CoreInstanceOutcome]:
    """Await ``operation`` and map the exceptions it can raise to their problem codes.

    See ``_run_app_action`` for why each mapping exists.
    """
    try:
        return await operation()
    except AppBootstrapNotReleasedError as exc:
        raise WebApiError(ProblemCode.BOOTSTRAP_NOT_RELEASED, BOOTSTRAP_NOT_RELEASED_DETAIL) from exc
    except AppBlockedError as exc:
        raise WebApiError(
            ProblemCode.APP_BLOCKED,
            f"App {app_key!r} is blocked by the --app filter",
            outcomes=_wire_outcomes_or_none(exc.outcomes),
        ) from exc
    except AppRemovedError as exc:
        raise WebApiError(
            ProblemCode.APP_NOT_FOUND, f"App {app_key!r} not found", outcomes=_wire_outcomes_or_none(exc.outcomes)
        ) from exc


def _wire_outcomes_or_none(outcomes: Sequence[CoreInstanceOutcome]) -> list[InstanceOutcome] | None:
    """The wire outcomes of an action rejected partway, or ``None`` when it acted on no instance."""
    return [instance_outcome_from(outcome) for outcome in outcomes] or None


def _problem_code_for(outcomes: Sequence[CoreInstanceOutcome]) -> ProblemCode | None:
    """The problem code the worst outcome calls for, or ``None`` when every instance succeeded."""
    return WORST_RESULT_CODES[worst_result(outcomes)]


def action_detail(action: AppAction, app_key: str, outcomes: Sequence[CoreInstanceOutcome]) -> str:
    """The problem ``detail`` of an action that didn't succeed on every instance.

    Names each instance that didn't succeed, with its reason, after a count of what the others did
    when the action targeted more than one. The CLI and the web UI's toast show only this line, so
    it is their whole view of a partial outcome.
    """
    not_succeeded = [outcome for outcome in outcomes if outcome.result is not OutcomeResult.SUCCEEDED]
    parts = [describe_not_succeeded(outcome) for outcome in not_succeeded]
    if len(outcomes) > 1:
        done = len(outcomes) - len(not_succeeded)
        verb = ACTION_PAST_TENSE[action]
        parts.insert(0, f"{verb} {done} of {len(outcomes)} instances of app {app_key!r}")
    return "; ".join(parts)


def describe_not_succeeded(outcome: CoreInstanceOutcome) -> str:
    """One instance's part of ``action_detail``: its name and why it failed or was refused."""
    if outcome.result is OutcomeResult.REFUSED:
        return f"{outcome.instance_name!r} {outcome.reason or 'needs a hassette restart'}"
    restart = "; it needs a hassette restart" if outcome.needs_restart else ""
    return f"{outcome.instance_name!r} failed: {outcome.reason}{restart}"


def _strip_none(obj: Any) -> Any:
    """Recursively drop None-valued keys — TOML has no null type."""
    if isinstance(obj, dict):
        return {k: _strip_none(v) for k, v in obj.items() if v is not None}
    if isinstance(obj, list):
        return [_strip_none(v) for v in obj if v is not None]
    return obj


def _build_config_response(
    app_key: str,
    manifest: AppManifest,
    app_config: dict[str, Any] | list[dict[str, Any]],
    config_schema: dict[str, Any] | None,
) -> AppConfigResponse:
    toml_wrapper: dict[str, Any] = {"hassette": {"apps": {app_key: {"config": _strip_none(app_config)}}}}
    try:
        config_toml = tomli_w.dumps(toml_wrapper)
    except (TypeError, ValueError):
        LOGGER.warning("Failed to render TOML for %s", app_key, exc_info=True)
        config_toml = ""
    return AppConfigResponse(
        app_key=app_key,
        filename=manifest.filename,
        class_name=manifest.class_name,
        enabled=manifest.enabled,
        autostart=manifest.autostart,
        framework_fields=FRAMEWORK_FIELDS,
        app_config=app_config,
        config_toml=config_toml,
        config_schema=config_schema,
    )


def _build_app_config_view(
    schema: dict[str, Any], app_config: dict[str, Any] | list[dict[str, Any]]
) -> tuple[dict[str, Any], dict[str, Any] | list[dict[str, Any]]]:
    """Build the deref'd schema and masked values for a single- or multi-instance app config.

    The schema is dereferenced once and reused across every instance; only the per-instance
    masking differs. Manifest-level fields (enabled, autostart) are injected into the schema
    so the frontend can render them alongside config fields in the framework section.
    """
    plain_schema = deref_schema(schema)
    config_props = plain_schema.get("properties", {})
    enriched_schema = {**plain_schema, "properties": {**MANIFEST_FIELD_SCHEMAS, **config_props}}
    if isinstance(app_config, list):
        return enriched_schema, [mask_values(config_props, inst) for inst in app_config]
    return enriched_schema, mask_values(config_props, app_config)


@router.get(
    "/apps",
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
        total=len(listing.manifests),
        status_counts=tally_app_statuses(listing.manifests),
    )
    return app_list_response_from(full_snapshot, boot_id=listing.boot_id, entity_revision=listing.entity_revision)


@router.get(
    "/apps/{app_key}",
    response_model=AppSummary,
    responses=problem_responses(*APP_KEY_CODES, ProblemCode.TELEMETRY_UNAVAILABLE, ProblemCode.APP_NOT_FOUND),
)
async def get_app(app_key: str, runtime: RuntimeDep, telemetry: TelemetryDep) -> AppSummary:
    """Return a single persisted app, overlaid with live runtime state.

    Queries the ``app_manifests`` DB table directly instead of the in-memory registry, so an
    app with historical telemetry but no loaded manifest returns 200 instead of 404. A DB
    failure answers ``telemetry_unavailable``; a genuinely unknown ``app_key`` answers
    ``app_not_found``.
    """
    _validate_app_key(app_key)

    db_row = await telemetry.get_app_manifest(app_key)
    if db_row is None:
        raise app_not_found(app_key)

    return app_summary_from(runtime.overlay_manifest_rows([db_row])[0])


@router.post("/apps/reload", response_model=ReloadAllResponse, responses=problem_responses(*RELOAD_ALL_CODES))
async def reload_all_apps(
    hassette: HassetteDep,
    request: Request,
    wait: Annotated[
        bool,
        Query(description="Wait for another reload, or an action on one of the apps, instead of answering 409."),
    ] = False,
) -> ReloadAllResponse:
    """Reload every app in place: re-read the config, re-import every app module and helper, restart the apps.

    Restarts every app with a running or failed instance, stops apps the config removed and starts the ones it
    added, leaving the Home Assistant connection and the process up. Answers 200 once it has run, even when some
    apps failed (see ``counts``). Refuses with a 409 before stopping anything when another reload or app action is
    running (unless ``wait``), apps haven't bootstrapped yet, the config is invalid, or a file it would import has a
    syntax error.
    """
    started = time.perf_counter()
    try:
        result = await hassette.app_handler.reload_all(wait=wait)
    except ReloadBusyError as exc:
        raise WebApiError(ProblemCode.ACTION_IN_PROGRESS, str(exc)) from exc
    except AppBootstrapNotReleasedError as exc:
        raise WebApiError(ProblemCode.BOOTSTRAP_NOT_RELEASED, BOOTSTRAP_NOT_RELEASED_DETAIL) from exc
    except ReloadConfigInvalidError as exc:
        raise WebApiError(ProblemCode.RELOAD_CONFIG_INVALID, str(exc)) from exc
    except ReloadSyntaxError as exc:
        raise WebApiError(ProblemCode.RELOAD_SYNTAX_ERROR, str(exc)) from exc
    response = reload_all_response_from(result)
    duration_s = time.perf_counter() - started
    LOGGER.info(
        "Reloaded all apps in %.1fs: %d succeeded, %d failed, %d refused (source=%s)",
        duration_s,
        response.counts.succeeded,
        response.counts.failed,
        response.counts.refused,
        peer_address_or_unknown(request),
        extra={"duration_s": duration_s},
    )
    return response


@action_route("/apps/{app_key}/start", *ACTION_CODES)
async def start_app(app_key: str, hassette: HassetteDep, request: Request) -> ActionResponse:
    """Start every instance of the app, and report what the start did to each one."""
    return await _run_app_action("start", app_key, hassette, request, lambda: hassette.app_handler.start_app(app_key))


@action_route("/apps/{app_key}/stop", *STOP_ACTION_CODES)
async def stop_app(app_key: str, hassette: HassetteDep, request: Request) -> ActionResponse:
    """Stop every instance of the app, and report what the stop did to each one."""
    return await _run_app_action("stop", app_key, hassette, request, lambda: hassette.app_handler.stop_app(app_key))


@action_route("/apps/{app_key}/reload", *ACTION_CODES)
async def reload_app(app_key: str, hassette: HassetteDep, request: Request) -> ActionResponse:
    """Restart the app's instances, re-importing its module if the file changed, and report the result for each."""
    # force_reload re-imports a module whose file changed or whose last import failed, so a previously-failed
    # app recovers once its source is fixed; without it the cached failure is reused (#1005).
    return await _run_app_action(
        "reload", app_key, hassette, request, lambda: hassette.app_handler.reload_app(app_key, force_reload=True)
    )


@action_route("/apps/{app_key}/instances/{instance_name}/start", *INSTANCE_ROUTE_CODES, *ACTION_CODES)
async def start_instance(app_key: str, instance_name: str, hassette: HassetteDep, request: Request) -> ActionResponse:
    """Start one instance of the app by name, and report what the start did to it."""
    _require_addressable_instance(app_key, instance_name, hassette, "start")
    return await _run_app_action(
        "start",
        app_key,
        hassette,
        request,
        lambda: hassette.app_handler.start_instance(app_key, instance_name),
        instance_name=instance_name,
    )


@action_route("/apps/{app_key}/instances/{instance_name}/stop", *INSTANCE_ROUTE_CODES, *STOP_ACTION_CODES)
async def stop_instance(app_key: str, instance_name: str, hassette: HassetteDep, request: Request) -> ActionResponse:
    """Stop one instance of the app by name, and report what the stop did to it."""
    _require_addressable_instance(app_key, instance_name, hassette, "stop")
    return await _run_app_action(
        "stop",
        app_key,
        hassette,
        request,
        lambda: hassette.app_handler.stop_instance(app_key, instance_name),
        instance_name=instance_name,
    )


@action_route("/apps/{app_key}/instances/{instance_name}/reload", *INSTANCE_ROUTE_CODES, *ACTION_CODES)
async def reload_instance(app_key: str, instance_name: str, hassette: HassetteDep, request: Request) -> ActionResponse:
    """Restart one instance, re-importing a changed app file if no sibling instance is live, and report it."""
    _require_addressable_instance(app_key, instance_name, hassette, "reload")
    # force_reload as on the app-key route (#1005). While a sibling instance runs, the instance restarts on the
    # siblings' class instead, so one app key never runs two versions of its class (AppFactory.load_class).
    return await _run_app_action(
        "reload",
        app_key,
        hassette,
        request,
        lambda: hassette.app_handler.reload_instance(app_key, instance_name, force_reload=True),
        instance_name=instance_name,
    )


@router.put(
    "/apps/{app_key}/debug", response_model=DebugCaptureResponse, responses=problem_responses(*DEBUG_CAPTURE_CODES)
)
async def set_app_debug_capture(
    app_key: str, body: DebugCaptureRequest, hassette: HassetteDep, request: Request
) -> DebugCaptureResponse:
    """Turn debug capture on or off for every instance of the app, and report each instance's capture state.

    ``enabled: true`` captures every configured instance; ``enabled: false`` ends capture for every instance of the
    app. Answers while a start, stop or reload is running, since it takes no lifecycle lock.
    """
    _validate_app_key(app_key)
    _require_manifest(app_key, hassette)
    return _set_debug_capture(app_key, None, body.enabled, hassette, request)


@router.put(
    "/apps/{app_key}/instances/{instance_name}/debug",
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
    _validate_app_key(app_key)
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
    "/apps/{app_key}/config",
    response_model=AppConfigResponse,
    responses=problem_responses(*APP_KEY_CODES, ProblemCode.APP_NOT_FOUND),
)
async def get_app_config(app_key: str, hassette: HassetteDep) -> AppConfigResponse:
    """Return the app configuration with schema-driven masking for the given app key.

    Secret fields are masked by type: any field declared ``SecretStr`` is replaced
    by a masked placeholder; plain ``str`` fields are never masked by name.
    The ``config_schema`` is fully inlined (no ``$ref`` nodes remain).

    Masking needs the app's config schema. It comes from the running instance when the
    app is active, otherwise from the app class if it has already been loaded. When no
    schema can be obtained (a disabled app whose class was never loaded, or a class whose
    schema generation fails), every string value is masked as a safe floor so no secret
    leaks — the masked path is the only path.
    """
    _validate_app_key(app_key)
    manifest = _require_manifest(app_key, hassette)

    app_config_cls = resolve_app_config_cls(hassette, app_key, manifest)
    if app_config_cls is not None:
        try:
            raw_schema = app_config_cls.model_json_schema()
            config_schema, masked_config = _build_app_config_view(raw_schema, manifest.app_config)
            return _build_config_response(app_key, manifest, masked_config, config_schema)
        except Exception:
            LOGGER.warning("Failed to generate config schema for %s", app_key, exc_info=True)

    return _build_config_response(app_key, manifest, mask_app_config(None, manifest.app_config), None)


@router.get(
    "/apps/{app_key}/source",
    response_model=AppSource,
    responses=problem_responses(
        *APP_KEY_CODES,
        ProblemCode.APP_NOT_FOUND,
        ProblemCode.SOURCE_UNAVAILABLE,
        ProblemCode.PATH_TRAVERSAL,
        ProblemCode.SOURCE_NOT_FOUND,
    ),
)
async def get_app_source(app_key: str, hassette: HassetteDep) -> AppSource:
    """Return the source code of the app file for the given app key."""
    _validate_app_key(app_key)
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
        path, status_code=202, response_model=EntityCommandResponse, responses=problem_responses(*ENTITY_COMMAND_CODES)
    )


@entity_command_route("/apps/{app_key}/instances/{instance_name}/buttons/{key}/press")
async def press_button(
    app_key: str, instance_name: str, key: str, hassette: HassetteDep, request: Request
) -> EntityCommandResponse:
    """Press a button an app instance declared, running its ``on_press`` handler."""
    return await send_entity_command(hassette, request, app_key, instance_name, key, IntegrationPlatform.BUTTON, None)


@entity_command_route("/apps/{app_key}/instances/{instance_name}/switches/{key}/turn_on")
async def turn_on_switch(
    app_key: str, instance_name: str, key: str, hassette: HassetteDep, request: Request
) -> EntityCommandResponse:
    """Turn on a switch an app instance declared, running its ``on_toggle`` handler with ``True``."""
    return await send_entity_command(hassette, request, app_key, instance_name, key, IntegrationPlatform.SWITCH, True)


@entity_command_route("/apps/{app_key}/instances/{instance_name}/switches/{key}/turn_off")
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
    _validate_app_key(app_key)
    result = await hassette.integration_service.dispatch_command(app_key, instance_name, key, platform, value)
    match result:
        case CommandDispatchResult.DISPATCHED:
            pass
        case CommandDispatchResult.NOT_DECLARED:
            raise WebApiError(
                ProblemCode.ENTITY_NOT_DECLARED,
                f"App instance '{app_key}/{instance_name}' declares no {platform} {key!r}",
            )
        case CommandDispatchResult.NOT_RUNNING:
            not_found = command_target_not_found(app_key, instance_name, hassette)
            if not_found is not None:
                raise not_found
            raise WebApiError(
                ProblemCode.INSTANCE_NOT_RUNNING, f"App instance '{app_key}/{instance_name}' isn't running"
            )
        case _:
            assert_never(result)
    LOGGER.info(
        "Sent a %s command for %r of app instance %r (source=%s)",
        platform,
        key,
        f"{app_key}/{instance_name}",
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

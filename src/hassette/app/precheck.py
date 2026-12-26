"""Importing every enabled app once before startup, and logging why one failed to load."""

import traceback
import typing
from logging import getLogger
from pathlib import Path

from hassette.app.loader import APP_CODE, app_roots, load_app_class_from_manifest
from hassette.exceptions import (
    CannotOverrideFinalError,
    InvalidInheritanceError,
    UndefinedUserConfigError,
)
from hassette.utils.exception_utils import get_short_traceback
from hassette.utils.stack_frames import FrameClassifier

if typing.TYPE_CHECKING:
    from hassette.config import HassetteConfig
    from hassette.config.classes import AppManifest

LOGGER = getLogger(__name__)


def root_cause(exc: BaseException) -> BaseException:
    """Prefer __cause__ (explicit raise ... from ...), else __context__ unless suppressed (raise ... from None)."""
    err = exc
    while err.__cause__ is not None:
        err = err.__cause__
    if err is exc and not exc.__suppress_context__ and exc.__context__ is not None:
        err = exc.__context__
    return err


def find_user_frame(exc: BaseException, app_dir: Path) -> traceback.FrameSummary | None:
    """Pick the most useful traceback frame for an app load error.

    1) last frame inside the app's directory
    2) last frame ``FrameClassifier`` treats as fallback user code (outside the interpreter,
       installed libraries, and hassette itself)
    3) final frame of the traceback
    """
    try:
        err = root_cause(exc)
        tb_list = traceback.extract_tb(err.__traceback__)
        if not tb_list:
            return None

        resolved_app_dir = app_dir.resolve()

        for frame in reversed(tb_list):
            try:
                if Path(frame.filename).resolve().is_relative_to(resolved_app_dir):
                    return frame
            except (ValueError, OSError):
                continue

        classifier = FrameClassifier.for_current_interpreter([resolved_app_dir])
        for frame in reversed(tb_list):
            if classifier.is_fallback_user_code(frame.filename):
                return frame

        return tb_list[-1]

    except Exception:
        LOGGER.error("Error selecting user frame: %s", get_short_traceback(indent_output=False))
        return None


def log_compact_load_error(app_manifest: "AppManifest", exc: BaseException) -> None:
    """Log a compact, user-friendly error for a failed app load."""
    user_frame = find_user_frame(exc, app_manifest.app_dir)
    detail = traceback.format_exception_only(type(exc), exc)[-1].strip()
    if user_frame:
        detail = f"\t{detail} (at {user_frame.filename}:{user_frame.lineno})"
    LOGGER.error("Failed to load app '%s':\n%s", app_manifest.display_name, detail, stacklevel=2)


def import_enabled_apps(config: "HassetteConfig") -> None:
    """Import every enabled app before startup, logging one line for each that fails.

    Nothing is connected yet, so a slow import stalls nothing, and a broken app is reported while Home Assistant
    may still be unreachable. A failure never stops startup: bootstrap reuses these imports, failures included,
    and marks the app FAILED.

    Args:
        config: The Hassette configuration containing app manifests.
    """
    APP_CODE.track(app_roots(config))
    # Read before the first import: an import runs helper files too, so they can't be hashed one by one.
    APP_CODE.note_unloaded(*APP_CODE.read_disk())

    for app_manifest in config.apps.manifests.values():
        if not app_manifest.enabled:
            continue

        try:
            load_app_class_from_manifest(app_manifest=app_manifest, config=config)

        except CannotOverrideFinalError as exc:
            LOGGER.error("App %s: %s", app_manifest.display_name, exc)

        except (UndefinedUserConfigError, InvalidInheritanceError) as exc:
            LOGGER.error("Failed to load app '%s' due to bad configuration: %s", app_manifest.display_name, exc)

        except Exception as exc:
            log_compact_load_error(app_manifest, exc)

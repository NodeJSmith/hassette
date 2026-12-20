"""Public test API for hassette apps.

``hassette.testing`` is the sole public test API namespace. Every symbol in
``__all__`` is stable and documented for end users writing tests for their
own Hassette automations.

Private (`_`-prefixed) modules in this package (``_harness``, ``_simulation``,
``_time_control``, ``_sync_facade``, ``_reset``, ``_server``, ``_ws_mocks``,
``_factories``, ``_harness_resources``, ``_harness_support``,
``_integration_simulation``)
are implementation details that Tier 1 symbols transitively depend on. They
ship in the wheel because the public API needs them at runtime, but they are
not part of the supported surface and may change without notice.

Internal framework test infrastructure (web-layer factories, seed scenario
helpers, codegen-only modules, etc.) lives in ``tests.support`` — outside
``src/`` and absent from the wheel.
"""

# Self-alias pattern (`X as X`) signals to ruff/pyright that these are intentional re-exports.
from ._factories import create_call_service_event as create_call_service_event
from ._factories import create_state_change_event as create_state_change_event
from ._factories import make_full_state_change_event as make_full_state_change_event
from ._factories import make_light_state_dict as make_light_state_dict
from ._factories import make_sensor_state_dict as make_sensor_state_dict
from ._factories import make_state_dict as make_state_dict
from ._factories import make_switch_state_dict as make_switch_state_dict
from ._factories import make_typed_state as make_typed_state
from ._harness import HarnessNotStartedError as HarnessNotStartedError
from ._harness import HassetteHarness as HassetteHarness
from ._harness_resources import OfflineHomeAssistantError as OfflineHomeAssistantError
from ._harness_support import wait_for as wait_for
from ._time_control import ManualClock as ManualClock
from .api_call import ApiCall as ApiCall
from .app_harness import AppConfigurationError as AppConfigurationError
from .app_harness import AppTestHarness as AppTestHarness
from .build_harness import build_harness as build_harness
from .config import make_test_config as make_test_config
from .event_capture import EventCapture as EventCapture
from .exceptions import DrainFailure as DrainFailure
from .exceptions import DrainTimeout as DrainTimeout
from .make_app import make_app as make_app
from .recording_api import RecordingApi as RecordingApi

__all__ = [
    "ApiCall",
    "AppConfigurationError",
    "AppTestHarness",
    "DrainFailure",
    "DrainTimeout",
    "EventCapture",
    "HarnessNotStartedError",
    "HassetteHarness",
    "ManualClock",
    "OfflineHomeAssistantError",
    "RecordingApi",
    "build_harness",
    "create_call_service_event",
    "create_state_change_event",
    "make_app",
    "make_full_state_change_event",
    "make_light_state_dict",
    "make_sensor_state_dict",
    "make_state_dict",
    "make_switch_state_dict",
    "make_test_config",
    "make_typed_state",
    "wait_for",
]

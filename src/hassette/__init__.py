# Imported first so its clock starts before the eager imports below; see startup_clock.
from . import startup_clock  # noqa: F401  # pyright: ignore[reportUnusedImport]  # isort: skip

import logging

from hassette_wire import BackpressurePolicy, ExecutionMode, ExecutionStatus, ResourceStatus

from .api import Api
from .app import App, AppConfig, AppSync
from .bus import Bus
from .config import HassetteConfig
from .const import ANY_VALUE, HASSETTE_LOGGER_NAME, MISSING_VALUE, NOT_PROVIDED, FalseySentinel
from .conversion import (
    STATE_REGISTRY,
    TYPE_REGISTRY,
    TypeConverterEntry,
    register_simple_type_converter,
    register_type_converter_fn,
)
from .core.core import Hassette
from .event_handling import accessors, conditions, dependencies, predicates
from .events import RawStateChangeEvent, TypedStateChangeEvent, TypedStateChangePayload
from .exceptions import HassetteBlockingIOWarning, HassetteForgottenAwaitWarning
from .integration import (
    Integration,
    IntegrationBinarySensor,
    IntegrationButton,
    IntegrationCommandRejectedError,
    IntegrationDeclarationClosedError,
    IntegrationHandleClosedError,
    IntegrationSensor,
    IntegrationSwitch,
)
from .models import entities, states
from .models.history import HistoryEntry
from .models.services import ServiceResponse
from .scheduler import Scheduler
from .task_bucket import TaskBucket
from .types.enums import BlockingIOBehavior, ForgottenAwaitBehavior, Topic

A = accessors
C = conditions
D = dependencies
P = predicates

logging.getLogger(HASSETTE_LOGGER_NAME).addHandler(logging.NullHandler())

__all__ = [
    "ANY_VALUE",
    "MISSING_VALUE",
    "NOT_PROVIDED",
    "STATE_REGISTRY",
    "TYPE_REGISTRY",
    "A",
    "Api",
    "App",
    "AppConfig",
    "AppSync",
    "BackpressurePolicy",
    "BlockingIOBehavior",
    "Bus",
    "C",
    "D",
    "ExecutionMode",
    "ExecutionStatus",
    "FalseySentinel",
    "ForgottenAwaitBehavior",
    "Hassette",
    "HassetteBlockingIOWarning",
    "HassetteConfig",
    "HassetteForgottenAwaitWarning",
    "HistoryEntry",
    "Integration",
    "IntegrationBinarySensor",
    "IntegrationButton",
    "IntegrationCommandRejectedError",
    "IntegrationDeclarationClosedError",
    "IntegrationHandleClosedError",
    "IntegrationSensor",
    "IntegrationSwitch",
    "P",
    "RawStateChangeEvent",
    "ResourceStatus",
    "Scheduler",
    "ServiceResponse",
    "TaskBucket",
    "Topic",
    "TypeConverterEntry",
    "TypedStateChangeEvent",
    "TypedStateChangePayload",
    "accessors",
    "conditions",
    "dependencies",
    "entities",
    "predicates",
    "register_simple_type_converter",
    "register_type_converter_fn",
    "states",
]

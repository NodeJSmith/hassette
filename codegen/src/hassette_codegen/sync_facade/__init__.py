"""Sync facade generator package.

Public API is re-exported here. Internal helpers (underscore-prefixed) are
importable directly from their submodules for testing.
"""

from hassette_codegen.sync_facade.ast_utils import (
    INTERNAL_METHODS,
    LIFECYCLE_METHODS,
    desync_docstring,
    format_signature_and_call,
    is_overload,
)
from hassette_codegen.sync_facade.cli import main
from hassette_codegen.sync_facade.generic import (
    BUS_CLASS_HEADER,
    BUS_EVENT_SHORTCUTS_CLASS_HEADER,
    BUS_EVENT_SHORTCUTS_HEADER,
    BUS_HEADER,
    CLASS_HEADER,
    HEADER,
    SCHEDULER_CLASS_HEADER,
    SCHEDULER_CONVENIENCE_CLASS_HEADER,
    SCHEDULER_CONVENIENCE_HEADER,
    SCHEDULER_HEADER,
    gen_delegate,
    gen_wrapper,
    generate_sync,
    generate_sync_bus,
    generate_sync_bus_events,
    generate_sync_scheduler,
    generate_sync_scheduler_convenience,
)

__all__ = [
    "BUS_CLASS_HEADER",
    "BUS_EVENT_SHORTCUTS_CLASS_HEADER",
    "BUS_EVENT_SHORTCUTS_HEADER",
    "BUS_HEADER",
    "CLASS_HEADER",
    "HEADER",
    "INTERNAL_METHODS",
    "LIFECYCLE_METHODS",
    "SCHEDULER_CLASS_HEADER",
    "SCHEDULER_CONVENIENCE_CLASS_HEADER",
    "SCHEDULER_CONVENIENCE_HEADER",
    "SCHEDULER_HEADER",
    "desync_docstring",
    "format_signature_and_call",
    "gen_delegate",
    "gen_wrapper",
    "generate_sync",
    "generate_sync_bus",
    "generate_sync_bus_events",
    "generate_sync_scheduler",
    "generate_sync_scheduler_convenience",
    "is_overload",
    "main",
]

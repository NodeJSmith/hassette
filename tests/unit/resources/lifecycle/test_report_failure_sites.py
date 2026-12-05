"""Each teardown site reports a swallowed user failure to ``Hassette.report_failure`` exactly once (spec 169 D12).

The handler, job, predicate, trigger and service sites are pinned end to end by the harness tests
(``tests/integration/test_app_test_harness_failures.py``, ``test_scheduler_mode_dispatch_edge_cases.py``) and the
task-bucket site by ``tests/unit/test_framework_injection_points.py``.
"""

from unittest.mock import Mock

import pytest

from hassette.resources import lifecycle
from hassette.resources.base import Resource
from hassette.resources.shutdown_outcome import ShutdownOutcome
from hassette.types.enums import FailureKind
from tests.support.mock_hassette import make_mock_hassette
from tests.unit.resources.lifecycle.conftest import SimpleParent

HOOK_ERROR = RuntimeError("on_shutdown boom")
CLEANUP_ERROR = OSError("cleanup boom")
CHILDREN_STOPPED_ERROR = KeyError("children stopped boom")
BODY_ERROR = ValueError("shutdown body boom")
COORDINATOR_ERROR = RuntimeError("coordinator boom")
CHILD_SHUTDOWN_ERROR = LookupError("child shutdown boom")


class FailingHook(Resource):
    async def on_shutdown(self) -> None:
        raise HOOK_ERROR


class FailingCleanup(Resource):
    async def cleanup(self) -> None:
        raise CLEANUP_ERROR


class FailingChildrenStopped(Resource):
    async def _on_children_stopped(self) -> None:
        raise CHILDREN_STOPPED_ERROR


class FailingBody(Resource):
    async def _shutdown_body(self) -> ShutdownOutcome:
        raise BODY_ERROR


async def shut_down(resource: Resource) -> None:
    await resource.initialize()
    await resource.shutdown()


def assert_reported_once(hassette: Mock, source: Resource, exc: BaseException, label_prefix: str) -> None:
    report: Mock = hassette.report_failure
    report.assert_called_once()
    args, kwargs = report.call_args
    assert args == (source, exc, FailureKind.TEARDOWN)
    assert kwargs["label"] == f"{label_prefix}: {source.unique_name}"


@pytest.mark.parametrize(
    ("resource_cls", "exc", "label_prefix"),
    [
        (FailingHook, HOOK_ERROR, "shutdown hook"),
        (FailingCleanup, CLEANUP_ERROR, "cleanup"),
        (FailingChildrenStopped, CHILDREN_STOPPED_ERROR, "_on_children_stopped"),
        (FailingBody, BODY_ERROR, "shutdown body"),
    ],
)
async def test_teardown_site_reports_once(resource_cls: type[Resource], exc: BaseException, label_prefix: str) -> None:
    hassette = make_mock_hassette(sealed=False)
    resource = resource_cls(hassette)

    await shut_down(resource)

    assert_reported_once(hassette, resource, exc, label_prefix)


async def test_shutdown_coordinator_failure_reports_once(monkeypatch: pytest.MonkeyPatch) -> None:
    hassette = make_mock_hassette(sealed=False)
    resource = SimpleParent(hassette)
    await resource.initialize()

    def raise_in_coordinator(_resource: Resource, _reason: object = None) -> None:
        raise COORDINATOR_ERROR

    # request_shutdown() runs inside the coordinator's try body, before the shutdown body exists.
    monkeypatch.setattr(lifecycle, "request_shutdown", raise_in_coordinator)
    with pytest.raises(RuntimeError, match="coordinator boom"):
        await resource.shutdown()

    assert_reported_once(hassette, resource, COORDINATOR_ERROR, "shutdown coordinator")


async def test_child_shutdown_raising_is_reported_once_under_the_child() -> None:
    hassette = make_mock_hassette(sealed=False)
    parent = SimpleParent(hassette)
    child = parent.add_child(SimpleParent)
    await parent.initialize()
    await child.initialize()

    async def raising_shutdown() -> ShutdownOutcome:
        raise CHILD_SHUTDOWN_ERROR

    child.shutdown = raising_shutdown  # pyright: ignore[reportAttributeAccessIssue]
    await parent.shutdown()

    assert_reported_once(hassette, child, CHILD_SHUTDOWN_ERROR, "shutdown")

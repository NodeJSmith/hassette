"""Bulk listener removal once the listeners' owner has stopped (#1810, spec 170 D10).

``Listener.cancel()`` spawns ``release_guard()`` onto the listener's own task bucket, unless the owner's
task-cancel stage has finished (``TaskBucket.shutdown_stage_finished``): the stage already cancelled the
guard's work, so the release is skipped. ``remove_listeners_by_owner``'s loop depends on ``cancel()``
completing for every listener.
"""

from tests.support.helpers import create_listener, make_stopped_task_bucket, make_task_bucket

from .conftest import make_bus_service

OWNER = "stopped_owner"


class TestListenerCancelAfterOwnerStopped:
    async def test_cancel_skips_the_guard_release_once_the_owner_stopped(self) -> None:
        bucket = make_stopped_task_bucket()
        listener = create_listener(owner_id=OWNER, task_bucket=bucket)

        listener.cancel()

        assert listener.is_cancelled is True
        bucket.spawn.assert_not_called()

    async def test_cancel_releases_the_guard_while_the_owner_runs(self) -> None:
        bucket = make_task_bucket()
        listener = create_listener(owner_id=OWNER, task_bucket=bucket)

        listener.cancel()

        bucket.spawn.assert_called_once()

    async def test_remove_listeners_by_owner_completes_full_loop(self) -> None:
        """Every listener is cancelled and every removal callback fires after the owner stopped."""
        svc = make_bus_service()
        svc._removal_callbacks = {}
        listeners = [
            create_listener(owner_id=OWNER, topic=f"state_changed.light.l{i}", task_bucket=make_stopped_task_bucket())
            for i in range(3)
        ]
        for listener in listeners:
            svc.router.add_route(listener.topic, listener)

        fired: list[int] = []
        svc.register_removal_callback(OWNER, lambda listener: fired.append(listener.listener_id))

        svc.remove_listeners_by_owner(OWNER)

        assert all(listener.is_cancelled for listener in listeners), "every listener must be cancelled"
        assert fired == [listener.listener_id for listener in listeners], "every callback must fire"
        assert svc.router.get_listeners_by_owner(OWNER) == []

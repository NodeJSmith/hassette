"""The harness command-executor double hands out ids by production's rule: the same natural key keeps its id."""

from hassette.testing import AppTestHarness

from .test_sync_facades import SyncRegisteringApp


async def test_replacing_a_job_or_listener_under_the_harness_keeps_its_db_id() -> None:
    """A replacement registered under the same name gets the replaced registration's ``db_id``, as in production."""
    async with AppTestHarness(SyncRegisteringApp, config={"instance_name": "sync_registering_app"}) as harness:
        app = harness.app
        job = next(j for j in app.scheduler.list_jobs() if j.name == "sync_delayed")
        listener = next(lst for lst in app.bus.get_listeners() if lst.identity.name == "sync_temp")

        new_job = app.scheduler.run_in(app.delayed_task, 90, name="sync_delayed", if_exists="replace")
        new_sub = app.bus.on_state_change("sensor.temp", handler=app.on_temp, name="sync_temp", if_exists="replace")

        assert job.db_id is not None
        assert listener.db_id is not None
        assert new_job.db_id == job.db_id
        assert new_sub.listener.db_id == listener.db_id

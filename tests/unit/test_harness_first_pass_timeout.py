"""How long ``HassetteHarness.start()`` waits for the apps to start."""

from pathlib import Path

from hassette.testing import make_test_config
from hassette.testing._harness_support import Timeouts, first_pass_timeout
from tests.support.helpers import create_app_manifest

STARTUP_TIMEOUT_SECONDS = 20


def test_the_wait_covers_every_instance_of_the_app_with_the_most(tmp_path: Path) -> None:
    """Different apps start at once, and one app's instances start in turn, each with the whole startup timeout."""
    config = make_test_config(data_dir=tmp_path, lifecycle={"app_startup_timeout_seconds": STARTUP_TIMEOUT_SECONDS})
    one = create_app_manifest("one", tmp_path, app_config={"instance_name": "only"})
    two = create_app_manifest("two", tmp_path, app_config=[{"instance_name": "a"}, {"instance_name": "b"}])

    assert first_pass_timeout(config, []) == Timeouts.WAIT_FOR_READY
    assert first_pass_timeout(config, [one, two]) == Timeouts.WAIT_FOR_READY + 2 * STARTUP_TIMEOUT_SECONDS

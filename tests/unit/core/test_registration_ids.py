"""``RegistrationIds``: a re-registration re-arms the missing-row ERROR for its id."""

import logging

import pytest

from hassette.core.pipeline_counters import PipelineCounter, PipelineCounters
from hassette.core.registration_ids import RegistrationIds
from tests.support.factories import make_job_registration, make_listener_registration

LOGGER = logging.getLogger("tests.registration_ids")


@pytest.mark.parametrize(
    ("allocate", "fk_field"),
    [
        pytest.param(lambda ids: ids.row_id_for_listener(make_listener_registration()), "listener_id", id="listener"),
        pytest.param(lambda ids: ids.row_id_for_job(make_job_registration()), "job_id", id="job"),
    ],
)
def test_re_registration_re_arms_the_missing_row_error(
    allocate, fk_field: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A second, separate loss of a re-registered key's row logs its ERROR again instead of only counting."""
    ids = RegistrationIds(PipelineCounters())
    row_id = allocate(ids)

    with caplog.at_level(logging.ERROR, logger=LOGGER.name):
        ids.report_missing_row(fk_field, row_id, LOGGER)
        ids.report_missing_row(fk_field, row_id, LOGGER)
        assert allocate(ids) == row_id
        ids.report_missing_row(fk_field, row_id, LOGGER)

    assert len([r for r in caplog.records if "registration row is missing" in r.getMessage()]) == 2
    assert ids.counters.get(PipelineCounter.EXECUTION_WRITE_MISSING_REGISTRATION) == 1

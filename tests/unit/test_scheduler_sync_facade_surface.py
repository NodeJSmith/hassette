"""Surface guard for the generated Scheduler sync facade.

The facade is generated into two modules — ``scheduler/sync.py`` holds the core scheduling
API, ``scheduler/sync_convenience.py`` holds the ``run_*`` convenience wrappers that
``SchedulerSyncFacade`` inherits — so that neither file crosses the repo's file-size threshold.
Callers only ever see the merged surface via ``scheduler.sync``, and these tests pin it: every
public ``Scheduler`` method has a facade counterpart, and the wrappers really do arrive by
inheritance.
"""

import inspect

from hassette_codegen.sync_facade import INTERNAL_METHODS, LIFECYCLE_METHODS

from hassette.scheduler.convenience import SchedulerConvenienceMixin
from hassette.scheduler.scheduler import Scheduler
from hassette.scheduler.sync import SchedulerSyncFacade
from hassette.scheduler.sync_convenience import SchedulerSyncConvenience

from .conftest import own_members


def public_scheduler_methods() -> set[str]:
    """Every public method defined on Scheduler or its mixins, which the facade mirrors."""
    return {
        name
        for name, obj in own_members(Scheduler).items()
        if inspect.isfunction(obj)
        and not name.startswith("_")
        and name not in LIFECYCLE_METHODS
        and name not in INTERNAL_METHODS
    }


def test_facade_mirrors_every_public_scheduler_method() -> None:
    """No Scheduler method is lost when the facade is split across two generated modules."""
    assert "run_in" in public_scheduler_methods(), "Scheduler's methods weren't found, so this test checks nothing"
    missing = sorted(name for name in public_scheduler_methods() if not hasattr(SchedulerSyncFacade, name))
    assert not missing, f"SchedulerSyncFacade is missing Scheduler methods: {missing}"


def test_convenience_methods_are_inherited_not_duplicated() -> None:
    """The run_* wrappers live on the base class only — a copy in sync.py would drift silently."""
    assert issubclass(SchedulerSyncFacade, SchedulerSyncConvenience)
    run_methods = {name for name in vars(SchedulerConvenienceMixin) if name.startswith("run_")}
    assert "run_in" in run_methods
    not_on_base = sorted(name for name in run_methods if name not in vars(SchedulerSyncConvenience))
    on_facade = sorted(name for name in run_methods if name in vars(SchedulerSyncFacade))
    assert not not_on_base, f"SchedulerSyncConvenience is missing wrappers: {not_on_base}"
    assert not on_facade, f"SchedulerSyncFacade redefines wrappers it should inherit: {on_facade}"

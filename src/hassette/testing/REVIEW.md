# REVIEW.md — testing/

## Public Export Completeness
Is every symbol in `__all__` in `src/hassette/testing/__init__.py` still
importable from the package? A rename in a private module that isn't reflected in
the re-export breaks end-user test code silently — the import fails at test
collection time, not at a type-check boundary.

## FakeApi Coverage
`FakeApi` in `src/hassette/testing/fake_api.py` inherits `Api` and replaces only
`send_write`, the transports and `get_notify_services`. When a method is added to `Api` or
`HelperClient`, does it reach Home Assistant through those, so the fake sees it?
If the fake raises `NotImplementedError` for its request, could a test
reasonably seed the answer instead?

## Two Copies of Entity State
The harness holds what Home Assistant knows (`HarnessHassette.fake_states`) apart
from the app's cache (`StateProxy.states`). Does a new way to seed go through
`HassetteHarness.seed_states`, which writes both? Does a new way to change a state
send a `state_changed` event through the root and store nothing itself? Does a
root that stands in for `HarnessHassette`, such as the one `make_fake_api` builds,
store the events it sends? A miss leaves `self.api` and `self.states` disagreeing.

## Factory Visibility
If a new *public* factory is added to `src/hassette/testing/_factories.py`, is
it listed in `__all__` in `src/hassette/testing/__init__.py`? Private helpers
(e.g. `create_hass_event()`) are intentionally absent. A public factory that's
missing from `__all__` is importable from the private module but invisible from
the `hassette.testing` namespace, causing inconsistent discovery.

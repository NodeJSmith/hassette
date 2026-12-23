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

## Factory Visibility
If a new *public* factory is added to `src/hassette/testing/_factories.py`, is
it listed in `__all__` in `src/hassette/testing/__init__.py`? Private helpers
(e.g. `create_hass_event()`) are intentionally absent. A public factory that's
missing from `__all__` is importable from the private module but invisible from
the `hassette.testing` namespace, causing inconsistent discovery.

"""What an app instance is built from, and what the user last asked for by hand: a pass compares apps with these."""

from collections import defaultdict
from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hassette.schemas.app_config_shape import configured_instance_names

if TYPE_CHECKING:
    from hassette.config.classes import AppManifest


type EnvValues = Mapping[str, object]
"""What an instance's config entry, the environment and ``.env`` files give its settings, by field name.

Not among its ``InstanceInputs``: only a refresh may act on an edited ``.env`` file, and passes that don't refresh
compare inputs too."""


@dataclass(frozen=True)
class InstanceInputs:
    """What an app instance is built from. A tracked instance whose inputs differ from the current ones is out of date.

    ``config`` is compared exactly, so the order and repeats of a list setting count.
    """

    config: dict[str, Any]
    filename: str
    class_name: str
    app_dir: Path
    store_key: str
    """An app opens its store once, so a new key only takes effect in a new instance."""
    code_version: int
    """``CodeGeneration.version_for`` the app's file when the instance was created."""


class Intent(StrEnum):
    """What the user last asked for by hand."""

    RUN = "run"
    STOPPED = "stopped"


@dataclass(frozen=True)
class IntentRecord:
    """A start, reload or stop made by hand, on a whole app or on one instance.

    Kept until the next start or stop by hand on the same target, a reload of a tracked instance, a change to the app's
    ``enabled`` setting, or the target leaving the config. In memory only, so a Hassette restart clears it.
    """

    intent: Intent
    enabled: bool
    """The app's ``enabled`` setting when this was recorded; the record is dropped once the two differ."""
    inputs: dict[str, InstanceInputs]
    """The app's current inputs, by instance name, when this was recorded or a change to them was last logged."""


class HandIntents:
    """The starts, reloads and stops made by hand, per app and instance. An instance's record wins over its app's."""

    def __init__(self) -> None:
        self._records: dict[str, dict[str | None, IntentRecord]] = defaultdict(dict)
        """By app key, then instance name; ``None`` is the whole app's."""

    def record(self, app_key: str, instance_name: str | None, record: IntentRecord) -> None:
        """Store a hand-made start or stop. One on the whole app (``None``) replaces its instances' records."""
        if instance_name is None:
            self._records[app_key] = {None: record}
        else:
            self._records[app_key][instance_name] = record

    def record_reload(
        self, app_key: str, instance_name: str | None, record: IntentRecord, tracked: Collection[str]
    ) -> None:
        """Store what a reload asks: run each instance it covers that is ``tracked`` and may keep running.

        One stopped by hand stays stopped. Only a hand start keeps a disabled app's instance running. Without one, the
        config was edited to disable the app since it started, so the reload stores nothing and the pass stops the
        instance.

        Only a start runs an instance that is stopped or never ran, so a reload leaves the whole app's record as it is:
        that one also covers instances which aren't tracked.
        """
        for name in record.inputs if instance_name is None else [instance_name]:
            asked = self.get(app_key, name)
            may_keep_running = asked is Intent.RUN or (asked is None and record.enabled)
            if name in tracked and may_keep_running:
                self.record(app_key, name, record)

    def get(self, app_key: str, instance_name: str) -> Intent | None:
        """What the user last asked of this instance by hand: its own record, else its app's, else ``None``."""
        records = self._records.get(app_key, {})
        record = records.get(instance_name) or records.get(None)
        return record.intent if record is not None else None

    def drop_stale(self, manifests: Mapping[str, "AppManifest"]) -> None:
        """Drop each record whose app or instance left the config, or whose app's ``enabled`` setting changed since."""
        for app_key, records in list(self._records.items()):
            manifest = manifests.get(app_key)
            names = configured_instance_names(manifest.app_config) if manifest is not None else []
            kept = {
                name: record
                for name, record in records.items()
                if manifest is not None and record.enabled == manifest.enabled and (name is None or name in names)
            }
            if kept:
                self._records[app_key] = kept
            else:
                del self._records[app_key]

    def take_unreported_changes(self, app_key: str, inputs: dict[str, InstanceInputs]) -> list[str]:
        """Return the hand-stopped instances whose inputs changed since last reported, and mark them reported.

        Args:
            app_key: The app to check.
            inputs: The app's current inputs by instance name.
        """
        records = self._records.get(app_key, {})
        unreported: list[str] = []
        for scope, record in list(records.items()):
            if record.intent is not Intent.STOPPED:
                continue
            # The whole app's record covers the instances without one of their own.
            covered = [name for name in inputs if (name not in records if scope is None else name == scope)]
            changed = [name for name in covered if record.inputs.get(name) != inputs[name]]
            if changed:
                unreported += changed
                records[scope] = replace(record, inputs=inputs)
        return unreported

    def clear(self) -> None:
        """Forget every record."""
        self._records.clear()

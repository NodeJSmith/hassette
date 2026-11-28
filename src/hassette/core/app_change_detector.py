"""App change detector for calculating configuration differences."""

import re
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import TYPE_CHECKING

from deepdiff import DeepDiff
from deepdiff.model import DiffLevel
from deepdiff.operator import BaseOperator

if TYPE_CHECKING:
    from hassette.config.classes import AppManifest


APP_CONFIG_FIELD = "app_config"
"""The `AppManifest` attribute whose changes should trigger a config reload."""

REIMPORT_FIELDS = ("filename", "class_name", "app_dir", "cache_key")
"""`AppManifest` attributes that require a full app reimport rather than a config-only reload.

`filename`/`class_name`/`app_dir` name the app's implementation target: a change to any of
these means the app must reimport its class from a (possibly new) source file -- `full_path`
(the file the app actually loads from) is `app_dir / filename`, so a change to `app_dir` alone
moves the source file just as surely as a change to `filename`.

`cache_key` is different in kind -- it doesn't affect which class or source file loads, only
where the instance's cache lives. But it still belongs here: `App.__init__` builds its
`AsyncCache` exactly once, keyed on `data_dir / self.cache_key`, and never rebuilds it. A live
edit to `cache_key` alone doesn't touch `app_config`, so `reload_apps`'s per-instance diff (which
only compares `app_config` old-vs-new) would see no change and silently no-op, leaving the
running instance reading and writing its old cache file indefinitely. Routing it through
`reimport_field_apps` instead forces a full restart (re-importing the module if its file changed), which
rebuilds the instance -- and its cache -- against the new manifest.

See `REIMPORT_PATH_PATTERN`."""


def _field_path_pattern(*fields: str) -> re.Pattern[str]:
    """Build a regex matching any of ``fields`` as a full DeepDiff path segment.

    Anchors on `.field` so a field name is never matched as a substring of a longer one
    (e.g. `app_config` must not match a future `app_config_overrides` field).
    """
    return re.compile(rf"\.({'|'.join(re.escape(field) for field in fields)})(\[|\.|$)")


APP_CONFIG_PATH_PATTERN = _field_path_pattern(APP_CONFIG_FIELD)
"""Matches `.app_config` as a full path segment -- see `_field_path_pattern`."""

REIMPORT_PATH_PATTERN = _field_path_pattern(*REIMPORT_FIELDS)
"""Matches `.filename`, `.class_name`, `.app_dir`, or `.cache_key` as a full path segment --
see `_field_path_pattern`."""


class PathByValueOperator(BaseOperator):
    """Compare `PurePath` objects by value instead of by their attributes.

    DeepDiff otherwise walks into a path's private lazy caches (`_str`, `_hash`, ...), so two
    equal paths whose caches were filled at different times read as changed.
    """

    def __init__(self) -> None:
        super().__init__(types=[PurePath])

    def normalize_value_for_hashing(self, parent: object, obj: object) -> object:
        """Hash a path by its string form; `ignore_order=True` calls this on every object, so others pass through."""
        return str(obj) if isinstance(obj, PurePath) else obj

    def give_up_diffing(self, level: DiffLevel, diff_instance: DeepDiff) -> bool:
        """Report a differing path pair as one changed value and stop DeepDiff descending into it.

        Args:
            level: The DeepDiff node holding the two compared paths (`t1` old, `t2` new).
            diff_instance: The running diff that receives the `values_changed` entry.

        Returns:
            Always True, so DeepDiff does not walk into the path's attributes.
        """
        if level.t1 != level.t2:
            diff_instance.custom_report_result("values_changed", level, {"new_value": level.t2, "old_value": level.t1})
        return True


@dataclass(frozen=True)
class ChangeSet:
    """Immutable set of detected app changes."""

    orphans: frozenset[str]
    """Apps removed from config."""

    new_apps: frozenset[str]
    """Apps added to config."""

    file_changed_apps: frozenset[str]
    """Apps whose own source file is among the paths the watcher reported as changed. They need a class
    reimport."""

    reimport_field_apps: frozenset[str]
    """Apps needing a class reimport only because a manifest field in `REIMPORT_FIELDS` changed -- the
    implementation target (`filename`/`class_name`/`app_dir`) or `cache_key` -- with no watcher-reported edit
    to their own file. Disjoint from `file_changed_apps`."""

    reload_apps: frozenset[str]
    """Apps needing config reload."""

    metadata_apps: frozenset[str] = frozenset()
    """Apps whose manifest changed in some way (e.g. ``display_name``, ``autostart``) that
    doesn't require a reload, reimport, or lifecycle action -- but which still means the
    persisted manifest differs from what any connected dashboard last fetched. An order-only edit
    isn't one of these; see `has_any_change`."""

    @property
    def reimport_apps(self) -> frozenset[str]:
        """Every app needing a class reimport, whether its own file changed or a reimport field did."""
        return self.file_changed_apps | self.reimport_field_apps

    @property
    def has_changes(self) -> bool:
        """Whether this changeset requires a lifecycle action (start, stop, reload, reimport)."""
        return bool(self.orphans or self.new_apps or self.reimport_apps or self.reload_apps)

    @property
    def has_any_change(self) -> bool:
        """Whether any manifest attribute changed at all, including metadata-only changes.

        A superset of `has_changes` -- true whenever the persisted manifest data differs from
        before, even if nothing here requires starting, stopping, reloading, or reimporting an
        app. The exception is the order of an app's instances: the comparison ignores order, so a
        reorder-only edit broadcasts nothing and row order updates on the next fetch. Callers that
        only care about refreshing a cached view (e.g. broadcasting a WebSocket refetch signal)
        should check this instead of `has_changes`, which a metadata-only edit (e.g.
        `display_name`) never sets.
        """
        return bool(self.has_changes or self.metadata_apps)

    def __repr__(self) -> str:
        return (
            f"ChangeSet(orphans={set(self.orphans)}, new={set(self.new_apps)}, "
            f"file_changed={set(self.file_changed_apps)}, reimport_field={set(self.reimport_field_apps)}, "
            f"reload={set(self.reload_apps)}, "
            f"metadata={set(self.metadata_apps)})"
        )


class AppChangeDetector:
    """Detects changes between app configurations using DeepDiff."""

    def detect_changes(
        self,
        original_config: dict[str, "AppManifest"],
        current_config: dict[str, "AppManifest"],
        changed_file_paths: frozenset[Path] | None = None,
        only_apps: frozenset[str] | None = None,
    ) -> ChangeSet:
        """Calculate the difference between two configurations.

        Args:
            original_config: The previous app configuration, including disabled apps -- this
                method derives its own enabled-only view internally for lifecycle actions
                (orphans/new_apps/reimport/reload); callers must not pre-filter by `enabled`,
                or a metadata-only change to an app that's disabled on both sides becomes
                invisible to `metadata_apps` below.
            current_config: The new app configuration, including disabled apps
            changed_file_paths: Paths of files that triggered the change (if any)
            only_apps: When non-empty, restrict lifecycle actions (orphans/new_apps/reimport/
                reload) to these app keys only -- `metadata_apps` still reflects every manifest
                change regardless of this scope, since it drives a dashboard refetch signal
                rather than a lifecycle action

        Returns:
            ChangeSet with categorized changes
        """
        # DeepDiff.include_paths does substring matching against every level visited during
        # traversal (see DeepDiff._skip_this): a level is skipped unless one of the include_paths
        # is a substring of the level's path, or vice versa. "root['app1']" (the level DeepDiff
        # visits on its way down to "root['app1'].app_config") does not contain "app_config" as a
        # substring, so that level is pruned and the traversal never reaches the nested attribute
        # at all -- include_paths can't express "only descend into this specific nested field."
        # Instead, run the diff unrestricted and filter the resulting change tree ourselves,
        # keeping only entries whose path touches the app_config attribute.
        config_diff = DeepDiff(
            original_config,
            current_config,
            ignore_order=True,
            custom_operators=[PathByValueOperator()],
        )

        config_changed_keys = {
            item.get_root_key()
            for entries in config_diff.tree.values()
            for item in entries
            if APP_CONFIG_PATH_PATTERN.search(item.path())
        }

        # Apps whose implementation target (filename/class_name/app_dir) or cache_key changed.
        # A live edit to any of these means the app must be fully reimported -- either because
        # its class now loads from a (possibly different) source file, or because its AsyncCache
        # was bound to the old cache_key at construction time and never rebuilds on its own --
        # so these apps route into reimport_field_apps below, not reload_apps (whose per-instance path
        # only diffs app_config and would silently no-op on a cache_key-only change). The file
        # watcher can't catch the filename/class_name/app_dir case on its own: it reports the
        # changed *configuration* file (e.g. hassette.toml), never the newly-configured source
        # path, so changed_file_paths never contains the app's new full_path either.
        reimport_field_changed_keys = {
            item.get_root_key()
            for entries in config_diff.tree.values()
            for item in entries
            if REIMPORT_PATH_PATTERN.search(item.path())
        }

        # Every app whose manifest differs in *any* way, regardless of which attribute --
        # a superset of config_changed_keys/reimport_field_changed_keys used below to compute
        # metadata_apps (any diff not already claimed by a lifecycle-actionable category).
        all_changed_keys = {item.get_root_key() for entries in config_diff.tree.values() for item in entries}

        # Enabled-only key sets drive lifecycle actions -- disabling an app is treated as
        # removal (it gets stopped), enabling one as addition (it gets started). A disabled
        # app never appears in either set, whether or not its manifest changed.
        original_keys = {k for k, v in original_config.items() if v.enabled}
        current_keys = {k for k, v in current_config.items() if v.enabled}

        if only_apps:
            current_keys = current_keys & only_apps

        orphans = original_keys - current_keys
        new_apps = current_keys - original_keys

        # Apps that need reimport due to file change or a reimport-triggering field
        # (filename/class_name/app_dir/cache_key) change. Exclude new apps (they haven't been
        # imported yet) and apps not in current_keys (filtered by only_apps).
        changed = changed_file_paths or frozenset()
        reimportable = {
            app.app_key: app
            for app in current_config.values()
            if app.app_key not in new_apps and app.app_key in current_keys
        }
        file_changed_apps = {key for key, app in reimportable.items() if app.full_path in changed}
        reimport_field_apps = (set(reimportable) & reimport_field_changed_keys) - file_changed_apps
        reimport_apps = file_changed_apps | reimport_field_apps

        # Apps with config changes (excluding those in other categories)
        reload_apps = {
            app_key
            for app_key in config_changed_keys
            if app_key in current_keys
            and app_key not in new_apps
            and app_key not in orphans
            and app_key not in reimport_apps
        }

        # Apps whose manifest changed (e.g. display_name, autostart) but not in a way that
        # requires a lifecycle action -- these still need a broadcast so connected dashboards
        # refetch the persisted manifest instead of continuing to show stale data. This also
        # catches an app removed from config entirely while disabled (DeepDiff reports a
        # dictionary_item_removed entry for it, so it's already in all_changed_keys) -- such an
        # app never lands in `orphans` since that's derived from the enabled-only
        # `original_keys`, so without this it would vanish with no signal at all. Deliberately
        # not filtered by only_apps: refresh_config() passes both configs here unfiltered by the
        # exclusive-app scope, and only_apps exists to narrow which apps get lifecycle actions,
        # not to hide manifest changes to apps outside that scope from a connected dashboard.
        metadata_apps = {
            app_key
            for app_key in all_changed_keys
            if app_key not in new_apps
            and app_key not in orphans
            and app_key not in reimport_apps
            and app_key not in reload_apps
        }

        return ChangeSet(
            orphans=frozenset(orphans),
            new_apps=frozenset(new_apps),
            file_changed_apps=frozenset(file_changed_apps),
            reimport_field_apps=frozenset(reimport_field_apps),
            reload_apps=frozenset(reload_apps),
            metadata_apps=frozenset(metadata_apps),
        )

"""Unit tests for AppFactory."""

from unittest.mock import Mock, patch

from pydantic import field_validator

from hassette import AppConfig
from hassette.core.app_lifecycle.common import ActionOutcomes
from hassette.core.app_lifecycle.factory import AppFactory
from hassette.schemas.app_config_shape import normalize_app_config
from hassette.schemas.app_outcomes import OutcomeResult
from tests.support.outcomes import AnyNameOutcomes

from .conftest import RunningApp, as_app_class, created_names, failures, flag_names, make_app_class, running_app


class TestAppFactoryInit:
    def test_init_stores_hassette_and_registry(self, mock_hassette, mock_registry):
        """Verify constructor stores references correctly."""
        factory = AppFactory(mock_hassette, mock_registry)

        assert factory.hassette is mock_hassette
        assert factory.registry is mock_registry


class TestAppFactoryCreateInstances:
    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_create_instances_success_single_config(
        self,
        mock_load_class,
        factory: AppFactory,
        mock_registry: Mock,
        mock_manifest,
    ):
        """Successfully creates single app instance from dict config."""
        mock_load_class.return_value = mock_app_class = make_app_class()

        results = factory.create_instances("test_app", mock_manifest, outcomes=AnyNameOutcomes())

        mock_app_class.assert_called_once()
        assert created_names(results) == ["test_instance"]

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_create_instances_success_multiple_configs(
        self, mock_load_class, factory: AppFactory, mock_registry: Mock, mock_manifest
    ):
        """Creates multiple instances from list of configs."""
        mock_load_class.return_value = mock_app_class = make_app_class()
        mock_manifest.app_config = [
            {"instance_name": "instance_0"},
            {"instance_name": "instance_1"},
        ]

        results = factory.create_instances("test_app", mock_manifest, outcomes=AnyNameOutcomes())

        assert mock_app_class.call_count == 2
        assert len(created_names(results)) == 2
        assert created_names(results) == ["instance_0", "instance_1"]

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_create_instances_empty_config(
        self, mock_load_class, factory: AppFactory, mock_registry: Mock, mock_manifest
    ):
        """Handles empty/None app_config gracefully."""
        mock_manifest.app_config = None
        mock_load_class.return_value = mock_app_class = make_app_class()

        results = factory.create_instances("test_app", mock_manifest, outcomes=AnyNameOutcomes())

        mock_app_class.assert_not_called()
        assert not created_names(results)

    @patch("hassette.core.app_lifecycle.factory.cached_load_error")
    def test_create_instances_class_load_failure(
        self, mock_get_error, factory: AppFactory, mock_registry: Mock, mock_manifest
    ):
        """Records failure against the first configured name when class loading fails."""
        cached_error = ValueError("Failed to load")
        mock_get_error.return_value = cached_error

        results = factory.create_instances("test_app", mock_manifest, outcomes=AnyNameOutcomes())

        assert failures(results) == {"test_instance": cached_error}
        assert not created_names(results)

    @patch("hassette.core.app_lifecycle.factory.cached_load_error")
    def test_create_instances_class_load_failure_reports_unoccupied_sibling(
        self, mock_get_error, factory: AppFactory, mock_registry: Mock, mock_manifest
    ):
        """When the first instance is already running (preserved) and class loading fails for a
        multi-instance app, the failure must be recorded against the first unstarted sibling
        instead of being swallowed entirely — otherwise a genuinely-failed second instance would
        report no FAILED status at all and look like an ordinary stopped instance (Codex P2 finding
        on #2245).
        """
        cached_error = ValueError("Failed to load")
        mock_get_error.return_value = cached_error
        mock_manifest.app_config = [
            {"instance_name": "instance_0"},
            {"instance_name": "instance_1"},
        ]
        existing_app = Mock()
        mock_registry.get = Mock(side_effect=lambda _key, name: existing_app if name == "instance_0" else None)

        results = factory.create_instances("test_app", mock_manifest, outcomes=AnyNameOutcomes())

        assert failures(results) == {"instance_1": cached_error}
        assert not created_names(results)

    @patch("hassette.core.app_lifecycle.factory.cached_load_error")
    def test_create_instances_class_load_failure_all_instances_occupied(
        self, mock_get_error, factory: AppFactory, mock_registry: Mock, mock_manifest
    ):
        """When every configured name already has a live entry, there is no unstarted instance
        to report the failure against -- skip recording entirely rather than overwriting a
        running instance's registry entry.
        """
        cached_error = ValueError("Failed to load")
        mock_get_error.return_value = cached_error
        mock_manifest.app_config = [{"instance_name": "instance_0"}]
        mock_registry.get = Mock(return_value=Mock())

        results = factory.create_instances("test_app", mock_manifest, outcomes=AnyNameOutcomes())

        assert not failures(results)
        assert not created_names(results)

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_create_instances_validation_failure(
        self, mock_load_class, factory: AppFactory, mock_registry: Mock, mock_manifest
    ):
        """Records failure when Pydantic validation fails."""
        mock_app_class = Mock(__name__="TestApp")

        validation_error = ValueError("Validation failed")
        mock_app_class.app_config_cls.model_validate.side_effect = validation_error
        mock_load_class.return_value = mock_app_class

        results = factory.create_instances("test_app", mock_manifest, outcomes=AnyNameOutcomes())

        assert failures(results) == {"test_instance": validation_error}
        assert not created_names(results)

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_create_instances_app_create_failure(
        self, mock_load_class, factory: AppFactory, mock_registry: Mock, mock_manifest
    ):
        """Records failure when App() constructor raises exception."""
        create_error = RuntimeError("Create failed")
        mock_app_class = make_app_class(__name__="TestApp")

        mock_app_class.side_effect = create_error
        mock_load_class.return_value = mock_app_class
        results = factory.create_instances("test_app", mock_manifest, outcomes=AnyNameOutcomes())

        assert failures(results) == {"test_instance": create_error}
        assert not created_names(results)

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_create_instances_passes_manifest_to_constructor(self, mock_load_class, factory: AppFactory, mock_manifest):
        """Passes the section's manifest to the App constructor per instance (regression #1062)."""
        mock_load_class.return_value = mock_app_class = make_app_class()
        mock_manifest.app_config = [{"instance_name": "instance_0"}]

        factory.create_instances("test_app", mock_manifest, outcomes=AnyNameOutcomes())

        assert mock_app_class.call_args.kwargs["app_manifest"] is mock_manifest

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_create_instances_passes_app_key_to_constructor(
        self, mock_load_class, factory: AppFactory, mock_manifest
    ) -> None:
        """Passes the app_key loop value to the App constructor (regression #1060)."""
        mock_load_class.return_value = mock_app_class = make_app_class()
        mock_manifest.app_config = [{"instance_name": "instance_0"}]

        factory.create_instances("kitchen_lights", mock_manifest, outcomes=AnyNameOutcomes())

        assert mock_app_class.call_args.kwargs["app_key"] == "kitchen_lights"

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_create_instances_passes_each_instance_capture_state(
        self, mock_load_class, factory: AppFactory, mock_registry: Mock, mock_manifest
    ) -> None:
        """Each App is built with its own registry capture state, so a captured one starts at DEBUG (spec 148 D7)."""
        mock_load_class.return_value = mock_app_class = make_app_class()
        mock_manifest.app_config = [{"instance_name": "captured"}, {"instance_name": "plain"}]
        mock_registry.is_debug_captured = Mock(side_effect=lambda _key, name: name == "captured")

        factory.create_instances("test_app", mock_manifest, outcomes=AnyNameOutcomes())

        flags = {
            call.kwargs["app_config"].instance_name: call.kwargs["debug_capture"]
            for call in mock_app_class.call_args_list
        }
        assert flags == {"captured": True, "plain": False}

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_create_instances_returns_each_app(
        self, mock_load_class, factory: AppFactory, mock_registry: Mock, mock_manifest
    ):
        """Returns an App for each successful instance."""
        mock_manifest.app_config = [
            {"instance_name": "instance_0"},
            {"instance_name": "instance_1"},
            {"instance_name": "instance_2"},
        ]
        mock_load_class.return_value = make_app_class()

        results = factory.create_instances("test_app", mock_manifest, outcomes=AnyNameOutcomes())

        assert len(created_names(results)) == 3

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_create_instances_force_reload(self, mock_load_class, factory: AppFactory, mock_manifest):
        """Passes force_reload=True through to load_class()."""
        mock_load_class.return_value = make_app_class()

        factory.create_instances("test_app", mock_manifest, force_reload=True, outcomes=AnyNameOutcomes())

        # When force_reload=True, should call load_app_class_from_manifest even if already loaded
        mock_load_class.assert_called_once_with(mock_manifest, config=factory.hassette.config, force_reload=True)

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_create_instances_force_reload_ignored_when_instance_already_running(
        self, mock_load_class, factory: AppFactory, mock_registry: Mock, mock_manifest
    ):
        """force_reload=True must not reload the shared class while any instance of this
        app_key is already running -- doing so would leave the preserved instance bound to
        the pre-reload class while a newly-created sibling gets the post-reload one, two class
        versions serving one app_key at once (Codex P2 finding on #2245). Use reload_app() to
        stop-then-recreate with a fresh class instead.
        """
        mock_manifest.app_config = [
            {"instance_name": "instance_0"},
            {"instance_name": "instance_1"},
        ]
        # "instance_0" is already running; "instance_1" is not.
        existing_app = running_app("instance_0", mock_manifest)
        mock_registry.get = Mock(side_effect=lambda _key, name: existing_app if name == "instance_0" else None)
        mock_registry.get_live_apps = Mock(return_value={"instance_0": existing_app})

        results = factory.create_instances("test_app", mock_manifest, force_reload=True, outcomes=AnyNameOutcomes())

        # The new sibling runs the live instance's class; the loader is never reached.
        assert isinstance(results["instance_1"], RunningApp)
        mock_load_class.assert_not_called()

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_create_instances_force_reload_ignored_when_all_instances_occupied(
        self, mock_load_class, factory: AppFactory, mock_registry: Mock, mock_manifest
    ):
        """When every configured instance is already live, force_reload=True must not reload the
        class at all -- there is no instance left to apply a fresh class to, so reloading would
        only mutate the module/class cache for nothing.
        """
        mock_manifest.app_config = [{"instance_name": "instance_0"}]
        existing_app = Mock()
        mock_registry.get = Mock(return_value=existing_app)
        mock_registry.get_live_apps = Mock(return_value={"instance_0": existing_app})
        mock_load_class.return_value = make_app_class()

        results = factory.create_instances("test_app", mock_manifest, force_reload=True, outcomes=AnyNameOutcomes())

        mock_load_class.assert_not_called()
        assert results == {}

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_create_instances_force_reload_ignored_for_unconfigured_running_orphan(
        self, mock_load_class, factory: AppFactory, mock_registry: Mock, mock_manifest
    ):
        """force_reload=True must also be downgraded when the only running instance of this
        app_key is under a name the *current* config no longer has (e.g. the config shrank
        from 2 instances to 1, leaving "instance_1" running as an orphan -- the stale-failed prune
        only prunes stale failed entries, never running ones). The configured-name check alone
        would miss this and let the reload proceed, splitting the orphan and any newly-created
        configured instance across two class versions (Codex P2 finding on #2245, round 2).
        """
        mock_manifest.app_config = [{"instance_name": "instance_0"}]  # config shrank to 1 instance
        orphan = running_app("instance_1", mock_manifest)
        mock_registry.get = Mock(return_value=None)  # "instance_0" (the only configured name) is not live
        mock_registry.get_live_apps = Mock(return_value={"instance_1": orphan})  # not configured: an orphan

        results = factory.create_instances("test_app", mock_manifest, force_reload=True, outcomes=AnyNameOutcomes())

        assert isinstance(results["instance_0"], RunningApp)
        mock_load_class.assert_not_called()

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_create_instances_skips_already_running_instances(
        self, mock_load_class, factory: AppFactory, mock_registry: Mock, mock_manifest
    ):
        """create_instances skips names that already have a live registry entry, rather
        than overwriting them with a new registration and orphaning the originals' listeners,
        scheduler jobs, and tasks (#1688). Only names without a live entry are created.
        """
        mock_load_class.return_value = mock_app_class = make_app_class()
        mock_manifest.app_config = [
            {"instance_name": "instance_0"},
            {"instance_name": "instance_1"},
            {"instance_name": "instance_2"},
        ]
        # "instance_1" is already running; "instance_0" and "instance_2" are not.
        existing_app = Mock()
        mock_registry.get = Mock(side_effect=lambda _key, name: existing_app if name == "instance_1" else None)

        results = factory.create_instances("test_app", mock_manifest, outcomes=AnyNameOutcomes())

        # Only "instance_0" and "instance_2" should be created (2 calls, not 3).
        assert set(results) == {"instance_0", "instance_2"}
        assert mock_app_class.call_count == 2
        assert len(created_names(results)) == 2
        assert created_names(results) == ["instance_0", "instance_2"]


class TestAppFactoryNeedsRestartGate:
    THREE_INSTANCES = (
        {"instance_name": "instance_0"},
        {"instance_name": "instance_1"},
        {"instance_name": "instance_2"},
    )

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_flagged_instance_is_skipped_and_siblings_are_created(
        self, mock_load_class, factory: AppFactory, mock_registry: Mock, mock_manifest, caplog
    ):
        """A flagged instance gets no replacement and a refused outcome, logged by nobody here; siblings are created."""
        mock_load_class.return_value = make_app_class()
        mock_manifest.app_config = list(self.THREE_INSTANCES)
        flag_names(mock_registry, "instance_1")
        outcomes = ActionOutcomes(["instance_0", "instance_1", "instance_2"])

        results = factory.create_instances("test_app", mock_manifest, outcomes=outcomes)

        assert set(results) == {"instance_0", "instance_2"}
        assert sorted(created_names(results)) == ["instance_0", "instance_2"]
        assert [(o.instance_name, o.result, o.needs_restart, o.reason) for o in outcomes.snapshot()] == [
            ("instance_1", OutcomeResult.REFUSED, True, "refused instance_1")
        ]
        assert not [r for r in caplog.records if r.levelname == "ERROR"]

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_every_instance_flagged_refuses_before_loading_the_class(
        self, mock_load_class, factory: AppFactory, mock_registry: Mock, mock_manifest, caplog
    ):
        """With every configured instance flagged there is nothing to create: the class isn't loaded (not even
        on a forced reload) and no class-load failure is recorded over a flag.
        """
        mock_manifest.app_config = list(self.THREE_INSTANCES[:2])
        flag_names(mock_registry, "instance_0", "instance_1")

        outcomes = AnyNameOutcomes()

        results = factory.create_instances("test_app", mock_manifest, force_reload=True, outcomes=outcomes)

        assert results == {}
        mock_load_class.assert_not_called()
        assert [o.result for o in outcomes.snapshot()] == [OutcomeResult.REFUSED, OutcomeResult.REFUSED]
        assert not [r for r in caplog.records if r.levelname == "ERROR"]

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_flagged_and_live_instances_with_nothing_to_create_refuse_before_loading_the_class(
        self, mock_load_class, factory: AppFactory, mock_registry: Mock, mock_manifest, caplog
    ):
        """A live instance plus a flagged one leaves nothing to create: no class load (not even forced), no
        class-load failure recorded, and one refusal for the flagged instance.
        """
        mock_manifest.app_config = list(self.THREE_INSTANCES[:2])
        existing_app = Mock()
        mock_registry.get = Mock(side_effect=lambda _key, name: existing_app if name == "instance_0" else None)
        mock_registry.get_live_apps = Mock(return_value={"instance_0": existing_app})
        flag_names(mock_registry, "instance_1")

        outcomes = AnyNameOutcomes()

        results = factory.create_instances("test_app", mock_manifest, force_reload=True, outcomes=outcomes)

        assert results == {}
        mock_load_class.assert_not_called()
        assert [(o.result, o.reason) for o in outcomes.snapshot()] == [
            (OutcomeResult.SUCCEEDED, "already running"),
            (OutcomeResult.REFUSED, "refused instance_1"),
        ]
        assert not [r for r in caplog.records if r.levelname == "ERROR"]

    @patch("hassette.core.app_lifecycle.factory.cached_load_error")
    def test_class_load_failure_skips_flagged_instance_when_choosing_where_to_record(
        self, mock_get_error, factory: AppFactory, mock_registry: Mock, mock_manifest
    ):
        """A class-load failure is recorded against the first instance that is neither running nor flagged."""
        mock_get_error.return_value = cached_error = ValueError("Failed to load")
        mock_manifest.app_config = list(self.THREE_INSTANCES)
        existing_app = Mock()
        mock_registry.get = Mock(side_effect=lambda _key, name: existing_app if name == "instance_1" else None)
        flag_names(mock_registry, "instance_0")

        results = factory.create_instances("test_app", mock_manifest, outcomes=AnyNameOutcomes())

        assert failures(results) == {"instance_2": cached_error}

    @patch("hassette.core.app_lifecycle.factory.cached_load_error")
    def test_class_load_failure_fails_every_instance_left_to_create(
        self, mock_get_error, factory: AppFactory, mock_registry: Mock, mock_manifest
    ):
        """One shared class serves every instance, so its load failure fails each instance left to create."""
        mock_get_error.return_value = ValueError("Failed to load")
        mock_manifest.app_config = list(self.THREE_INSTANCES)
        flag_names(mock_registry, "instance_0")
        outcomes = AnyNameOutcomes()

        factory.create_instances("test_app", mock_manifest, outcomes=outcomes)

        assert [(o.instance_name, o.result, o.reason) for o in outcomes.snapshot()] == [
            ("instance_0", OutcomeResult.REFUSED, "refused instance_0"),
            ("instance_1", OutcomeResult.FAILED, "the app class failed to load: Failed to load"),
            ("instance_2", OutcomeResult.FAILED, "the app class failed to load: Failed to load"),
        ]


class TestAppFactoryCreateSingleInstance:
    def test_create_single_instance_fails_when_the_config_class_changes_the_name(
        self, factory: AppFactory, mock_registry: Mock, mock_manifest
    ):
        """A name the app would report differently could never be read back, so it fails rather than half-registers."""

        class RenamingConfig(AppConfig):
            @field_validator("instance_name")
            @classmethod
            def rename(cls, value: str) -> str:
                return f"{value}_renamed"

        app_class = make_app_class(RenamingConfig)
        app_class.__name__ = "TestApp"
        outcomes = ActionOutcomes(["test_instance"])

        result = factory.create_single_instance(
            "test_app", mock_manifest, "test_instance", as_app_class(app_class), outcomes=outcomes
        )

        assert isinstance(result, ValueError)
        assert [(o.instance_name, o.result) for o in outcomes.snapshot()] == [("test_instance", OutcomeResult.FAILED)]

    def test_create_single_instance_success(self, factory: AppFactory, mock_registry: Mock, mock_manifest):
        """Returns the instance built under the given name on success."""
        mock_app_class = make_app_class()
        mock_manifest.app_config = [{"instance_name": "first"}, {"instance_name": "second"}]

        result = factory.create_single_instance(
            "test_app", mock_manifest, "second", as_app_class(mock_app_class), outcomes=AnyNameOutcomes()
        )

        mock_app_class.assert_called_once()
        assert mock_app_class.call_args.kwargs["app_config"].instance_name == "second"
        assert not isinstance(result, Exception)
        assert result.instance_name == "second"

    def test_create_single_instance_validation_failure_records_the_name(
        self, factory: AppFactory, mock_registry: Mock, mock_manifest
    ):
        """Returns the validation error when Pydantic validation fails."""
        mock_app_class = Mock(__name__="TestApp")
        validation_error = ValueError("Validation failed")
        mock_app_class.app_config_cls.model_validate.side_effect = validation_error
        mock_manifest.app_config = [{"instance_name": "first"}, {"instance_name": "second"}]

        result = factory.create_single_instance(
            "test_app", mock_manifest, "second", as_app_class(mock_app_class), outcomes=AnyNameOutcomes()
        )

        assert result is validation_error

    def test_create_single_instance_app_create_failure_records_the_name(
        self, factory: AppFactory, mock_registry: Mock, mock_manifest
    ):
        """Returns the constructor's error when the App() constructor raises."""
        create_error = RuntimeError("Create failed")
        mock_app_class = make_app_class(__name__="TestApp")
        mock_app_class.side_effect = create_error
        mock_manifest.app_config = [{"instance_name": "first"}, {"instance_name": "second"}]

        result = factory.create_single_instance(
            "test_app", mock_manifest, "second", as_app_class(mock_app_class), outcomes=AnyNameOutcomes()
        )

        assert result is create_error


class TestAppFactoryLoadClass:
    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_load_class_fresh_load_success(self, mock_load_class, factory: AppFactory, mock_manifest):
        """Loads class when not cached."""
        mock_load_class.return_value = mock_app_class = Mock()

        result = factory.load_class("test_app", mock_manifest, force_reload=False)

        assert result is mock_app_class
        mock_load_class.assert_called_once()

    def test_load_class_reuses_live_instances_class(self, factory: AppFactory, mock_registry: Mock, mock_manifest):
        """While an instance of the app key is live, a new instance gets its class, even on a forced load."""
        mock_registry.get_live_apps = Mock(return_value={"instance_0": running_app("instance_0", mock_manifest)})

        with patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest") as mock_load_class:
            assert factory.load_class("test_app", mock_manifest, force_reload=False) is RunningApp
            assert factory.load_class("test_app", mock_manifest, force_reload=True) is RunningApp

        mock_load_class.assert_not_called()

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_load_class_ignores_a_live_instance_with_no_manifest(
        self, mock_load_class, factory: AppFactory, mock_registry: Mock, mock_manifest
    ):
        """A live instance that records no manifest can't be matched to this one, so the loader supplies the class."""
        mock_registry.get_live_apps = Mock(return_value={"instance_0": running_app("instance_0", None)})
        mock_load_class.return_value = loaded = make_app_class()

        assert factory.load_class("test_app", mock_manifest, force_reload=False) is loaded

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_load_class_ignores_a_live_instance_built_from_another_class(
        self, mock_load_class, factory: AppFactory, mock_registry: Mock, mock_manifest
    ):
        """A live instance left from before a class rename doesn't supply the class; the loader does."""
        old_manifest = Mock(full_path=mock_manifest.full_path, class_name="OldName")
        mock_registry.get_live_apps = Mock(return_value={"instance_0": running_app("instance_0", old_manifest)})
        mock_load_class.return_value = loaded = make_app_class()

        assert factory.load_class("test_app", mock_manifest, force_reload=True) is loaded
        mock_load_class.assert_called_once_with(mock_manifest, config=factory.hassette.config, force_reload=True)

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    @patch("hassette.core.app_lifecycle.factory.cached_load_error", return_value=ValueError("boom"))
    def test_load_class_returns_none_when_previously_failed(
        self, mock_failed, mock_load_class, factory: AppFactory, mock_manifest
    ):
        """A plain load of a previously failed class returns None without trying the import again."""
        result = factory.load_class("test_app", mock_manifest, force_reload=False)

        assert result is None
        mock_load_class.assert_not_called()

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    @patch("hassette.core.app_lifecycle.factory.cached_load_error", return_value=ValueError("boom"))
    def test_load_class_force_reload_retries_a_failed_class(
        self, mock_failed, mock_load_class, factory: AppFactory, mock_manifest
    ):
        """A forced load goes to the loader even after a cached failure."""
        mock_load_class.return_value = mock_app_class = Mock()

        result = factory.load_class("test_app", mock_manifest, force_reload=True)

        assert result is mock_app_class
        mock_load_class.assert_called_once_with(mock_manifest, config=factory.hassette.config, force_reload=True)

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_load_class_logs_error_on_failure(self, mock_load_class, factory: AppFactory, mock_manifest):
        """Returns None on load failure."""
        mock_load_class.side_effect = ImportError("Module not found")

        result = factory.load_class("test_app", mock_manifest, force_reload=False)

        assert result is None


class TestAppFactoryGetLoadError:
    @patch("hassette.core.app_lifecycle.factory.cached_load_error")
    def test_get_load_error_returns_cached_exception(self, mock_get_error, factory: AppFactory, mock_manifest):
        """Returns cached exception from the loader."""
        cached_error = ValueError("Cached error")
        mock_get_error.return_value = cached_error

        result = factory.get_load_error(mock_manifest)

        assert result is cached_error

    def test_get_load_error_returns_runtime_error_if_no_cached(self, factory: AppFactory, mock_manifest):
        """Returns RuntimeError if no cached error."""
        result = factory.get_load_error(mock_manifest)

        assert isinstance(result, RuntimeError)
        assert "Unknown error" in str(result)


class TestNormalizeAppConfig:
    def test_normalize_app_config_none(self):
        """Returns empty list for None."""
        result = normalize_app_config(None)
        assert result == []

    def test_normalize_app_config_empty_dict(self):
        """Returns empty list for empty dict."""
        result = normalize_app_config({})
        assert result == [{}]

    def test_normalize_app_config_single_dict(self):
        """Wraps single dict in list."""
        config = {"instance_name": "test"}
        result = normalize_app_config(config)
        assert result == [config]

    def test_normalize_app_config_list(self):
        """Returns list as-is."""
        configs = [{"instance_name": "test1"}, {"instance_name": "test2"}]
        result = normalize_app_config(configs)
        assert result == configs

    def test_normalize_app_config_single_dict_returns_independent_copy(self):
        """Mutating the result of a single-dict input must not mutate the original."""
        config = {"instance_name": "test"}
        result = normalize_app_config(config)

        result[0]["instance_name"] = "mutated"

        assert config["instance_name"] == "test"

    def test_normalize_app_config_list_returns_independent_copies(self):
        """Mutating the result of a list input must not mutate the original list or dicts."""
        configs = [{"instance_name": "test1"}, {"instance_name": "test2"}]
        result = normalize_app_config(configs)

        result.append({"instance_name": "test3"})
        result[0]["instance_name"] = "mutated"

        assert len(configs) == 2
        assert configs[0]["instance_name"] == "test1"

"""Unit tests for AppFactory."""

from unittest.mock import Mock, patch

from pydantic import field_validator

from hassette import AppConfig
from hassette.core.app_lifecycle.common import ActionOutcomes
from hassette.core.app_lifecycle.factory import AppFactory
from hassette.schemas.app_config_shape import normalize_app_config
from hassette.schemas.app_outcomes import OutcomeResult
from tests.support.outcomes import AnyNameOutcomes

from .conftest import as_app_class, configured, created_names, failures, make_app_class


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

        results = factory.create_instances(
            "test_app", mock_manifest, configured(mock_manifest), outcomes=AnyNameOutcomes()
        )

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

        results = factory.create_instances(
            "test_app", mock_manifest, configured(mock_manifest), outcomes=AnyNameOutcomes()
        )

        assert mock_app_class.call_count == 2
        assert len(created_names(results)) == 2
        assert created_names(results) == ["instance_0", "instance_1"]

    @patch("hassette.core.app_lifecycle.factory.cached_load_error")
    def test_create_instances_class_load_failure(
        self, mock_get_error, factory: AppFactory, mock_registry: Mock, mock_manifest
    ):
        """Records failure against the first configured name when class loading fails."""
        cached_error = ValueError("Failed to load")
        mock_get_error.return_value = cached_error

        results = factory.create_instances(
            "test_app", mock_manifest, configured(mock_manifest), outcomes=AnyNameOutcomes()
        )

        assert failures(results) == {"test_instance": cached_error}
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

        results = factory.create_instances(
            "test_app", mock_manifest, configured(mock_manifest), outcomes=AnyNameOutcomes()
        )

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
        results = factory.create_instances(
            "test_app", mock_manifest, configured(mock_manifest), outcomes=AnyNameOutcomes()
        )

        assert failures(results) == {"test_instance": create_error}
        assert not created_names(results)

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_create_instances_passes_manifest_to_constructor(self, mock_load_class, factory: AppFactory, mock_manifest):
        """Passes the section's manifest to the App constructor per instance (regression #1062)."""
        mock_load_class.return_value = mock_app_class = make_app_class()
        mock_manifest.app_config = [{"instance_name": "instance_0"}]

        factory.create_instances("test_app", mock_manifest, configured(mock_manifest), outcomes=AnyNameOutcomes())

        assert mock_app_class.call_args.kwargs["app_manifest"] is mock_manifest

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_create_instances_passes_app_key_to_constructor(
        self, mock_load_class, factory: AppFactory, mock_manifest
    ) -> None:
        """Passes the app_key loop value to the App constructor (regression #1060)."""
        mock_load_class.return_value = mock_app_class = make_app_class()
        mock_manifest.app_config = [{"instance_name": "instance_0"}]

        factory.create_instances("kitchen_lights", mock_manifest, configured(mock_manifest), outcomes=AnyNameOutcomes())

        assert mock_app_class.call_args.kwargs["app_key"] == "kitchen_lights"

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_create_instances_passes_each_instance_capture_state(
        self, mock_load_class, factory: AppFactory, mock_registry: Mock, mock_manifest
    ) -> None:
        """Each App is built with its own registry capture state, so a captured one starts at DEBUG (spec 148 D7)."""
        mock_load_class.return_value = mock_app_class = make_app_class()
        mock_manifest.app_config = [{"instance_name": "captured"}, {"instance_name": "plain"}]
        mock_registry.is_debug_captured = Mock(side_effect=lambda _key, name: name == "captured")

        factory.create_instances("test_app", mock_manifest, configured(mock_manifest), outcomes=AnyNameOutcomes())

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

        results = factory.create_instances(
            "test_app", mock_manifest, configured(mock_manifest), outcomes=AnyNameOutcomes()
        )

        assert len(created_names(results)) == 3

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_create_instances_creates_only_the_names_asked_for(
        self, mock_load_class, factory: AppFactory, mock_manifest
    ):
        mock_load_class.return_value = make_app_class()
        mock_manifest.app_config = [{"instance_name": "instance_0"}, {"instance_name": "instance_1"}]

        results = factory.create_instances("test_app", mock_manifest, ["instance_1"], outcomes=AnyNameOutcomes())

        assert created_names(results) == ["instance_1"]

    @patch("hassette.core.app_lifecycle.factory.cached_load_error")
    def test_class_load_failure_fails_every_name_with_the_same_error(
        self, mock_get_error, factory: AppFactory, mock_manifest
    ):
        """One class serves every instance, so each is recorded as failed instead of one standing in for all."""
        mock_get_error.return_value = error = ValueError("Failed to load")
        names = ["instance_0", "instance_1"]
        outcomes = AnyNameOutcomes()

        results = factory.create_instances("test_app", mock_manifest, names, outcomes=outcomes)

        assert failures(results) == dict.fromkeys(names, error)
        assert [(o.instance_name, o.result, o.reason) for o in outcomes.snapshot()] == [
            (name, OutcomeResult.FAILED, "the app class failed to load: Failed to load") for name in names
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

        result = factory.load_class("test_app", mock_manifest)

        assert result is mock_app_class
        mock_load_class.assert_called_once()

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    @patch("hassette.core.app_lifecycle.factory.cached_load_error", return_value=ValueError("boom"))
    def test_load_class_returns_none_when_previously_failed(
        self, mock_failed, mock_load_class, factory: AppFactory, mock_manifest
    ):
        """A plain load of a previously failed class returns None without trying the import again."""
        result = factory.load_class("test_app", mock_manifest)

        assert result is None
        mock_load_class.assert_not_called()

    @patch("hassette.core.app_lifecycle.factory.load_app_class_from_manifest")
    def test_load_class_logs_error_on_failure(self, mock_load_class, factory: AppFactory, mock_manifest):
        """Returns None on load failure."""
        mock_load_class.side_effect = ImportError("Module not found")

        result = factory.load_class("test_app", mock_manifest)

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

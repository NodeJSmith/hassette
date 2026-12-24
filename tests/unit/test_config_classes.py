"""Tests for AppManifest validation and model_dump privacy behavior on HassetteConfig.

HassetteConfig's extra fields must be excluded from serialization by default to prevent accidental exposure of
sensitive values (e.g. tokens, secrets). AppManifest forbids extra fields outright.
"""

import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from hassette.config.classes import AppManifest


def make_manifest(**overrides) -> AppManifest:  # factory-local: returns AppManifest, not AppManifestInfo
    """Create an AppManifest with sensible defaults, merging any overrides."""
    defaults = {
        "app_key": "test_app",
        "filename": "test_app.py",
        "class_name": "TestApp",
        "display_name": "Test App",
        "app_dir": Path("/tmp/apps"),
        "full_path": Path("/tmp/apps/test_app.py"),
        "app_config": {"instance_name": "test_app"},
    }
    defaults.update(overrides)
    return AppManifest.model_validate(defaults)


class TestAppManifestExtraKeys:
    """AppManifest rejects keys it doesn't declare."""

    def test_unknown_key_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="secret_token"):
            make_manifest(secret_token="super-secret")

    def test_old_cache_key_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="cache_key"):
            make_manifest(cache_key="household")

    def test_declared_fields_dump(self) -> None:
        result = make_manifest().model_dump()

        assert result["app_key"] == "test_app"
        assert result["filename"] == "test_app.py"
        assert result["class_name"] == "TestApp"
        assert result["enabled"] is True


class TestValidateAppManifest:
    """Tests for the AppManifest before-validator."""

    def test_input_is_not_mutated(self, tmp_path: Path) -> None:
        """Every field the validator fills or rewrites lands on the manifest, not on the input dict.

        ``app_dir`` points at a file so the branch that rewrites ``filename`` and ``app_dir`` runs too.
        """
        app_file = tmp_path / "real_app.py"
        app_file.touch()
        values = {
            "app_key": "test_app",
            "filename": "test_app.py",
            "class_name": "TestApp",
            "app_dir": str(app_file),
            "full_path": app_file,
            "app_config": {"instance_name": "test_app"},
        }
        snapshot = copy.deepcopy(values)

        manifest = AppManifest.model_validate(values)

        assert values == snapshot
        assert manifest.app_dir == tmp_path
        assert manifest.filename == "real_app.py"
        assert manifest.display_name == "test_app"

    def test_missing_required_keys_are_listed(self) -> None:
        with pytest.raises(ValidationError, match="missing required keys: class_name, filename, app_dir"):
            AppManifest.model_validate({"app_key": "test_app"})


class TestAppManifestAutostart:
    """Tests for AppManifest.autostart field."""

    def test_autostart_defaults_to_true(self) -> None:
        """A manifest with no autostart key should have autostart=True."""
        manifest = make_manifest()
        assert manifest.autostart is True

    def test_autostart_absent_key_defaults_to_true(self) -> None:
        """Validating a manifest dict that omits autostart yields autostart=True."""
        values = {
            "app_key": "test_app",
            "filename": "test_app.py",
            "class_name": "TestApp",
            "display_name": "Test App",
            "app_dir": Path("/tmp/apps"),
            "full_path": Path("/tmp/apps/test_app.py"),
            "app_config": {"instance_name": "test_app"},
        }
        assert "autostart" not in values
        manifest = AppManifest.model_validate(values)
        assert manifest.autostart is True

    def test_autostart_false_parses_correctly(self) -> None:
        """autostart=False parses and round-trips."""
        manifest = make_manifest(autostart=False)
        assert manifest.autostart is False

    def test_autostart_false_in_model_dump(self) -> None:
        """Autostart appears in model_dump output."""
        manifest = make_manifest(autostart=False)
        result = manifest.model_dump()
        assert result["autostart"] is False

    def test_autostart_true_in_model_dump(self) -> None:
        """autostart=True appears in model_dump output."""
        manifest = make_manifest()
        result = manifest.model_dump()
        assert result["autostart"] is True


class TestAppManifestDisplayName:
    """Tests for AppManifest.display_name auto-computation."""

    def test_configured_app_defaults_display_name_to_app_key(self) -> None:
        manifest = make_manifest(display_name=None)
        assert manifest.display_name == "test_app"

    def test_explicit_display_name_preserved(self) -> None:
        manifest = make_manifest(display_name="Custom Name")
        assert manifest.display_name == "Custom Name"


class TestAppManifestDescription:
    """Tests for AppManifest.description validation."""

    def test_description_defaults_to_none(self) -> None:
        assert make_manifest().description is None

    def test_description_accepted(self) -> None:
        manifest = make_manifest(description="Turns on the porch light at sunset")
        assert manifest.description == "Turns on the porch light at sunset"

    def test_description_whitespace_stripped(self) -> None:
        manifest = make_manifest(description="  Porch light  ")
        assert manifest.description == "Porch light"

    @pytest.mark.parametrize("value", ["line one\nline two", "line one\rline two", "line one\r\nline two"])
    def test_description_rejects_line_breaks(self, value: str) -> None:
        with pytest.raises(ValidationError, match="single line"):
            make_manifest(description=value)

    def test_description_trailing_newline_is_stripped_not_rejected(self) -> None:
        manifest = make_manifest(description="Porch light\n")
        assert manifest.description == "Porch light"

    def test_description_rejects_over_200_chars(self) -> None:
        with pytest.raises(ValidationError, match="at most 200"):
            make_manifest(description="x" * 201)

    def test_description_accepts_exactly_200_chars(self) -> None:
        assert make_manifest(description="x" * 200).description == "x" * 200


class TestAppManifestStoreKey:
    """Tests for AppManifest.store_key field and its framework-prefix validation."""

    def test_store_key_defaults_to_empty_string(self) -> None:
        manifest = make_manifest()
        assert manifest.store_key == ""

    def test_store_key_rejects_bare_framework_key(self) -> None:
        with pytest.raises(ValidationError, match="framework-reserved prefix"):
            make_manifest(store_key="__hassette__")

    def test_store_key_rejects_framework_prefixed_key(self) -> None:
        with pytest.raises(ValidationError, match="framework-reserved prefix"):
            make_manifest(store_key="__hassette__.foo")

    def test_store_key_rejects_absolute_path(self) -> None:
        with pytest.raises(ValidationError, match="relative path"):
            make_manifest(store_key="/tmp/evil")

    def test_store_key_rejects_parent_traversal(self) -> None:
        with pytest.raises(ValidationError, match="parent-directory traversal"):
            make_manifest(store_key="../shared")

    def test_store_key_rejects_embedded_parent_traversal(self) -> None:
        with pytest.raises(ValidationError, match="parent-directory traversal"):
            make_manifest(store_key="valid/../escape")

    @pytest.mark.parametrize("store_key", ["C:", "C:evil", "C:\\evil", "\\\\server\\share\\evil", "\\evil"])
    def test_store_key_rejects_windows_anchored_path(self, store_key: str) -> None:
        """Drive- or root-anchored Windows paths are rejected on every host, since they discard data_dir on Windows."""
        with pytest.raises(ValidationError, match="relative path"):
            make_manifest(store_key=store_key)

    def test_store_key_rejects_backslash_parent_traversal(self) -> None:
        with pytest.raises(ValidationError, match="parent-directory traversal"):
            make_manifest(store_key="valid\\..\\escape")

    def test_store_key_rejects_data_dir_itself(self) -> None:
        with pytest.raises(ValidationError, match="subdirectory"):
            make_manifest(store_key=".")

    def test_store_key_accepts_custom_value(self) -> None:
        manifest = make_manifest(store_key="my-custom-key")
        assert manifest.store_key == "my-custom-key"

    def test_store_key_accepts_nested_relative_path(self) -> None:
        manifest = make_manifest(store_key="app/subcache")
        assert manifest.store_key == "app/subcache"


class TestHassetteConfigModelDump:
    """model_dump on HassetteConfig excludes extra fields."""

    def test_extra_fields_excluded(self, test_config) -> None:
        if test_config.__pydantic_extra__ is None:
            test_config.__pydantic_extra__ = {}
        test_config.__pydantic_extra__["some_random_env"] = "leaked_value"

        try:
            result = test_config.model_dump()
            assert "some_random_env" not in result
        finally:
            test_config.__pydantic_extra__.pop("some_random_env", None)

    def test_declared_fields_present(self, test_config) -> None:
        result = test_config.model_dump()

        assert "token" in result
        assert "base_url" in result
        assert "logging" in result
        assert "log_level" in result["logging"]

    def test_model_dump_json_excludes_extras(self, test_config) -> None:
        if test_config.__pydantic_extra__ is None:
            test_config.__pydantic_extra__ = {}
        test_config.__pydantic_extra__["secret_sauce"] = "hidden"

        try:
            result = json.loads(test_config.model_dump_json())
            assert "secret_sauce" not in result
            assert "base_url" in result
        finally:
            test_config.__pydantic_extra__.pop("secret_sauce", None)

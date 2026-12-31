"""Integration tests for GET /api/apps/{app_key}/config."""

import json
from enum import StrEnum
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from hassette_wire import SettingSource
from httpx2 import AsyncClient, Response
from pydantic import BaseModel, Field, SecretStr
from whenever import Instant

from hassette.app.app_config import AppConfig
from hassette.app.loader import APP_CODE
from hassette.config import HassetteConfig
from hassette.config.models import BlockingIODetectionConfig, LoggingConfig
from hassette.config.state import PendingRestart, RejectedLoad
from hassette.web.config_view import MASK_SENTINEL
from tests.integration.conftest import make_manifest_mock

from .conftest import CONFIG_PATH as GLOBAL_CONFIG_PATH


async def get_app_config(
    client: AsyncClient, mock_hassette, *, app_cls: type | None = None, app_key: str = "my_app", **manifest_kwargs
) -> Response:
    """Wire a manifest plus the loaded app class the registry would return, then GET the endpoint.

    `app_cls=None` models a disabled app: no live instance, so no schema is available and masking
    falls back to its safe floor. Returns the raw `Response` rather than parsed JSON because
    several tests assert against the whole body text, proving a plaintext secret never reaches the
    wire anywhere.
    """
    mock_hassette._app_handler.registry.get_manifest.return_value = make_manifest_mock(
        app_key=app_key, **manifest_kwargs
    )
    # an app is found by key alone, for its config class; looked up by instance name, none is running
    live = app_cls() if app_cls is not None else None
    mock_hassette._app_handler.registry.get.side_effect = lambda _key, name=None: live if name is None else None

    response = await client.get(f"/api/apps/{app_key}/config")

    assert response.status_code == 200, response.text
    return response


def entry_values(response: Response, index: int = 0) -> Any:
    """The settings served for one instance. None is running here, so these are what its config entry sets."""
    return response.json()["instances"][index]["values"]


def manifest_entry(app_config: Any, app_key: str = "my_app") -> dict:
    """One entry shaped like the `apps.manifests` mapping inside dumped global config values."""
    return {app_key: {"app_key": app_key, "app_config": app_config}}


async def get_global_config(
    client: AsyncClient, mock_hassette, *, manifests: dict, app_cls: type | None = None
) -> Response:
    """Seed `apps.manifests` in the dumped config values, then GET the global config endpoint."""
    mock_hassette.config.model_dump.return_value["apps"]["manifests"] = manifests
    # an app is found by key alone, for its config class; looked up by instance name, none is running
    live = app_cls() if app_cls is not None else None
    mock_hassette._app_handler.registry.get.side_effect = lambda _key, name=None: live if name is None else None

    response = await client.get(GLOBAL_CONFIG_PATH)

    assert response.status_code == 200, response.text
    return response


class TestAppConfigEndpoint:
    """Tests for GET /api/apps/{app_key}/config."""

    @pytest.mark.parametrize(("scheduler_level", "framework_level"), [("INFO", "INFO"), ("DEBUG", None)])
    async def test_says_what_unset_framework_settings_come_to(
        self, client, mock_hassette, scheduler_level: str, framework_level: str | None
    ) -> None:
        """An app's unset levels are served as Hassette's own, or as None when its parts log at different levels."""
        mock_hassette.config.logging = LoggingConfig.model_validate(
            {"apps": "WARNING", "scheduler_service": scheduler_level}
        )
        mock_hassette.config.blocking_io = BlockingIODetectionConfig()

        response = await get_app_config(client, mock_hassette, app_config={"instance_name": "myapp_0"})

        assert response.json()["hassette_defaults"] == {
            "log_level": "WARNING",
            "framework_log_level": framework_level,
            "blocking_io_behavior": "warn",
        }

    async def test_known_app_returns_config(self, client, mock_hassette) -> None:
        """Returns 200 with AppConfigResponse for a known app key."""
        response = await get_app_config(
            client,
            mock_hassette,
            app_cls=AppWithBasicConfig,
            filename="my_app.py",
            class_name="MyApp",
            enabled=True,
            app_config={"instance_name": "myapp_0", "brightness": 100},
        )

        data = response.json()
        assert data["app_key"] == "my_app"
        assert data["filename"] == "my_app.py"
        assert data["class_name"] == "MyApp"
        assert data["enabled"] is True
        # Plain (non-secret) fields render unmasked through the schema-driven path.
        assert entry_values(response)["brightness"] == 100
        assert entry_values(response)["instance_name"] == "myapp_0"

    async def test_unknown_app_returns_404(self, client, mock_hassette) -> None:
        """Returns 404 when app_key is not in the registry."""
        mock_hassette._app_handler.registry.get_manifest.return_value = None

        response = await client.get("/api/apps/nonexistent_app/config")

        assert response.status_code == 404

    async def test_multi_instance_app_returns_list_config(self, client, mock_hassette) -> None:
        """Returns list config for a multi-instance app."""
        list_config = [
            {"instance_name": "myapp_0", "zone": "kitchen"},
            {"instance_name": "myapp_1", "zone": "bedroom"},
        ]
        response = await get_app_config(
            client, mock_hassette, app_cls=AppWithBasicConfig, class_name="MyApp", app_config=list_config
        )

        data = response.json()
        assert len(data["instances"]) == 2
        assert entry_values(response, 0)["zone"] == "kitchen"
        assert entry_values(response, 1)["zone"] == "bedroom"

    async def test_disabled_app_secrets_masked_without_schema(self, client, mock_hassette) -> None:
        """A disabled app has no running instance and no loaded class, so no schema is
        available, every value is masked as a safe floor so a secret never leaks.
        """
        # app_cls=None: no live instance for a disabled app — the path the old code left unmasked.
        response = await get_app_config(
            client,
            mock_hassette,
            app_key="disabled_app",
            enabled=False,
            app_config={"password": "hunter2", "retries": 3},
        )

        data = response.json()
        assert data["enabled"] is False
        # The plaintext secret never reaches the wire.
        assert "hunter2" not in response.text
        assert entry_values(response)["password"] == MASK_SENTINEL
        # A number can be a secret too (a PIN), so it is masked like a string.
        assert entry_values(response)["retries"] == MASK_SENTINEL
        assert data["config_schema"] is None

    async def test_invalid_app_key_returns_400(self, client) -> None:
        """Invalid app_key format returns 400."""
        response = await client.get("/api/apps/!!invalid!!/config")

        assert response.status_code == 400

    async def test_framework_fields_returned(self, client, mock_hassette) -> None:
        """framework_fields lists the settings every app has, leaving ``enabled`` to the app."""
        response = await get_app_config(
            client, mock_hassette, app_cls=AppWithBasicConfig, app_config={"brightness": 100}
        )

        assert response.json()["framework_fields"] == [
            "instance_name",
            "log_level",
            "framework_log_level",
            "blocking_io_behavior",
            "autostart",
        ]

    async def test_autostart_returned(self, client, mock_hassette) -> None:
        """Response includes autostart from the manifest."""
        response = await get_app_config(
            client, mock_hassette, app_cls=AppWithBasicConfig, autostart=False, app_config={"brightness": 100}
        )

        assert response.json()["autostart"] is False

    async def test_manifest_fields_in_schema(self, client, mock_hassette) -> None:
        """Config schema describes autostart, and leaves the name ``enabled`` to the app."""
        response = await get_app_config(
            client, mock_hassette, app_cls=AppWithBasicConfig, app_config={"brightness": 100}
        )

        props = response.json()["config_schema"]["properties"]
        assert "enabled" not in props
        assert "autostart" in props
        assert props["autostart"]["type"] == "boolean"


def has_ref(obj: Any) -> bool:
    """Return True if the object or any nested value contains a '$ref' key."""
    if isinstance(obj, dict):
        return "$ref" in obj or any(has_ref(v) for v in obj.values())
    if isinstance(obj, list):
        return any(has_ref(v) for v in obj)
    return False


class UnmaskedKeyConfig(BaseModel):
    """Stub app config: api_key is a plain str — schema says it is NOT a secret."""

    api_key: str = "default"


class MaskedKeyConfig(BaseModel):
    """Stub app config: api_key is SecretStr — schema marks it writeOnly/password."""

    instance_name: str = ""
    api_key: SecretStr


class NestedGroup(BaseModel):
    """Nested sub-model that forces a $ref in the raw JSON schema."""

    host: str = "localhost"
    port: int = 8080


class NestedAppConfig(BaseModel):
    """Stub app config with a nested model — raw schema has $defs/$ref."""

    connection: NestedGroup = NestedGroup()
    name: str = "default"


class AppWithUnmaskedKey:
    app_config_cls = UnmaskedKeyConfig


class AppWithMaskedKey:
    app_config_cls = MaskedKeyConfig


class AppWithNested:
    app_config_cls = NestedAppConfig


class BasicAppConfig(BaseModel):
    """Stub app config with only plain (non-secret) fields — nothing should mask."""

    instance_name: str = ""
    brightness: int = 0
    zone: str = ""


class AppWithBasicConfig:
    app_config_cls = BasicAppConfig


class SecretHolder(BaseModel):
    """Nested sub-model carrying a secret, used as a list element."""

    label: str = "unnamed"
    token: SecretStr


class ContainerSecretConfig(BaseModel):
    """Stub app config holding secrets inside containers rather than as scalar fields.

    An app author's third-party credentials commonly land in a list or mapping rather than
    a single field. Each of these maps to a different JSON-schema key.
    """

    api_keys: list[SecretStr] = []
    creds: dict[str, SecretStr] = {}
    holders: list[SecretHolder] = []


class AppWithContainerSecrets:
    app_config_cls = ContainerSecretConfig


class TestAppConfigTypeDrivenMasking:
    """Tests for type-driven masking on the app config endpoint.

    A field typed ``SecretStr`` is masked; a plain ``str`` field with
    a secret-sounding name is NOT masked. Masking is driven by the schema's
    writeOnly/format markers, never by field name.
    """

    async def test_untyped_str_field_renders_unmasked(self, client, mock_hassette) -> None:
        """api_key: str is NOT masked even though its name sounds like a secret.

        The old regex would mask this; the new schema-driven path must not.
        """
        response = await get_app_config(
            client, mock_hassette, app_cls=AppWithUnmaskedKey, app_config={"api_key": "my-real-value"}
        )

        assert entry_values(response)["api_key"] == "my-real-value"

    async def test_secret_str_field_renders_masked(self, client, mock_hassette) -> None:
        """api_key: SecretStr IS masked — the schema marks it as a secret."""
        response = await get_app_config(
            client, mock_hassette, app_cls=AppWithMaskedKey, app_config={"api_key": "plaintext-secret"}
        )

        assert entry_values(response)["api_key"] == MASK_SENTINEL

    async def test_plaintext_never_appears_for_secret_str_field(self, client, mock_hassette) -> None:
        """Plaintext of a SecretStr field must not appear anywhere in the response body."""
        response = await get_app_config(
            client, mock_hassette, app_cls=AppWithMaskedKey, app_config={"api_key": "super-secret-value-12345"}
        )

        assert "super-secret-value-12345" not in response.text


class TestAppConfigContainerMasking:
    """Secrets held inside containers are masked in the response, not just in ``mask_values``.

    A unit test proves the masking function; these prove the bytes that leave the endpoint.
    """

    async def test_list_of_secrets_masked_in_response(self, client, mock_hassette) -> None:
        """api_keys: list[SecretStr] is masked element-wise."""
        response = await get_app_config(
            client,
            mock_hassette,
            app_cls=AppWithContainerSecrets,
            app_config={"api_keys": ["first-plaintext", "second-plaintext"]},
        )

        assert entry_values(response)["api_keys"] == [MASK_SENTINEL, MASK_SENTINEL]

    async def test_dict_of_secrets_masked_in_response(self, client, mock_hassette) -> None:
        """creds: dict[str, SecretStr] is masked by value, keys preserved."""
        response = await get_app_config(
            client,
            mock_hassette,
            app_cls=AppWithContainerSecrets,
            app_config={"creds": {"prod": "prod-plaintext", "dev": "dev-plaintext"}},
        )

        assert entry_values(response)["creds"] == {"prod": MASK_SENTINEL, "dev": MASK_SENTINEL}

    async def test_secret_in_listed_model_masked_in_response(self, client, mock_hassette) -> None:
        """A secret on a model nested under a list is masked; its plain sibling is not."""
        response = await get_app_config(
            client,
            mock_hassette,
            app_cls=AppWithContainerSecrets,
            app_config={"holders": [{"label": "broker", "token": "broker-plaintext"}]},
        )

        holder = entry_values(response)["holders"][0]
        assert holder["token"] == MASK_SENTINEL
        assert holder["label"] == "broker"

    async def test_container_plaintext_never_appears_in_response_body(self, client, mock_hassette) -> None:
        """No container-held plaintext survives anywhere in the body."""
        response = await get_app_config(
            client,
            mock_hassette,
            app_cls=AppWithContainerSecrets,
            app_config={
                "api_keys": ["listed-secret-12345"],
                "creds": {"prod": "mapped-secret-67890"},
                "holders": [{"label": "broker", "token": "nested-secret-abcde"}],
            },
        )

        assert "listed-secret-12345" not in response.text
        assert "mapped-secret-67890" not in response.text
        assert "nested-secret-abcde" not in response.text


class TestSchemaDeref:
    """Both config endpoints return schemas with all $refs resolved.

    ``config_schema`` is the deref'd schema on both.
    """

    async def test_app_config_schema_has_no_ref(self, client, mock_hassette) -> None:
        """App config endpoint: config_schema is fully inlined (no $ref after deref)."""
        response = await get_app_config(
            client,
            mock_hassette,
            app_cls=AppWithNested,
            app_config={"connection": {"host": "myhost", "port": 9090}, "name": "test"},
        )

        data = response.json()
        # config_schema must be fully inlined — the nested group schema is under connection.properties
        assert data["config_schema"] is not None
        assert not has_ref(data["config_schema"]), (
            f"config_schema still contains $ref: {json.dumps(data['config_schema'], indent=2)}"
        )

    async def test_global_config_schema_has_no_ref(self, client) -> None:
        """Global config endpoint: config_schema is fully inlined (no $ref after deref)."""
        response = await client.get("/api/config")

        assert response.status_code == 200
        data = response.json()
        assert "config_schema" in data
        assert "config_values" in data
        assert not has_ref(data["config_schema"]), (
            f"config_schema still contains $ref: {json.dumps(data['config_schema'], indent=2)}"
        )

    async def test_app_config_nested_group_inlined_in_schema(self, client, mock_hassette) -> None:
        """After deref, nested group properties are inlined directly under the property node."""
        response = await get_app_config(
            client,
            mock_hassette,
            app_cls=AppWithNested,
            app_config={"connection": {"host": "h", "port": 1}, "name": "n"},
        )

        schema = response.json()["config_schema"]
        assert schema is not None
        conn_prop = schema.get("properties", {}).get("connection", {})
        assert "properties" in conn_prop, f"connection schema not inlined: {conn_prop}"
        assert "host" in conn_prop["properties"]


class TestGlobalConfigManifestMasking:
    """Secret fields inside manifests' ``app_config`` are masked in the global config endpoint."""

    async def test_secret_str_field_renders_masked_in_manifest(self, client, mock_hassette) -> None:
        """A SecretStr field in a manifest's app_config is replaced by the mask sentinel."""
        response = await get_global_config(
            client,
            mock_hassette,
            manifests=manifest_entry({"api_key": "plaintext-secret"}),
            app_cls=AppWithMaskedKey,
        )

        manifests = response.json()["config_values"]["apps"]["manifests"]
        assert manifests["my_app"]["app_config"]["api_key"] == MASK_SENTINEL

    async def test_plain_str_field_renders_unmasked_in_manifest(self, client, mock_hassette) -> None:
        """A plain str field is NOT masked — masking is schema-driven, not name-driven."""
        response = await get_global_config(
            client,
            mock_hassette,
            manifests=manifest_entry({"api_key": "my-real-value"}),
            app_cls=AppWithUnmaskedKey,
        )

        manifests = response.json()["config_values"]["apps"]["manifests"]
        assert manifests["my_app"]["app_config"]["api_key"] == "my-real-value"

    async def test_safe_floor_when_no_schema(self, client, mock_hassette) -> None:
        """When no app class is available, every value is masked as a safe floor."""
        mock_hassette.config.apps.manifests = {}
        response = await get_global_config(
            client,
            mock_hassette,
            manifests=manifest_entry({"password": "hunter2", "retries": 3}, app_key="disabled_app"),
        )

        app_config = response.json()["config_values"]["apps"]["manifests"]["disabled_app"]["app_config"]
        assert app_config["password"] == MASK_SENTINEL
        assert app_config["retries"] == MASK_SENTINEL

    async def test_plaintext_never_appears_in_response_body(self, client, mock_hassette) -> None:
        """Plaintext of a SecretStr field must not appear anywhere in the response body."""
        response = await get_global_config(
            client,
            mock_hassette,
            manifests=manifest_entry({"api_key": "super-secret-value-12345"}),
            app_cls=AppWithMaskedKey,
        )

        assert "super-secret-value-12345" not in response.text

    async def test_multi_instance_manifest_masked(self, client, mock_hassette) -> None:
        """Each instance in a multi-instance manifest has its secrets masked."""
        response = await get_global_config(
            client,
            mock_hassette,
            manifests=manifest_entry(
                [
                    {"instance_name": "myapp_0", "api_key": "secret-0"},
                    {"instance_name": "myapp_1", "api_key": "secret-1"},
                ]
            ),
            app_cls=AppWithMaskedKey,
        )

        app_config = response.json()["config_values"]["apps"]["manifests"]["my_app"]["app_config"]
        assert isinstance(app_config, list)
        assert app_config[0]["api_key"] == MASK_SENTINEL
        assert app_config[1]["api_key"] == MASK_SENTINEL
        assert app_config[0]["instance_name"] == "myapp_0"

    async def test_no_manifests_passes_through(self, client) -> None:
        """When no manifests exist in config values, the response is unchanged."""
        response = await client.get("/api/config")

        assert response.status_code == 200
        data = response.json()
        assert "config_values" in data


async def test_global_config_lists_settings_waiting_for_a_restart(client, mock_hassette) -> None:
    """A setting changed on disk is listed with both values; a secret only says that it changed."""
    state = mock_hassette.config.state
    changed_at = Instant.from_timestamp(1_800_000_000)
    source = SettingSource(kind="config_file", name="/config/hassette.toml")
    pending = {
        "token": PendingRestart("token", SecretStr("old-secret"), SecretStr("new-secret"), changed_at, source),
        "base_url": PendingRestart("base_url", "http://a:8123", "http://b:8123", changed_at, source),
    }

    with patch.object(state, "pending", pending):
        response = await client.get("/api/config")

    base_url, token = response.json()["pending_restart"]
    assert (base_url["old_value"], base_url["new_value"], base_url["secret"]) == (
        "http://a:8123",
        "http://b:8123",
        False,
    )
    assert (token["old_value"], token["new_value"], token["secret"]) == (None, None, True)
    assert token["changed_at"] == 1_800_000_000
    assert token["source"] == {"kind": "config_file", "name": "/config/hassette.toml"}
    assert "-secret" not in response.text


@pytest.mark.parametrize("path", ["/api/config", "/api/health"])
async def test_a_rejected_reload_is_reported(client, mock_hassette, path: str) -> None:
    """Both the config and the system status say that the last reload was rejected, and where."""
    saved = Instant.from_timestamp(1_800_000_000)
    rejected = RejectedLoad("bad port", saved, Path("/config/hassette.toml"), saved)

    with patch.object(mock_hassette.config.state, "rejected", rejected):
        body = (await client.get(path)).json()

    field = "reload_error" if path == "/api/config" else "config_reload_error"
    assert body[field] == {
        "message": "bad port",
        "rejected_at": 1_800_000_000,
        "file": "/config/hassette.toml",
        "file_saved_at": 1_800_000_000,
    }


async def test_health_lists_config_and_app_files_that_are_not_in_use(client, mock_hassette) -> None:
    toml, app, gone = Path("/config/hassette.toml"), Path("/apps/motion.py"), Path("/apps/old.py")
    saved = Instant.from_timestamp(1_800_000_000)

    with (
        patch.object(mock_hassette.config.state, "unread_files", return_value={toml: saved}),
        patch.object(APP_CODE, "unread_files", return_value={app: saved, gone: None}),
    ):
        body = (await client.get("/api/health")).json()

    assert body["unread_files"] == [
        {"file": str(toml), "saved_at": 1_800_000_000},
        {"file": str(app), "saved_at": 1_800_000_000},
        {"file": str(gone), "saved_at": None},
    ]


async def test_health_still_answers_when_the_files_cannot_be_looked_up(client) -> None:
    with patch.object(APP_CODE, "unread_files", side_effect=OSError("disk gone")):
        response = await client.get("/api/health")

    assert response.status_code == 200
    assert response.json()["unread_files"] is None


async def test_an_app_that_is_not_running_lists_only_what_its_entry_sets(client, mock_hassette) -> None:
    """Without a running instance, defaults and environment variables are unknown, and the response says so."""
    response = await get_app_config(client, mock_hassette, app_config={"instance_name": "porch", "delay": 5})

    (instance,) = response.json()["instances"]
    assert instance["instance_name"] == "porch"
    assert instance["complete"] is False
    assert set(instance["values"]) == set(instance["sources"]) == {"instance_name", "delay"}


async def test_global_config_omits_app_tables_as_written(client, mock_hassette, tmp_path: Path) -> None:
    """``apps.apps`` holds each app's config exactly as written, so it never leaves the process."""
    toml = tmp_path / "hassette.toml"
    toml.write_text("""
[hassette.web_api]
auth_enabled = false
[hassette.apps.demo]
filename = "demo.py"
class_name = "Demo"
config = { TOKEN = "as-written-value" }
""")
    mock_hassette.config = HassetteConfig(config_file=toml, env_file=[])

    response = await client.get("/api/config")

    assert response.status_code == 200, response.text
    assert "apps" not in response.json()["config_values"]["apps"]
    assert "as-written-value" not in response.text


class Speed(StrEnum):
    """The enum's own docstring."""

    FAST = "fast"


class Nested(BaseModel):
    anything: Any = "nested-default"
    default: str = "a field named default"


class AppWithDefaults:
    class app_config_cls(AppConfig):  # noqa: D106 - stands where an app class holds its config class
        token: SecretStr = SecretStr("default-token")
        anything: Any = "default-anything"
        enabled: bool = True
        speed: Speed = Speed.FAST
        """How fast."""
        nested: list[Nested] = Field(default_factory=list)


async def test_schema_defaults_are_masked_like_values(client, mock_hassette) -> None:
    response = await get_app_config(client, mock_hassette, app_cls=AppWithDefaults, app_config={})

    properties = response.json()["config_schema"]["properties"]
    assert properties["token"]["default"] == MASK_SENTINEL
    assert properties["anything"]["default"] == "default-anything"
    assert "default-token" not in response.text
    assert properties["enabled"]["type"] == "boolean", "an app's own field named `enabled` is its own"
    assert properties["speed"]["default"] == "fast"
    assert properties["speed"]["description"] == "How fast."
    assert "nested-default" not in response.text
    assert "default" in properties["nested"]["items"]["properties"]

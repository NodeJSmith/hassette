"""Secrets written in shapes an app's schema doesn't name must not be served."""

import dataclasses
import json
from typing import Annotated, Any

import pytest
from pydantic import (
    AliasChoices,
    AliasPath,
    BaseModel,
    ConfigDict,
    Field,
    Json,
    PlainSerializer,
    Secret,
    SecretStr,
    ValidationError,
    WithJsonSchema,
)

from hassette.app.app_config import AppConfig
from hassette.web.config_view import MASK_SENTINEL, mask_setting_values

PLAINTEXT = "plain-text-value"


class Aliased(BaseModel):
    token: SecretStr = Field(validation_alias=AliasChoices("api_key", "token_x"))


class Pathed(AppConfig):
    token: SecretStr = Field(validation_alias=AliasPath("creds", "token"))


class Tree(BaseModel):
    token: SecretStr
    child: "Tree | None" = None


class Extras(BaseModel):
    model_config = ConfigDict(extra="allow")

    label: str = ""


@dataclasses.dataclass
class Login:
    password: Secret[str]


class ShapesConfig(AppConfig):
    token: SecretStr | None = None
    group: Aliased | None = None
    tree: Tree | None = None
    generic: Secret[str] | None = None
    pin: Secret[int] | None = None
    generics: list[Secret[str]] = Field(default_factory=list)
    login: Login | None = None
    extras: Extras | None = None
    anything: dict[str, Any] = Field(default_factory=dict)
    labels: dict[str, str] = Field(default_factory=dict)
    name: str = ""
    count: int = 0
    ratio: float | str = 0.0
    names: list[str] = Field(default_factory=list)
    pair: tuple[str, int] | None = None
    encoded: Json[Aliased] | None = None
    encoded_secret: Json[SecretStr] | None = None
    either_dict: Aliased | dict[str, str] | None = None
    either_any: Aliased | Any = None
    either_login: Login | dict[str, str] | None = None
    owners: dict[SecretStr, str] = Field(default_factory=dict)
    api: SecretStr | None = None
    other: str = Field("", validation_alias=AliasChoices("other", "api"))
    disguised: Annotated[SecretStr, WithJsonSchema({"type": "string"})] | None = None
    reserialized: Annotated[Secret[str], PlainSerializer(str)] | None = None
    creds: dict[str, str] = Field(default_factory=dict)
    pathed: SecretStr | None = Field(None, validation_alias=AliasPath("creds", "token"))


@pytest.mark.parametrize(
    "values",
    [
        {"group": {"token_x": PLAINTEXT}},
        {"tree": {"token": PLAINTEXT, "child": {"token": PLAINTEXT, "child": {"token": PLAINTEXT}}}},
        {"TOKEN": PLAINTEXT},
        {"generic": PLAINTEXT},
        {"generics": [PLAINTEXT]},
        {"login": {"password": PLAINTEXT}},
        {"login": {"PASSWORD": PLAINTEXT}},
        {"extras": {"token": PLAINTEXT}},
        {"undeclared": {"nested": [PLAINTEXT]}},
        {"group": json.dumps({"api_key": PLAINTEXT})},
        {"name": {"token": PLAINTEXT}},
        {"anything": {"token": PLAINTEXT}},
        {"encoded": json.dumps({"api_key": PLAINTEXT})},
        {"encoded_secret": json.dumps(PLAINTEXT)},
        {"either_dict": {"token_x": PLAINTEXT}},
        {"either_any": {"token_x": PLAINTEXT}},
        {"either_login": {"password": PLAINTEXT}},
        {"owners": {PLAINTEXT: "alice"}},
        {"generic": [PLAINTEXT]},
        {"api": PLAINTEXT},
        {"disguised": PLAINTEXT},
        {"reserialized": PLAINTEXT},
        {"creds": {"token": PLAINTEXT}},
        {"pair": ["a", 1, PLAINTEXT]},
    ],
)
def test_secret_in_unnamed_shape_is_masked(values: dict[str, Any]) -> None:
    assert PLAINTEXT not in json.dumps(mask_setting_values(ShapesConfig, values))


def test_alias_path_entry_is_masked() -> None:
    assert mask_setting_values(Pathed, {"creds": {"token": PLAINTEXT}}) == {"creds": {"token": MASK_SENTINEL}}


@pytest.mark.parametrize("key", ["pin", "PIN"])
def test_numeric_secret_is_masked(key: str) -> None:
    assert mask_setting_values(ShapesConfig, {key: 4821}) == {key: MASK_SENTINEL}


def test_declared_values_stay_readable() -> None:
    values = {
        "name": "porch",
        "count": 3,
        "ratio": "high",
        "names": ["a", "b"],
        "pair": ["a", 1],
        "labels": {"a": "b"},
        "extras": {"label": "hall"},
        "tree": {"child": None},
    }
    assert mask_setting_values(ShapesConfig, values) == values


def test_undeclared_flags_and_empties_stay_readable() -> None:
    values = {"flag": True, "nothing": None, "blank": ""}
    assert mask_setting_values(ShapesConfig, values) == values


def test_rejected_input_is_left_out_of_the_validation_error() -> None:
    class Strict(AppConfig):
        token: SecretStr

    with pytest.raises(ValidationError) as caught:
        Strict.model_validate({"TOKEN": PLAINTEXT})
    assert PLAINTEXT not in str(caught.value)


def test_alias_that_repeats_the_name_keeps_the_rest_of_the_table_readable() -> None:
    class Login(BaseModel):
        host: str = ""
        token: SecretStr

    class Repeated(AppConfig):
        login: Login = Field(alias="login")

    entry = {"login": {"host": "nas", "token": PLAINTEXT}}
    assert mask_setting_values(Repeated, entry) == {"login": {"host": "nas", "token": MASK_SENTINEL}}

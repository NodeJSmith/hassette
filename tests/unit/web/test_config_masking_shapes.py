"""Secrets written in shapes an app's schema doesn't name must not be served; other undeclared keys are shown."""

import dataclasses
import json
from collections import deque
from collections.abc import Sequence
from typing import Annotated, Any, Generic, Literal, NamedTuple, NewType, TypedDict

import pytest
import typing_extensions
from pydantic import (
    AliasChoices,
    AliasPath,
    BaseModel,
    ConfigDict,
    Field,
    GetCoreSchemaHandler,
    Json,
    PlainSerializer,
    RootModel,
    Secret,
    SecretStr,
    SkipValidation,
    ValidationError,
    WithJsonSchema,
)
from pydantic_core import CoreSchema
from typing_extensions import TypeVar

from hassette.app.app_config import AppConfig
from hassette.web.config_view import MASK_SENTINEL, mask_setting_values

PLAINTEXT = "plain-text-value"


def assert_hidden_by_type(config_cls: type[AppConfig], values: dict[str, Any]) -> None:
    """Assert ``PLAINTEXT`` is hidden, and not by the fallback that masks every value when masking by type fails."""
    masked = mask_setting_values(config_cls, {**values, "undeclared_host": "nas"})
    assert PLAINTEXT not in json.dumps(masked)
    assert masked["undeclared_host"] == "nas"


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


class Custom:
    @classmethod
    def __get_pydantic_core_schema__(cls, source: Any, handler: GetCoreSchemaHandler) -> Any:
        return handler(Any)


class Box[T](Custom):
    """A custom generic class, which only its type argument shows to hold a secret."""


@dataclasses.dataclass
class Login:
    password: Secret[str]


class Share(BaseModel):
    host: str = ""
    token: SecretStr


type AliasedSecret = SecretStr
NewSecret = NewType("NewSecret", SecretStr)


class Keyed(TypedDict):
    blob: SecretStr


class Pair(NamedTuple):
    name: str
    blob: SecretStr


@dataclasses.dataclass
class Unreadable:
    blob: str


Unreadable.__annotations__["blob"] = "DoesNotExist"


class Plain(BaseModel):
    token: str = ""


@dataclasses.dataclass
class Point:
    x: int


class ShapesConfig(AppConfig):
    wrapped: Box[Aliased] | None = None
    aliased: AliasedSecret | None = None
    newtype: NewSecret | None = None
    typed_dict: Keyed | None = None
    named: Pair | None = None
    unreadable: SkipValidation[Unreadable] | None = None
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
    either_str: str | SecretStr = ""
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
        {"undeclared": {"token": PLAINTEXT}},
        {"undeclared": [{"deeper": {"TOKEN": PLAINTEXT}}]},
        {"undeclared": {"password": PLAINTEXT}},
        {"undeclared": {"token_x": PLAINTEXT}},
        {"undeclared": {"creds": {"token": PLAINTEXT}}},
        {"extras": {"label": "hall", "api_key": PLAINTEXT}},
        {"GROUP": {"Api_Key": PLAINTEXT}},
        {"CREDS": {"token": PLAINTEXT}},
        {"group": json.dumps({"api_key": PLAINTEXT})},
        {"name": {"token": PLAINTEXT}},
        {"labels": {"Token": PLAINTEXT}},
        {"login": PLAINTEXT},
        {"wrapped": {"token": PLAINTEXT}},
        {"wrapped": PLAINTEXT},
        {"aliased": PLAINTEXT},
        {"newtype": PLAINTEXT},
        {"typed_dict": {"blob": PLAINTEXT}},
        {"named": ["a", PLAINTEXT]},
        {"unreadable": {"blob": PLAINTEXT}},
        {"anything": {"token": PLAINTEXT}},
        {"encoded": json.dumps({"api_key": PLAINTEXT})},
        {"encoded_secret": json.dumps(PLAINTEXT)},
        {"encoded": {"tokn": PLAINTEXT}},  # hidden only because everything under a Json marker is
        {"either_dict": {"token_x": PLAINTEXT}},
        {"either_any": {"token_x": PLAINTEXT}},
        {"either_login": {"password": PLAINTEXT}},
        {"owners": {PLAINTEXT: "alice"}},
        {"generic": [PLAINTEXT]},
        {"api": PLAINTEXT},
        {"either_str": PLAINTEXT},
        {"disguised": PLAINTEXT},
        {"reserialized": PLAINTEXT},
        {"creds": {"token": PLAINTEXT}},
    ],
)
def test_secret_in_unnamed_shape_is_masked(values: dict[str, Any]) -> None:
    assert_hidden_by_type(ShapesConfig, values)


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


@pytest.mark.parametrize(
    "values",
    [
        {"tokn": PLAINTEXT, "retries": 3},
        {"undeclared": {"nested": [PLAINTEXT, 7]}},
        {"extras": {"label": "hall", "caption": "porch"}},
        {"tree": {"tokn": PLAINTEXT}},
        {"NAME": "porch"},
    ],
)
def test_undeclared_values_stay_readable(values: dict[str, Any]) -> None:
    assert mask_setting_values(ShapesConfig, values) == values


def test_only_the_secret_named_key_is_masked_under_an_undeclared_key() -> None:
    entry = {"old_group": {"token": PLAINTEXT, "host": "nas"}}
    assert mask_setting_values(ShapesConfig, entry) == {"old_group": {"token": MASK_SENTINEL, "host": "nas"}}


class OpenConfig(AppConfig):
    token: SecretStr | None = None
    anything: Any = None
    custom: Custom | None = None
    point: Point | None = None
    plain: Plain | None = None
    plains: list[Plain] = Field(default_factory=list)
    either: Plain | dict[str, str] | None = None
    count: int = 0
    encoded: Json[Plain] | None = None
    host: str = Field("", validation_alias=AliasPath("server", "host"))


@pytest.mark.parametrize(
    "values",
    [
        {"anything": {"host": "nas", "ports": [1, 2]}},
        {"custom": {"host": "nas"}},
        {"point": {"x": 1}},
        {"point": "nas"},
        {"plain": {"token": "shown"}},
        {"plains": [{"token": "shown"}]},
        {"count": {"a": "b"}},
        {"count": "many"},
        {"encoded": '{"token": "shown"}'},
        {"server": {"host": "nas"}},
    ],
)
def test_declared_field_that_reaches_no_secret_is_shown(values: dict[str, Any]) -> None:
    assert mask_setting_values(OpenConfig, values) == values


@pytest.mark.parametrize("key", ["anything", "custom", "either", "server"])
def test_secret_named_key_under_a_shown_value_is_masked(key: str) -> None:
    entry = {key: {"token": PLAINTEXT, "other": "nas"}}
    assert mask_setting_values(OpenConfig, entry) == {key: {"token": MASK_SENTINEL, "other": "nas"}}


def test_rejected_input_is_left_out_of_the_validation_error() -> None:
    class Strict(AppConfig):
        token: SecretStr

    with pytest.raises(ValidationError) as caught:
        Strict.model_validate({"TOKEN": PLAINTEXT})
    assert PLAINTEXT not in str(caught.value)


def test_alias_that_repeats_the_name_keeps_the_rest_of_the_table_readable() -> None:
    class Repeated(AppConfig):
        login: Share = Field(alias="login")

    entry = {"login": {"host": "nas", "token": PLAINTEXT}}
    assert mask_setting_values(Repeated, entry) == {"login": {"host": "nas", "token": MASK_SENTINEL}}


class Holder(BaseModel):
    host: str = ""
    pw: SecretStr | None = Field(None, alias="password")


class SubSecret(SecretStr):
    pass


class AliasKeyed(TypedDict):
    pw: Annotated[SecretStr, Field(alias="password")]


class JsonKeyed(TypedDict):
    blob: Json[Holder]


class RootDict(RootModel[dict[str, SecretStr]]):
    pass


class RootList(RootModel[list[SecretStr]]):
    pass


class RootScalar(RootModel[SecretStr]):
    pass


class TypedExtras(BaseModel):
    model_config = ConfigDict(extra="allow")
    __pydantic_extra__: dict[str, SecretStr]


DefaultedT = TypeVar("DefaultedT", default=SecretStr)


class Defaulted(BaseModel, Generic[DefaultedT]):
    value: DefaultedT


@dataclasses.dataclass
class SetupOnly:
    token: dataclasses.InitVar[SecretStr]


@dataclasses.dataclass
class Holding[T]:
    held: T


class FilledDataclass(Holding[SecretStr]):
    pass


class Delegated:
    """A custom type pydantic validates as the container it subclasses."""

    @classmethod
    def __get_pydantic_core_schema__(cls, source: Any, handler: GetCoreSchemaHandler) -> CoreSchema:
        return handler(list[SecretStr])


class Tokens(Delegated, list[SecretStr]):
    pass


class MoreTokens(Tokens):
    pass


class BackportedDict(typing_extensions.TypedDict):
    password: SecretStr


class PostponedExtras(BaseModel):
    model_config = ConfigDict(extra="allow")

    __pydantic_extra__: "dict[str, int]"
    host: str = ""


class PostponedSecretExtras(BaseModel):
    model_config = ConfigDict(extra="allow")

    __pydantic_extra__: "dict[str, SecretStr]"


class Cat(BaseModel):
    kind: Literal["cat"]
    pw: SecretStr


class Dog(BaseModel):
    kind: Literal["dog"]


@pytest.mark.parametrize(
    ("annotation", "value"),
    [
        (AliasKeyed, {"password": PLAINTEXT}),
        (JsonKeyed, {"blob": json.dumps({"password": PLAINTEXT})}),
        # a misspelled key: hidden only because everything under a Json marker is
        (Json[Holder], {"passwrd": PLAINTEXT}),
        (Annotated[Holder, Json], {"passwrd": PLAINTEXT}),
        (Json[Holder] | None, {"passwrd": PLAINTEXT}),
        (list[Json[Holder]], [{"passwrd": PLAINTEXT}]),
        (RootDict, {"a": PLAINTEXT}),
        (RootList | list[int], [PLAINTEXT]),
        (RootScalar | int, PLAINTEXT),
        (TypedExtras, {"api": PLAINTEXT}),
        (Defaulted, {"value": PLAINTEXT}),
        (Defaulted[SubSecret], {"value": PLAINTEXT}),
        (NewSecret | int, PLAINTEXT),
        (Annotated[Cat | Dog, Field(discriminator="kind")], {"kind": "cat", "pw": PLAINTEXT}),
        (deque[SecretStr], [PLAINTEXT]),
        (dict[SecretStr, int], {PLAINTEXT: 1}),
        (tuple[str, SecretStr], ["a", "b", PLAINTEXT]),
        (list[Holder], [{"PASSWORD": PLAINTEXT}]),
        (dict[str, Holder] | None, {"a": {"Password": PLAINTEXT}}),
        (SetupOnly, {"token": PLAINTEXT}),
        (FilledDataclass, {"held": PLAINTEXT}),
        (BackportedDict, {"password": PLAINTEXT}),
        (Tokens, [PLAINTEXT]),
        (MoreTokens, [PLAINTEXT]),
        (PostponedSecretExtras, {"api": PLAINTEXT}),
    ],
)
def test_secret_reached_through_any_type_is_masked(annotation: Any, value: Any) -> None:
    class Config(AppConfig):
        f: annotation

    assert_hidden_by_type(Config, {"f": value})


def test_plain_models_in_containers_are_opened() -> None:
    class Config(AppConfig):
        hosts: Sequence[Holder] = ()
        named: dict[str, Holder] | None = None

    entry = {"hosts": [{"host": "nas", "password": "x"}], "named": {"a": {"host": "nas", "pw": "x"}}}
    assert mask_setting_values(Config, entry) == {
        "hosts": [{"host": "nas", "password": MASK_SENTINEL}],
        "named": {"a": {"host": "nas", "pw": MASK_SENTINEL}},
    }


def test_postponed_extras_that_hold_no_secret_are_shown() -> None:
    class Config(AppConfig):
        nested: PostponedExtras

    values = {"nested": {"host": "nas", "retries": 3}}
    assert mask_setting_values(Config, values) == values


def test_typed_extras_on_the_config_itself_mask_undeclared_keys() -> None:
    class Config(AppConfig):
        __pydantic_extra__: dict[str, SecretStr]
        host: str = ""

    assert mask_setting_values(Config, {"api": PLAINTEXT, "host": "nas"}) == {"api": MASK_SENTINEL, "host": "nas"}


class Left(BaseModel):
    child: "Left | Right | None" = None
    token: SecretStr | None = None


class Right(BaseModel):
    child: "Left | Right | None" = None


@pytest.mark.timeout(5)
def test_deeply_nested_recursive_union_is_masked_quickly() -> None:
    value: dict[str, Any] = {"token": PLAINTEXT}
    for _ in range(30):
        value = {"child": value}

    class Config(AppConfig):
        root: Left | None = None

    assert_hidden_by_type(Config, {"root": value})


type Recursive = dict[str, Recursive] | str


def test_recursive_type_alias_does_not_mask_other_fields() -> None:
    class Config(AppConfig):
        tree: Recursive = "leaf"
        host: str = ""

    values = {"tree": {"a": {"b": "c"}}, "host": "nas"}
    assert mask_setting_values(Config, values) == values

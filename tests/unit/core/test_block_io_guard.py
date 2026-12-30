"""Unit tests for BlockingIOBehavior, HassetteBlockingIOWarning, BlockingIODetectionConfig,
resolve_blocking_io_behavior, and the attribution helpers shared by both detection tiers.

Covers:
    - per-app value wins over global; global wins over hardcoded default; default is WARN
    - per-app blocking_io_behavior overrides global; 'ignore' resolves to IGNORE
"""

import pickle
import types
import warnings
from enum import StrEnum
from pathlib import Path

import pytest

from hassette.app.app_config import AppConfig
from hassette.config.models import BlockingIODetectionConfig
from hassette.core.block_io_guard import (
    DEFAULT_BLOCKING_IO_BEHAVIOR,
    format_attribution_label,
    resolve_blocking_io_behavior,
    resolve_owner,
)
from hassette.exceptions import HassetteBlockingIOWarning
from hassette.testing import make_test_config
from hassette.types.enums import BlockingIOBehavior


def test_blocking_io_behavior_has_all_members() -> None:
    """BlockingIOBehavior has exactly the IGNORE, WARN, ERROR members."""
    assert {m.name for m in BlockingIOBehavior} == {"IGNORE", "WARN", "ERROR"}
    assert {m.value for m in BlockingIOBehavior} == {"ignore", "warn", "error"}


def test_blocking_io_behavior_is_str_enum() -> None:
    """BlockingIOBehavior is a StrEnum with lowercased auto() values."""
    assert issubclass(BlockingIOBehavior, StrEnum)
    assert BlockingIOBehavior.WARN == "warn"
    assert BlockingIOBehavior.IGNORE == "ignore"
    assert BlockingIOBehavior.ERROR == "error"


def test_blocking_io_behavior_parse_ignore() -> None:
    """BlockingIOBehavior('ignore') parses to IGNORE."""
    assert BlockingIOBehavior("ignore") is BlockingIOBehavior.IGNORE


def test_blocking_io_behavior_parse_warn() -> None:
    """BlockingIOBehavior('warn') parses to WARN."""
    assert BlockingIOBehavior("warn") is BlockingIOBehavior.WARN


def test_blocking_io_behavior_parse_error() -> None:
    """BlockingIOBehavior('error') parses to ERROR."""
    assert BlockingIOBehavior("error") is BlockingIOBehavior.ERROR


def test_blocking_io_warning_is_runtime_warning() -> None:
    """HassetteBlockingIOWarning is a subclass of RuntimeWarning."""
    assert issubclass(HassetteBlockingIOWarning, RuntimeWarning)


def test_blocking_io_warning_integrates_with_filterwarnings() -> None:
    """HassetteBlockingIOWarning escalates to exception under filterwarnings('error')."""
    with warnings.catch_warnings():
        warnings.filterwarnings("error", category=HassetteBlockingIOWarning)
        with pytest.raises(HassetteBlockingIOWarning):
            warnings.warn("blocking io test", HassetteBlockingIOWarning, stacklevel=1)


def test_default_blocking_io_behavior_is_warn() -> None:
    """DEFAULT_BLOCKING_IO_BEHAVIOR is WARN."""
    assert DEFAULT_BLOCKING_IO_BEHAVIOR is BlockingIOBehavior.WARN


def make_resolve_owner(
    global_behavior: BlockingIOBehavior | str | None,
    per_app_behavior: BlockingIOBehavior | None = None,
) -> object:
    """Build a MockOwner wired to a global `blocking_io.behavior` and an optional per-app
    override — the shared setup every resolve_blocking_io_behavior precedence test needs.
    """
    cfg = types.SimpleNamespace(blocking_io=types.SimpleNamespace(behavior=global_behavior))
    mock_hassette = types.SimpleNamespace(config=cfg)

    class MockOwner:
        app_config = types.SimpleNamespace(blocking_io_behavior=per_app_behavior)
        hassette = mock_hassette

    return MockOwner()


def test_resolve_default_when_both_none() -> None:
    """With no per-app and no global config set, resolve returns WARN."""
    result = resolve_blocking_io_behavior(make_resolve_owner(None))
    assert result is BlockingIOBehavior.WARN


def test_resolve_per_app_wins_over_global() -> None:
    """Per-app blocking_io_behavior overrides global config."""
    result = resolve_blocking_io_behavior(make_resolve_owner(BlockingIOBehavior.WARN, BlockingIOBehavior.IGNORE))
    assert result is BlockingIOBehavior.IGNORE  # per-app wins


def test_resolve_global_wins_when_per_app_none() -> None:
    """Global blocking_io.behavior is used when per-app is None."""
    result = resolve_blocking_io_behavior(make_resolve_owner(BlockingIOBehavior.ERROR))
    assert result is BlockingIOBehavior.ERROR  # global wins when per-app is None


def test_resolve_per_app_ignore_suppresses_global_error() -> None:
    """Per-app IGNORE overrides a global ERROR setting."""
    result = resolve_blocking_io_behavior(make_resolve_owner(BlockingIOBehavior.ERROR, BlockingIOBehavior.IGNORE))
    assert result is BlockingIOBehavior.IGNORE


def test_resolve_string_values_coerce() -> None:
    """String enum values coerce correctly during resolution."""
    result = resolve_blocking_io_behavior(make_resolve_owner("error"))
    assert result is BlockingIOBehavior.ERROR


def test_resolve_missing_app_config_falls_back_to_default() -> None:
    """Missing app_config attribute falls back to hardcoded WARN default."""

    class MockOwner:
        pass  # no app_config, no hassette

    result = resolve_blocking_io_behavior(MockOwner())
    assert result is BlockingIOBehavior.WARN


def test_resolve_none_owner_falls_back_to_default() -> None:
    """None owner falls back to hardcoded WARN default without raising."""
    result = resolve_blocking_io_behavior(None)
    assert result is BlockingIOBehavior.WARN


def test_app_config_has_blocking_io_behavior_field() -> None:
    """AppConfig has blocking_io_behavior field defaulting to None."""
    config = AppConfig()
    assert hasattr(config, "blocking_io_behavior")
    assert config.blocking_io_behavior is None


def test_app_config_blocking_io_behavior_accepts_enum() -> None:
    """AppConfig blocking_io_behavior accepts BlockingIOBehavior values."""
    config = AppConfig(blocking_io_behavior=BlockingIOBehavior.IGNORE)
    assert config.blocking_io_behavior is BlockingIOBehavior.IGNORE


def test_app_config_blocking_io_behavior_accepts_string() -> None:
    """AppConfig blocking_io_behavior coerces string values to enum."""
    config = AppConfig(blocking_io_behavior="error")  # pyright: ignore[reportArgumentType]
    assert config.blocking_io_behavior is BlockingIOBehavior.ERROR


def test_app_config_blocking_io_behavior_ignore_resolves(tmp_path: Path) -> None:
    """Setting blocking_io_behavior='ignore' on AppConfig resolves to IGNORE."""
    app_config = AppConfig(blocking_io_behavior=BlockingIOBehavior.IGNORE)
    mock_hassette = types.SimpleNamespace(config=make_test_config(data_dir=tmp_path))

    class MockOwner:
        pass

    owner = MockOwner()
    owner.app_config = app_config  # pyright: ignore[reportAttributeAccessIssue]
    owner.hassette = mock_hassette  # pyright: ignore[reportAttributeAccessIssue]

    result = resolve_blocking_io_behavior(owner)
    assert result is BlockingIOBehavior.IGNORE


def test_hassette_config_has_blocking_io_field(tmp_path: Path) -> None:
    """HassetteConfig has blocking_io field with a BlockingIODetectionConfig default."""
    config = make_test_config(data_dir=tmp_path)
    assert hasattr(config, "blocking_io")
    assert isinstance(config.blocking_io, BlockingIODetectionConfig)


def test_blocking_io_detection_config_defaults() -> None:
    """BlockingIODetectionConfig has correct defaults."""
    cfg = BlockingIODetectionConfig()
    assert cfg.behavior is None
    assert cfg.watchdog_enabled is True
    assert cfg.lag_threshold_seconds == pytest.approx(0.1)
    assert cfg.capture_stack_on_block is True
    assert cfg.deep_detection_enabled is None
    assert cfg.allow_deep_detection_in_prod is False


def test_blocking_io_detection_config_accepts_behavior_enum() -> None:
    """BlockingIODetectionConfig.behavior accepts BlockingIOBehavior values."""
    cfg = BlockingIODetectionConfig(behavior=BlockingIOBehavior.WARN)
    assert cfg.behavior is BlockingIOBehavior.WARN


def test_blocking_io_detection_config_accepts_behavior_string() -> None:
    """BlockingIODetectionConfig.behavior coerces string values to enum."""
    cfg = BlockingIODetectionConfig(behavior="ignore")  # pyright: ignore[reportArgumentType]
    assert cfg.behavior is BlockingIOBehavior.IGNORE


def test_resolve_uses_global_blocking_io_config(tmp_path: Path) -> None:
    """resolve_blocking_io_behavior reads global HassetteConfig.blocking_io.behavior."""
    config = make_test_config(data_dir=tmp_path)
    config.blocking_io.behavior = BlockingIOBehavior.ERROR
    mock_hassette = types.SimpleNamespace(config=config)

    class MockOwner:
        app_config = types.SimpleNamespace(blocking_io_behavior=None)
        hassette = mock_hassette

    result = resolve_blocking_io_behavior(MockOwner())
    assert result is BlockingIOBehavior.ERROR


def make_owner_hassette(apps: dict[tuple[str, str], object]) -> types.SimpleNamespace:
    """Build a hassette stand-in whose ``app_handler.get(key, instance_name=...)`` looks up ``apps``.

    A ``None`` name returns the first instance of ``key``, as ``AppHandler.get`` does.
    """

    def get(app_key: str, instance_name: str | None = None) -> object | None:
        if instance_name is None:
            return next((app for (key, _), app in apps.items() if key == app_key), None)
        return apps.get((app_key, instance_name))

    return types.SimpleNamespace(app_handler=types.SimpleNamespace(get=get))


def test_resolve_owner_none_app_key_returns_hassette() -> None:
    """An unattributed (displaced/framework) call resolves to hassette, never an app."""
    hassette = make_owner_hassette({("lights", "kitchen"): object()})
    assert resolve_owner(hassette, None, "kitchen") is hassette  # pyright: ignore[reportArgumentType]


def test_resolve_owner_returns_app_instance() -> None:
    """An attributed call resolves to the instance of that name."""
    app = object()
    hassette = make_owner_hassette({("lights", "kitchen"): app, ("lights", "porch"): object()})
    assert resolve_owner(hassette, "lights", "kitchen") is app  # pyright: ignore[reportArgumentType]


def test_resolve_owner_without_a_name_returns_the_first_instance() -> None:
    """An attributed call with no instance name resolves to the app's first instance."""
    app = object()
    hassette = make_owner_hassette({("lights", "kitchen"): app, ("lights", "porch"): object()})
    assert resolve_owner(hassette, "lights", None) is app  # pyright: ignore[reportArgumentType]


def test_resolve_owner_unknown_app_falls_back_to_hassette() -> None:
    """An app_key with no live instance falls back to hassette."""
    hassette = make_owner_hassette({})
    assert resolve_owner(hassette, "gone", "kitchen") is hassette  # pyright: ignore[reportArgumentType]


def test_resolve_owner_lookup_error_falls_back_to_hassette() -> None:
    """A failing app_handler lookup falls back to hassette instead of propagating."""

    def boom(*_args: object) -> object:
        raise RuntimeError("app handler not ready")

    hassette = types.SimpleNamespace(app_handler=types.SimpleNamespace(get=boom))
    assert resolve_owner(hassette, "lights", "kitchen") is hassette  # pyright: ignore[reportArgumentType]


def test_format_attribution_label_attributed() -> None:
    """An attributed event names the app, instance, and execution."""
    label = format_attribution_label("lights", "kitchen", "exec-1")
    assert label == "app: lights (kitchen), execution: exec-1"


def test_format_attribution_label_unattributed() -> None:
    """An unattributed event uses the <framework> and <unattributed> placeholders."""
    assert format_attribution_label(None, None, None) == "app: <framework>, execution: <unattributed>"


def test_warning_keeps_its_stack_apart_and_prints_both() -> None:
    """Hassette's log pipeline reads ``summary`` and ``stack``; everyone else reads ``str()``, which has both."""
    warning = HassetteBlockingIOWarning("stalled", stack="stack:\n  File x")

    assert (warning.summary, warning.stack) == ("stalled", "stack:\n  File x")
    assert str(warning) == "stalled\nstack:\n  File x"


def test_warning_survives_pickling_with_its_stack() -> None:
    """pytest-xdist and multiprocessing pickle warnings."""
    copied = pickle.loads(pickle.dumps(HassetteBlockingIOWarning("stalled", stack="s")))  # noqa: S301 - our own bytes

    assert (copied.summary, copied.stack) == ("stalled", "s")


def test_warning_can_be_rebuilt_from_its_args() -> None:
    """pytest-xdist sends a warning's ``args`` to the controller and calls the class with them."""
    rebuilt = HassetteBlockingIOWarning(*HassetteBlockingIOWarning("stalled", stack="s").args)

    assert (rebuilt.summary, rebuilt.stack) == ("stalled", "s")


def test_warning_without_a_stack_prints_its_message_alone() -> None:
    warning = HassetteBlockingIOWarning("stalled")

    assert (str(warning), warning.stack) == ("stalled", None)

"""How ``clean_app`` normalizes one raw ``[hassette.apps]`` entry."""

from pathlib import Path
from typing import Any

from hassette.config.app_entries import clean_app


def raw_entry(**fields: Any) -> Any:
    return {"filename": "my_app.py", "class_name": "MyApp", **fields}


def test_minimal_entry_gets_every_default(tmp_path: Path) -> None:
    assert clean_app("my_app", raw_entry(), tmp_path) == {
        "app_key": "my_app",
        "filename": "my_app.py",
        "class_name": "MyApp",
        "app_dir": tmp_path,
        "enabled": True,
        "autostart": True,
        "config": [],
        "full_path": (tmp_path / "my_app.py").resolve(),
        "store_key": "",
        "store_shared": False,
    }


def test_filename_without_an_extension_gets_py(tmp_path: Path) -> None:
    cleaned = clean_app("my_app", raw_entry(filename="nested/my_app"), tmp_path)

    assert cleaned["filename"] == "nested/my_app.py"
    assert cleaned["full_path"] == (tmp_path / "nested" / "my_app.py").resolve()


def test_entry_app_dir_wins_over_the_default(tmp_path: Path) -> None:
    other = tmp_path / "other"

    cleaned = clean_app("my_app", raw_entry(app_dir=str(other)), tmp_path)

    assert cleaned["app_dir"] == other
    assert cleaned["full_path"] == (other / "my_app.py").resolve()


def test_single_config_is_wrapped_in_a_list(tmp_path: Path) -> None:
    assert clean_app("my_app", raw_entry(config={"a": 1}), tmp_path).get("config") == [{"a": 1}]
    assert clean_app("my_app", raw_entry(config=[{"a": 1}, {"a": 2}]), tmp_path).get("config") == [{"a": 1}, {"a": 2}]


def test_empty_display_name_is_dropped_but_empty_description_is_kept(tmp_path: Path) -> None:
    cleaned = clean_app("my_app", raw_entry(display_name="", description=""), tmp_path)

    assert "display_name" not in cleaned
    assert cleaned.get("description") == ""

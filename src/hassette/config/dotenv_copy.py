"""The ``.env`` values Hassette copied into ``os.environ`` at startup, for libraries that read them there.

The copy is made once and never updated. An app's config has to tell a copied value from one the environment really
holds: real ones outrank the ``.env`` files, and a copy would hide every later edit to its file.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

COPIED: dict[str, str] = {}
"""Each variable copied so far with the value it was given. Process-wide, like ``os.environ``."""


def copy_env_file(path: Path) -> None:
    """Set the variables of a ``.env`` file in ``os.environ``, except those already set."""
    before = set(os.environ)
    load_dotenv(path)
    COPIED.update({name: os.environ[name] for name in os.environ.keys() - before})


def environ_without_copies() -> dict[str, str]:
    """``os.environ`` without the values that are only there because Hassette copied a ``.env`` file.

    A variable set to something else since then is a real one, and is kept.
    """
    return {name: value for name, value in os.environ.items() if COPIED.get(name) != value}

"""Where an app's store file lives under ``data_dir``: ``data_dir / store_key / STORE_DIR_NAME / STORE_DB_FILENAME``.

``App`` builds the path from these, and the add-on's backup snapshots (``hassette.core.owned_state_snapshot``) find
every store file by them.
"""

from pathlib import Path

STORE_DIR_NAME = "store"
"""The directory under ``data_dir / store_key`` that holds an app's store file."""

STORE_DB_FILENAME = "store.db"
"""An app's store file name, inside ``STORE_DIR_NAME``."""


def store_path(data_dir: Path, store_key: str) -> Path:
    """Return the store file for *store_key* under *data_dir*."""
    return data_dir / store_key / STORE_DIR_NAME / STORE_DB_FILENAME

"""Where an app's cache file lives under ``data_dir``: ``data_dir / cache_key / CACHE_DIR_NAME / CACHE_DB_FILENAME``.

``App`` builds the path from these, and the add-on's backup snapshots (``hassette.core.database_snapshot``) find
every cache file by them.
"""

CACHE_DIR_NAME = "cache"
"""The directory under ``data_dir / cache_key`` that holds an app's cache file."""

CACHE_DB_FILENAME = "cache.db"
"""An app's cache file name, inside ``CACHE_DIR_NAME``."""

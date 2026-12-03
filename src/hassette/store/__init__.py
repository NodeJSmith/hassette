"""Durable per-app key-value stores backed by SQLite, with values stored as JSON.

The store is App-only -- framework Resources do not have a ``.store`` accessor. Both classes here are plain objects
with explicit lifecycle management; neither is a ``Resource`` subclass.
"""

from hassette.store.sync import SyncStore
from hassette.store.wrapper import AsyncStore

__all__ = ["AsyncStore", "SyncStore"]

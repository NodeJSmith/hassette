from pathlib import Path

from hassette.store import AsyncStore


async def remember_last_run(store: AsyncStore, now_iso: str) -> None:
    """Works with an app's store or a standalone AsyncStore."""
    await store.set("last_run", now_iso)


# --8<-- [start:standalone]
async def test_remember_last_run(tmp_path: Path) -> None:
    store = AsyncStore(tmp_path / "store.db")
    await store.initialize()
    stamp = "2026-01-01T07:00:00-06:00[America/Chicago]"
    try:
        await remember_last_run(store, stamp)
        assert await store.get("last_run") == stamp
    finally:
        await store.close()
# --8<-- [end:standalone]

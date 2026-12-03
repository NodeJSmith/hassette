from pathlib import Path

from hassette.store import AsyncStore


async def remember_last_run(store: AsyncStore, now_iso: str) -> None:
    """Helper code typed against AsyncStore works with an app's store or a standalone one."""
    await store.set("last_run", now_iso)


# --8<-- [start:standalone]
async def test_remember_last_run(tmp_path: Path) -> None:
    store = AsyncStore(tmp_path / "store.db")
    await store.initialize()
    try:
        await remember_last_run(store, "2026-01-01T07:00:00-06:00[America/Chicago]")
        assert await store.get("last_run") == "2026-01-01T07:00:00-06:00[America/Chicago]"
    finally:
        await store.close()
# --8<-- [end:standalone]

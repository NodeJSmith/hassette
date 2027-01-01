"""The password gate's one-hash-at-a-time rule (src/hassette/web/auth/passwords.py)."""

import asyncio
import threading

import pytest

from hassette.web.auth.passwords import PasswordGate


class SlowHasher:
    """Counts the hashes running at once, holding each until released."""

    def __init__(self) -> None:
        self.started = threading.Semaphore(0)
        self.release = threading.Event()
        self.running = 0
        self.most_running = 0

    def hash(self, password: str) -> str:
        self.running += 1
        self.most_running = max(self.most_running, self.running)
        self.started.release()
        assert self.release.wait(timeout=5)
        self.running -= 1
        return f"hash of {password}"


async def test_a_cancelled_hash_still_keeps_the_next_one_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cancelling the caller can't stop the thread, and each hash uses 64 MiB."""
    gate = PasswordGate()
    hasher = SlowHasher()
    monkeypatch.setattr(gate, "hasher", hasher)
    first = asyncio.create_task(gate.hash("first"))
    assert await asyncio.to_thread(hasher.started.acquire, timeout=5)

    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert gate.lock.locked()

    second = asyncio.create_task(gate.hash("second"))
    hasher.release.set()

    assert await asyncio.wait_for(second, timeout=5) == "hash of second"
    assert hasher.most_running == 1

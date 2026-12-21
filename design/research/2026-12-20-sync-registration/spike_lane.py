# ruff: noqa  -- throwaway research spike kept as evidence for the 2026-12-20 brief; not maintained code
"""Throwaway spike for #4909: a registration lane on WriteQueue that never drops and doesn't starve submit().

Property under test (direction (b) of the #4909 brief):
  P1 no registration-lifecycle write (register / cancel / re-register) is ever dropped, even while the bounded
     queue is full and submit() callers are waiting (the two conditions where enqueue() drops today);
  P2 a listener's registration row is written before any execution record for it that was enqueued later;
  P3 register/cancel/re-register writes for one key land in call order (the #4804 shape);
  P4 a concurrent submit() (heartbeat-like) still starts within its timeout during a startup burst + log storm;
  P5 close() drains the lane as well as the queue; force_close() closes lane coroutines without running them.

Uses the real hassette WriteQueue class with a fake owner; writes are simulated with asyncio.sleep.
Run: uv run python <this file>   (from the hassette worktree)
"""

import asyncio
import collections
import logging
import sys
import time
from types import SimpleNamespace
from typing import Any

from hassette.core.database_write_queue import WriteQueue, report_worker_exit
from hassette.resources.lifecycle import create_lifecycle_task

WAKE = SimpleNamespace(
    close=lambda: None
)  # placeholder coroutine slot: tells a worker blocked in get() to look at the lane


class LaneWriteQueue(WriteQueue):
    """WriteQueue plus an unbounded FIFO lane for registration-lifecycle writes, served before the bounded queue."""

    def __init__(self, owner, label):
        super().__init__(owner, label)
        self.lane: collections.deque = collections.deque()

    def start(self, maxsize: int) -> None:
        queue: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        self.queue = queue
        self.worker = create_lifecycle_task(lane_worker(self, queue), name="write_worker:spike")
        self.worker.add_done_callback(lambda t: report_worker_exit(self, t))

    def enqueue_registration(self, coro) -> None:
        """Synchronous, never drops. Lane is bounded only by the number of live registrations being churned."""
        if self.queue is None:
            coro.close()
            raise RuntimeError("queue unavailable")
        self.lane.append(coro)
        # A worker blocked in queue.get() only wakes for a queue item. If the queue is empty the worker may be
        # parked there, and an empty queue always has room for the marker. If it isn't empty the worker is busy
        # and checks the lane before its next get.
        if self.queue.empty():
            self.queue.put_nowait((WAKE, None))

    def enqueue_overfill(self, coro) -> None:
        """Variant 2: same FIFO as every other write, allowed past maxsize, never dropped (private asyncio.Queue API,
        spike only -- production would own a small deque-based queue).
        """
        q = self.queue
        q._put((coro, None))
        q._unfinished_tasks += 1
        q._finished.clear()
        q._wakeup_next(q._getters)

    async def close(self, timeout: float) -> None:
        # Spike: wait for the lane to empty too, then defer to the real close (which drains the queue).
        async with asyncio.timeout(timeout):
            while self.lane:
                await asyncio.sleep(0.001)
        await super().close(timeout)

    def force_close(self) -> None:
        super().force_close()
        while self.lane:
            self.lane.popleft().close()


async def lane_worker(wq: LaneWriteQueue, queue: asyncio.Queue) -> None:
    while True:
        while wq.lane:  # lane first, all of it: registrations are cheap upserts, bounded by live registrations
            coro = wq.lane.popleft()
            try:
                await coro
                wq.progress_count += 1
            except Exception as exc:
                wq.owner.hassette.report_failure(wq.owner, exc, note="registration write")
        coro, future = await queue.get()
        try:
            if coro is WAKE:
                continue
            if future is not None and future.cancelled():
                coro.close()
                continue
            wq.executing_future = future
            try:
                result = await coro
                wq.progress_count += 1
                if future is not None and not future.done():
                    future.set_result(result)
            except Exception as exc:
                if future is not None and not future.done():
                    future.set_exception(exc)
        finally:
            wq.executing_future = None
            queue.task_done()


# ---------------------------------------------------------------------------------------------------------- harness


class Counters:
    def __init__(self):
        self.c = collections.Counter()

    def increment(self, key):
        self.c[str(key)] += 1


def make_owner(submit_timeout: float):
    log = logging.getLogger("spike")
    log.addHandler(logging.NullHandler())
    log.propagate = False
    failures = []
    hassette = SimpleNamespace(
        pipeline_counters=Counters(),
        report_failure=lambda owner, exc, note: failures.append((note, exc)),
        config=SimpleNamespace(database=SimpleNamespace(write_submit_timeout_seconds=submit_timeout)),
    )
    return SimpleNamespace(logger=log, unique_name="spike", hassette=hassette), failures


WRITE_LATENCY = 0  # one loop tick per simulated write; throughput ratio, not wall time, is what matters


class Db:
    """Records the order writes land in."""

    def __init__(self):
        self.rows: dict[int, str] = {}  # listener id -> "live" | "removed"
        self.log: list[tuple] = []
        self.orphan_executions = 0

    async def write_registration(self, lid: int, kind: str):
        await asyncio.sleep(WRITE_LATENCY)
        self.rows[lid] = "removed" if kind == "cancel" else "live"
        self.log.append((kind, lid))

    async def write_execution(self, lid: int):
        await asyncio.sleep(WRITE_LATENCY)
        if lid not in self.rows:
            self.orphan_executions += 1  # the CHECK/FK violation (a) would hit
        self.log.append(("exec", lid))

    async def write_log(self):
        await asyncio.sleep(WRITE_LATENCY)


async def scenario(variant: str, n_listeners: int, maxsize: int, submit_timeout: float) -> dict[str, Any]:
    owner, failures = make_owner(submit_timeout)
    wq = LaneWriteQueue(owner, "Spike")
    wq.start(maxsize)
    db = Db()
    stop = asyncio.Event()
    register = {"lane": wq.enqueue_registration, "overfill": wq.enqueue_overfill}.get(variant)

    async def log_storm():  # keeps the bounded queue saturated, like a startup log burst
        while not stop.is_set():
            for _ in range(200):
                wq.enqueue(db.write_log())
            await asyncio.sleep(0)

    heartbeat_waits: list[float] = []
    heartbeat_timeouts = 0

    async def heartbeat():
        nonlocal heartbeat_timeouts
        while not stop.is_set():
            t0 = time.perf_counter()
            try:
                await wq.submit(db.write_log())
                heartbeat_waits.append(time.perf_counter() - t0)
            except TimeoutError:
                heartbeat_timeouts += 1
            await asyncio.sleep(0.01)

    storm = asyncio.create_task(log_storm())
    hb = [asyncio.create_task(heartbeat()) for _ in range(3)]  # several waiting submitters → enqueue() yields
    await asyncio.sleep(0.05)

    # Startup burst: register every listener synchronously, then immediately fire an execution for each
    # (immediate=True) and churn a third of them through cancel + re-register (the replace path).
    exec_dropped = 0

    async def today(coro):  # baseline: registration is an awaited submit(), as on main
        try:
            await wq.submit(coro)
        except TimeoutError:
            reg_timeouts.append(1)

    reg_timeouts: list[int] = []
    for lid in range(n_listeners):
        if variant == "today":
            await today(db.write_registration(lid, "register"))
        else:
            register(db.write_registration(lid, "register"))
        if not wq.enqueue(db.write_execution(lid)):
            exec_dropped += 1  # executions stay droppable telemetry; that's today's contract
        if lid % 3 == 0:
            if variant == "today":
                await today(db.write_registration(lid, "cancel"))
                await today(db.write_registration(lid, "register"))
            else:
                register(db.write_registration(lid, "cancel"))
                register(db.write_registration(lid, "register"))
        if lid % 50 == 0:
            await asyncio.sleep(0)  # apps register across loop iterations

    expected_regs = n_listeners + 2 * len(range(0, n_listeners, 3))
    t_burst = time.perf_counter()
    async with asyncio.timeout(300):
        while sum(1 for e in db.log if e[0] != "exec") < expected_regs:  # storm + heartbeats keep running meanwhile
            await asyncio.sleep(0.05)
    drain_s = time.perf_counter() - t_burst
    stop.set()
    await asyncio.gather(storm, *hb)
    await wq.close(timeout=60)

    # P1: every registration landed
    regs = [e for e in db.log if e[0] in ("register", "cancel")]
    # P2: registration before execution, per listener
    first_reg: dict[int, int] = {}
    p2_violations = 0
    for i, (kind, lid) in enumerate(db.log):
        if kind == "register":
            first_reg.setdefault(lid, i)
        elif kind == "exec" and (lid not in first_reg or first_reg[lid] > i):
            p2_violations += 1
    # P3: per-key order of lifecycle writes
    per_key = collections.defaultdict(list)
    for kind, lid in regs:
        per_key[lid].append(kind)
    p3_violations = sum(
        1
        for lid, seq in per_key.items()
        if seq != (["register", "cancel", "register"] if lid % 3 == 0 else ["register"])
    )
    final_live = sum(1 for v in db.rows.values() if v == "live")

    return {
        "variant": variant,
        "listeners": n_listeners,
        "burst drain (s)": round(drain_s, 2),
        "maxsize": maxsize,
        "P1 registration writes landed / expected": f"{len(regs)} / {expected_regs}",
        "P1 final live rows": f"{final_live} / {n_listeners}",
        "P2 exec-before-registration": p2_violations,
        "orphan executions": db.orphan_executions,
        "P3 per-key order violations": p3_violations,
        "P4 heartbeat timeouts": heartbeat_timeouts,
        "P4 heartbeat max wait (s)": round(max(heartbeat_waits, default=0), 4),
        "executions dropped (allowed, telemetry)": exec_dropped,
        "log writes yielded/dropped": dict(owner.hassette.pipeline_counters.c),
        "failures": len(failures),
        "registration submit timeouts (today only)": len(reg_timeouts),
        "ok": len(regs) == expected_regs
        and final_live == n_listeners
        and not p2_violations
        and not p3_violations
        and not failures,
    }


async def force_close_check() -> bool:
    owner, _ = make_owner(1.0)
    wq = LaneWriteQueue(owner, "Spike")
    wq.start(10)
    ran = []

    async def slow():
        await asyncio.sleep(10)

    async def mark():
        ran.append(1)

    wq.enqueue(slow())
    await asyncio.sleep(0)  # worker picks up the slow job
    for _ in range(5):
        wq.enqueue_registration(mark())
    wq.force_close()
    await asyncio.sleep(0.01)
    return not ran and not wq.lane


async def main():
    if sys.argv[1] == "force_close":
        print({"P5 force_close closes lane without running": await force_close_check()})
        return
    variant, n, maxsize = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    try:
        async with asyncio.timeout(150):
            r = await scenario(variant, n, maxsize, submit_timeout=2.0)
    except TimeoutError:
        print(
            {
                "variant": variant,
                "listeners": n,
                "maxsize": maxsize,
                "result": "registrations did not all land within 150s",
            }
        )
        return
    print({k: v for k, v in r.items() if not k.startswith("log writes")})


asyncio.run(main())

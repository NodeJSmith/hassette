# pyright: reportAttributeAccessIssue=false, reportArgumentType=false, reportUnusedVariable=false
# A throwaway research probe that pokes asyncio internals on purpose; not held to the codebase's typing.
# ruff: noqa  -- throwaway probe kept as evidence; it swallows exceptions on purpose
"""Cost of a Task subclass: create+run+await 50k trivial tasks, best of 5 (seconds per 50k)."""

import asyncio
import sys
import time

N = 50_000


class Sub(asyncio.Task):  # exception/result overrides only
    retrieved = False

    def exception(self):
        self.retrieved = True
        return super().exception()

    def result(self):
        self.retrieved = True
        return super().result()


class SubAw(Sub):  # + __await__ override (needed to see plain `await task`)
    def __await__(self):
        try:
            return (yield from super().__await__())
        finally:
            self.retrieved = True


class SubAwDel(SubAw):  # + __del__
    def __del__(self):
        base = getattr(asyncio.Task, "__del__", None)
        if base:
            base(self)


def fac(cls):
    def f(loop, coro, **kw):
        name = kw.pop("name", None)
        t = cls(coro, loop=loop, **kw)
        if name:
            t.set_name(name)
        return t

    return f


async def noop():
    pass


async def bench():
    loop = asyncio.get_running_loop()
    ts = [loop.create_task(noop()) for _ in range(N)]
    await asyncio.sleep(0)
    for t in ts:
        await t


for label, f in [
    ("default C Task", None),
    ("factory -> C Task", fac(asyncio.Task)),
    ("Sub (exc/result)", fac(Sub)),
    ("SubAw (+__await__)", fac(SubAw)),
    ("SubAwDel (+__del__)", fac(SubAwDel)),
    ("_PyTask (pure Python)", fac(asyncio.tasks._PyTask)),
]:
    best = 1e9
    for _ in range(5):
        loop = asyncio.new_event_loop()
        if f:
            loop.set_task_factory(f)
        t0 = time.perf_counter()
        loop.run_until_complete(bench())
        best = min(best, time.perf_counter() - t0)
        loop.close()
    print(
        f"py{sys.version_info[0]}.{sys.version_info[1]} {label:24s} {best * 1000:8.1f} ms / {N} tasks  ({best / N * 1e6:.2f} us/task)"
    )

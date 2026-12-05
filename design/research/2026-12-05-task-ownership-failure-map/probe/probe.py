# pyright: reportAttributeAccessIssue=false, reportArgumentType=false, reportUnusedVariable=false
# A throwaway research probe that pokes asyncio internals on purpose; not held to the codebase's typing.
# ruff: noqa  -- throwaway probe kept as evidence; it swallows exceptions on purpose
"""Probe: can a task-tracking done callback tell 'exception retrieved' from 'nobody retrieved'?

Usage: python -I probe.py OUT.json [cand,...] [scenario,...]
Each (candidate, scenario) runs in a fresh loop with a task factory that registers every task
(mirrors hassette make_task_factory + TaskBucket.add: strong set, discard callback, then _done).
"""

import asyncio
import gc
import json
import os
import sys
import weakref

try:
    import anyio
except ImportError:
    anyio = None

PY = "%d.%d" % sys.version_info[:2]
CANDS = [
    "baseline",  # current _done: task.exception() immediately
    "c1_strong",  # no .exception(); handler; strong set + discard in done cb (hassette shape)
    "c1_weak",  # same but WeakSet
    "c1_nodiscard",  # strong set never discarded (negative control: a lingering reference)
    "c2_0",  # read _log_traceback inside the done callback
    "c2_1",  # ... after 1 extra loop turn
    "c2_3",  # ... after 3 turns
    "c2_10",  # ... after 10 turns
    "c3_del",  # Task subclass: overrides exception/result/__await__ + __del__
    "c3_defer3",  # Task subclass flags, checked after 3 turns (no private state)
]


def tag_of(exc):
    if isinstance(exc, ValueError):
        return str(exc.args[0])
    return "other:" + type(exc).__name__


class SubTask(asyncio.Task):
    retrieved = False
    run = None

    def exception(self):
        self.retrieved = True
        return super().exception()

    def result(self):
        self.retrieved = True
        return super().result()

    def __await__(self):
        try:
            return (yield from super().__await__())
        finally:
            if self.done():
                self.retrieved = True

    def __del__(self):
        run = self.run
        try:
            if run is not None and run.cand == "c3_del" and self.done() and not self.cancelled():
                if not self.retrieved:
                    exc = asyncio.Task.exception(self)  # base call: marks asyncio-retrieved
                    if exc is not None:
                        run.signal(tag_of(exc))
        finally:
            base = getattr(asyncio.Task, "__del__", None)
            if base is not None:
                base(self)


class Run:
    def __init__(self, cand):
        self.cand = cand
        self.turn = 0
        self.phase = "run"
        self.stop = False
        self.raised = {}
        self.sig = {}
        self.hdl = {}
        self.dups = 0
        self.keys = None
        self.strong = set()
        self.weak = weakref.WeakSet()
        self.loop = None

    def signal(self, tag):
        if self.phase == "closed":
            return
        if tag in self.sig:
            self.dups += 1
        else:
            self.sig[tag] = [self.turn, self.phase]

    def handler(self, loop, ctx):
        if self.phase == "closed":
            return
        exc = ctx.get("exception")
        self.keys = sorted(ctx)
        tag = tag_of(exc) if exc is not None else "msg:" + str(ctx.get("message"))
        if tag not in self.hdl:
            self.hdl[tag] = [self.turn, self.phase]

    def tick(self):
        self.turn += 1
        if not self.stop:
            self.loop.call_soon(self.tick)

    def defer(self, n, fn):
        if n <= 0:
            fn()
        else:
            self.loop.call_soon(self.defer, n - 1, fn)

    def register(self, t):
        cand = self.cand
        if cand == "c1_weak":
            self.weak.add(t)
        else:
            self.strong.add(t)
            if cand != "c1_nodiscard":
                t.add_done_callback(self.strong.discard)
        if cand.startswith("c3"):
            t.run = self
        if cand == "baseline":
            t.add_done_callback(self.cb_baseline)
        elif cand.startswith("c2_"):
            n = int(cand[3:])
            t.add_done_callback(lambda tt, n=n: self.defer(n, lambda: self.check_log_tb(tt)))
        elif cand == "c3_defer3":
            t.add_done_callback(lambda tt: self.defer(3, lambda: self.check_flag(tt)))

    def cb_baseline(self, t):
        try:
            exc = t.exception()
        except asyncio.CancelledError:  # noqa: ASYNC103
            return  # noqa: ASYNC104
        if exc:
            self.signal(tag_of(exc))

    def check_log_tb(self, t):
        if t.cancelled():
            return
        if t._log_traceback:  # private
            self.signal(tag_of(t.exception()))  # reports, and marks retrieved (we logged it)

    def check_flag(self, t):
        if t.cancelled() or t.retrieved:
            return
        exc = asyncio.Task.exception(t)
        if exc is not None:
            self.signal(tag_of(exc))


def make_factory(run):
    cls = SubTask if run.cand.startswith("c3") else asyncio.Task

    def factory(loop, coro, **kw):
        name = kw.pop("name", None)
        t = cls(coro, loop=loop, **kw)
        if name is not None:
            t.set_name(name)
        run.register(t)
        return t

    return factory


async def boom(run, tag, delay=0):
    for _ in range(delay):
        await asyncio.sleep(0)
    run.raised[tag] = run.turn
    raise ValueError(tag)


async def boom_cycle(run, tag):
    me = asyncio.current_task()
    holder = {"t": me}
    holder["self"] = holder  # frame -> task; task -> exc -> tb -> frame : cycle through the task
    run.raised[tag] = run.turn
    raise ValueError(tag)


async def ok():
    await asyncio.sleep(0)
    return 1


async def turns(n):
    for _ in range(n):
        await asyncio.sleep(0)


async def sc_a(run):
    asyncio.get_running_loop().create_task(boom(run, "a"))
    await turns(5)
    return {"a"}


async def sc_b(run):
    t = asyncio.get_running_loop().create_task(boom(run, "b"))
    try:
        await t
    except ValueError:
        pass
    del t
    await turns(5)
    return set()


async def sc_c(run):
    await asyncio.gather(boom(run, "c1"), boom(run, "c2"), return_exceptions=True)
    await turns(5)
    return set()


async def sc_d(run):
    try:
        await asyncio.gather(boom(run, "d1"), boom(run, "d2", 2), ok())
    except ValueError:
        pass
    await turns(8)
    return set()


async def sc_e(run):
    try:
        await asyncio.wait_for(boom(run, "e"), timeout=5)
    except ValueError:
        pass
    await turns(5)
    return set()


async def sc_f(run):
    try:
        async with asyncio.TaskGroup() as tg:
            tg.create_task(boom(run, "f1"))
            tg.create_task(boom(run, "f2"))
    except* ValueError:
        pass
    await turns(5)
    return set()


async def sc_g(run):
    t = asyncio.get_running_loop().create_task(boom(run, "g"))
    await turns(5)
    try:
        await t
    except ValueError:
        pass
    del t
    await turns(5)
    return set()


async def sc_h(run):
    if anyio is None:
        return None
    try:
        async with anyio.create_task_group() as tg:
            tg.start_soon(boom, run, "h1")
            tg.start_soon(boom, run, "h2")
    except BaseException:  # noqa: ASYNC103
        pass  # noqa: ASYNC103
    await turns(5)
    return set()


async def sc_i(run):
    done, _ = await asyncio.wait({asyncio.get_running_loop().create_task(boom(run, "i"))})
    del done, _
    await turns(5)
    return {"i"}


async def sc_j(run):
    done, _ = await asyncio.wait({asyncio.get_running_loop().create_task(boom(run, "j"))})
    for t in done:
        try:
            t.result()
        except ValueError:
            pass
    del done, _, t
    await turns(5)
    return set()


async def sc_k(run):
    asyncio.get_running_loop().create_task(boom_cycle(run, "k"))
    await turns(5)
    return {"k"}


async def sc_l(run):
    t = asyncio.get_running_loop().create_task(boom(run, "l"))
    await turns(10)
    t = None  # owner drops its reference after 10 turns
    await turns(5)
    return {"l"}


async def sc_k_auto(run):
    asyncio.get_running_loop().create_task(boom_cycle(run, "k"))
    keep = []
    for _ in range(300):
        keep.append([[] for _ in range(3000)])
        keep = keep[-3:]
        await asyncio.sleep(0)
    return {"k"}


SCENARIOS = {n[3:]: f for n, f in sorted(globals().items()) if n.startswith("sc_")}


def run_one(cand, scname):
    gc.collect()
    if scname.endswith("_auto"):
        gc.enable()
    else:
        gc.disable()
    run = Run(cand)
    loop = asyncio.new_event_loop()
    run.loop = loop
    loop.set_task_factory(make_factory(run))
    loop.set_exception_handler(run.handler)
    loop.set_debug(bool(os.environ.get("PROBE_DEBUG")))
    out = {"cand": cand, "sc": scname, "py": PY}

    async def main():
        expected = await SCENARIOS[scname](run)
        if expected is None:
            out["skipped"] = "anyio missing"
            return
        out["expected"] = sorted(expected)
        await turns(30)
        run.phase = "gc"
        gc.collect()
        await turns(3)
        out["alive_strong"] = len(run.strong)

    loop.call_soon(run.tick)
    try:
        loop.run_until_complete(main())
    finally:
        run.stop = True
        run.phase = "closed"
        loop.run_until_complete(asyncio.sleep(0))
        loop.close()
        gc.enable()
    out.update(sig=run.sig, hdl=run.hdl, raised=run.raised, dups=run.dups, keys=run.keys)
    return out


def main():
    outpath = sys.argv[1]
    cands = sys.argv[2].split(",") if len(sys.argv) > 2 and sys.argv[2] != "all" else CANDS
    scs = sys.argv[3].split(",") if len(sys.argv) > 3 and sys.argv[3] != "all" else list(SCENARIOS)
    results = [run_one(c, s) for s in scs for c in cands]
    with open(outpath, "w") as f:
        json.dump(results, f, indent=1)
    print(f"py{PY}: wrote {len(results)} results to {outpath}")


if __name__ == "__main__":
    main()

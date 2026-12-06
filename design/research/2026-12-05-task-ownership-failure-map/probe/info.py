# ruff: noqa  -- throwaway probe kept as evidence; it swallows exceptions on purpose
"""What does asyncio's 'never retrieved' report hand a loop exception handler? Also debug mode + weak side-table."""

import asyncio
import gc
import json
import sys
import weakref

side = weakref.WeakKeyDictionary()
seen = []


def handler(loop, ctx):
    t = ctx.get("task") or ctx.get("future")
    seen.append(
        {
            "keys": sorted(ctx),
            "message": ctx.get("message"),
            "obj_type": type(t).__name__,
            "name": t.get_name() if t else None,
            "exc": repr(ctx.get("exception")),
            "tb_present": ctx["exception"].__traceback__ is not None,
            "weak_side_table_hit": (t in side) if t is not None else None,
            "has_get_context": hasattr(t, "get_context"),
            "source_traceback": bool(ctx.get("source_traceback")),
        }
    )


async def boom():
    raise ValueError("x")


async def main(debug):
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(handler)
    t = loop.create_task(boom(), name="mytask")
    side[t] = "bucket-A"
    del t
    for _ in range(5):
        await asyncio.sleep(0)


for debug in (False, True):
    seen.clear()
    gc.disable()
    asyncio.run(main(debug), debug=debug)
    print(sys.version_info[:2], "debug" if debug else "normal", json.dumps(seen))

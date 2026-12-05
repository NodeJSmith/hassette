# ruff: noqa  -- throwaway probe kept as evidence; it swallows exceptions on purpose
"""Aggregate probe JSON files into a markdown matrix. Usage: python -I matrix.py OUT.md in1.json in2.json ..."""

import json
import sys

PRIMARY = {"c1": "hdl"}


def verdict(r):
    if "skipped" in r:
        return "n/a"
    chan = r["hdl"] if r["cand"].startswith("c1") else r["sig"]
    exp = set(r["expected"])
    got = set(chan)
    fp = sorted(got - exp)
    miss = sorted(exp - got)
    parts = []
    if fp:
        parts.append("FALSE+ " + ",".join(fp))
    if miss:
        parts.append("MISSED " + ",".join(miss))
    for t in sorted(exp & got):
        turn, phase = chan[t]
        d = turn - r["raised"][t]
        parts.append(f"gc-only(+{d}t)" if phase == "gc" else f"ok(+{d}t)")
    if not parts:
        parts.append("ok(none)")
    extra = []
    if r["cand"].startswith("c1") is False and r["hdl"]:
        extra.append("asyncio also reports " + ",".join(sorted(r["hdl"])))
    if r["dups"]:
        extra.append(f"dup x{r['dups']}")
    return "; ".join(parts) + (" [" + "; ".join(extra) + "]" if extra else "")


def main():
    out, files = sys.argv[1], sys.argv[2:]
    rows = {}
    scs, cands, pys = [], [], []
    for fn in files:
        for r in json.load(open(fn)):
            rows[(r["cand"], r["sc"], r["py"])] = r
            for lst, k in ((scs, r["sc"]), (cands, r["cand"]), (pys, r["py"])):
                if k not in lst:
                    lst.append(k)
    pys.sort()
    lines = []
    for sc in scs:
        lines.append(f"\n### scenario {sc}\n")
        lines.append("| candidate | " + " | ".join("py" + p for p in pys) + " |")
        lines.append("|---|" + "---|" * len(pys))
        for c in cands:
            cells = [verdict(rows[(c, sc, p)]) if (c, sc, p) in rows else "-" for p in pys]
            lines.append(f"| {c} | " + " | ".join(cells) + " |")
    open(out, "w").write("\n".join(lines) + "\n")
    print("\n".join(lines))


main()

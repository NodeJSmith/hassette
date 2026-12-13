"""Deterministic steps of the step-2 deletion test. Agents do the judgment steps; this script prepares their inputs.

Two directories keep the answer key away from answering agents:
- key dir (--key): manifest, reference questions with answers, grading keys, results
- reader dir (--reader): one folder per answering job, holding only page.md and questions.json

Subcommands, in pipeline order for one page slug:
  prepare  resolve a page's MkDocs snippet includes and register it in the manifest
  full     stage the full-page answering job (after the question set exists)
  budget   stage the answering job for the 50%-budget cut (after the cut exists)
  ablate   from the full answers' quotes, stage one job per relied-on section, minus that section
  sheet    build the blinded grading sheet across every condition
  score    unblind the grades and summarize
"""

import argparse
import json
import random
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
QUOTE_FRAGMENT_MIN = 25
SCORE = {"correct": 1.0, "partial": 0.5, "wrong": 0.0, "not_stated": 0.0}


def load(path: Path) -> object:
    return json.loads(path.read_text())


def save(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1))


def resolve_snippets(page: Path, docs_root: Path) -> str:
    def repl(m: re.Match[str]) -> str:
        indent, spec = m.group(1), m.group(2)
        path, _, section = spec.partition(":")
        text = (docs_root / path).read_text()
        if section:
            found = re.search(
                rf"--8<-- \[start:{re.escape(section)}\]\n(.*?)\n[^\n]*--8<-- \[end:{re.escape(section)}\]", text, re.S
            )
            if not found:
                raise SystemExit(f"section {section!r} not found in {path}")
            text = found.group(1)
        else:
            text = "\n".join(ln for ln in text.splitlines() if "--8<-- [" not in ln)
        return "\n".join(indent + ln if ln else ln for ln in text.rstrip("\n").split("\n"))

    return re.sub(r'^([ \t]*)--8<-- "([^"]+)"[ \t]*$', repl, page.read_text(), flags=re.M)


def sections(page: str) -> list[tuple[str, str]]:
    """Split at every heading outside code fences: [(title, block text)], the first block titled (intro)."""
    out: list[tuple[str, list[str]]] = [("(intro)", [])]
    fence = None
    for line in page.split("\n"):
        m = re.match(r"^\s*(`{3,}|~{3,})", line)
        if m:
            fence = None if fence and m.group(1)[0] == fence else (fence or m.group(1)[0])
        if not fence and re.match(r"^#{1,6} ", line):
            out.append((line.lstrip("#").strip(), [line]))
        else:
            out[-1][1].append(line)
    return [(t, "\n".join(ls)) for t, ls in out if "\n".join(ls).strip()]


def norm(s: str) -> str:
    return re.sub(r"\W+", " ", s).lower().strip()


def quoted_sections(quote: str, secs: list[tuple[str, str]]) -> set[int]:
    frags = [norm(f) for f in re.split(r"(?<=[.!?])\s+|\.\.\.|\n", quote) if len(f) > QUOTE_FRAGMENT_MIN]
    return {i for i, (_, body) in enumerate(secs) for f in frags if f[:60] and f[:60] in norm(body)}


def stage(reader: Path, job: str, page_text: str, questions: list[dict]) -> None:
    d = reader / job
    d.mkdir(parents=True, exist_ok=True)
    (d / "page.md").write_text(page_text)
    save(d / "questions.json", [{"id": q["id"], "question": q["question"]} for q in questions])


def cmd_prepare(a: argparse.Namespace) -> None:
    manifest_path = a.key / "manifest.json"
    manifest = load(manifest_path) if manifest_path.exists() else {}
    src = Path(a.page)
    text = resolve_snippets(src, Path(a.docs_root)) if a.docs_root else src.read_text()
    (a.key / "pages").mkdir(parents=True, exist_ok=True)
    (a.key / "pages" / f"{a.slug}.md").write_text(text)
    manifest[a.slug] = {"source": str(src), "label": a.label}
    save(manifest_path, manifest)


def cmd_full(a: argparse.Namespace) -> None:
    stage(
        a.reader, f"{a.slug}-full", (a.key / "pages" / f"{a.slug}.md").read_text(), load(a.key / "q" / f"{a.slug}.json")
    )


def cmd_budget(a: argparse.Namespace) -> None:
    text = (a.key / "pages" / f"{a.slug}.budget.md").read_text()
    stage(a.reader, f"{a.slug}-budget", text, load(a.key / "q" / f"{a.slug}.json"))


def cmd_ablate(a: argparse.Namespace) -> None:
    page = (a.key / "pages" / f"{a.slug}.md").read_text()
    secs = sections(page)
    questions = {q["id"]: q for q in load(a.key / "q" / f"{a.slug}.json")}
    answers = load(a.reader / f"{a.slug}-full" / "answers.json")
    relied: dict[int, list[str]] = {}
    unmatched = []
    for ans in answers:
        if not ans.get("quote"):
            continue
        hits = quoted_sections(ans["quote"], secs)
        if not hits:
            unmatched.append(ans["id"])
        for i in hits:
            relied.setdefault(i, []).append(ans["id"])
    plan = []
    for i, qids in sorted(relied.items()):
        variant = "\n".join(body for j, (_, body) in enumerate(secs) if j != i)
        job = f"{a.slug}-s{i:02d}"
        stage(a.reader, job, variant, [questions[q] for q in qids])
        plan.append({"job": job, "section": secs[i][0], "words": len(secs[i][1].split()), "questions": qids})
    save(
        a.key / "plans" / f"{a.slug}.json",
        {
            "sections": [{"index": i, "title": t, "words": len(b.split())} for i, (t, b) in enumerate(secs)],
            "ablations": plan,
            "unmatched_quotes": unmatched,
        },
    )
    print(json.dumps({"jobs": [p["job"] for p in plan], "unmatched_quotes": unmatched}))


def cmd_sheet(a: argparse.Namespace) -> None:
    questions = load(a.key / "q" / f"{a.slug}.json")
    jobs = sorted(p.name for p in a.reader.glob(f"{a.slug}-*") if (p / "answers.json").exists())
    by_q: dict[str, list[tuple[str, str]]] = {q["id"]: [] for q in questions}
    for job in jobs:
        for ans in load(a.reader / job / "answers.json"):
            if ans["id"] in by_q:
                by_q[ans["id"]].append((job.removeprefix(f"{a.slug}-"), ans.get("answer", "")))
    rng = random.Random(a.slug)  # noqa: S311 - label shuffling, not security
    sheet, key = [], {}
    for q in questions:
        cands = by_q[q["id"]]
        rng.shuffle(cands)
        labels = [chr(ord("A") + i) for i in range(len(cands))]
        key[q["id"]] = {lab: cond for lab, (cond, _) in zip(labels, cands, strict=True)}
        sheet.append(
            {
                "id": q["id"],
                "question": q["question"],
                "reference_answer": q["answer"],
                "candidates": {lab: text for lab, (_, text) in zip(labels, cands, strict=True)},
            }
        )
    grading = Path(f"{a.reader}-grading")
    save(grading / f"sheet-{a.slug}.json", sheet)
    save(a.key / "keys" / f"{a.slug}.json", key)
    print(grading / f"sheet-{a.slug}.json")


def cmd_score(a: argparse.Namespace) -> None:
    key = load(a.key / "keys" / f"{a.slug}.json")
    grades = load(Path(f"{a.reader}-grading") / f"grades-{a.slug}.json")
    plan = load(a.key / "plans" / f"{a.slug}.json")
    per_q: dict[str, dict[str, str]] = {}
    for row in grades:
        per_q[row["id"]] = {key[row["id"]][lab]: g for lab, g in row["grades"].items()}
    full = {q: c.get("full", "missing") for q, c in per_q.items()}
    answerable = [q for q, g in full.items() if g in ("correct", "partial")]
    result = {
        "slug": a.slug,
        "questions": len(per_q),
        "full_score": sum(SCORE.get(g, 0) for g in full.values()),
        "budget_score": sum(SCORE.get(c.get("budget", "missing"), 0) for c in per_q.values()),
        "budget_lost": [q for q in answerable if SCORE.get(per_q[q].get("budget"), 0) < SCORE[full[q]]],
        "sections": [],
    }
    for ab in plan["ablations"]:
        cond = ab["job"].removeprefix(f"{a.slug}-")
        # Only an answer the full page got (at least partly) right can show whether the section was needed.
        tested = [q for q in ab["questions"] if q in answerable]
        broke = [q for q in tested if SCORE.get(per_q[q].get(cond), 0) < SCORE[full[q]]]
        result["sections"].append(
            {
                "section": ab["section"],
                "words": ab["words"],
                "relied_on_by": ab["questions"],
                "broke": broke,
                "survived": [q for q in tested if q not in broke],
                "full_page_unanswered": [q for q in ab["questions"] if q not in answerable],
            }
        )
    relied_titles = {ab["section"] for ab in plan["ablations"]}
    result["never_relied_on"] = [
        {"section": s["title"], "words": s["words"]} for s in plan["sections"] if s["title"] not in relied_titles
    ]
    save(a.key / "results" / f"{a.slug}.json", result)
    print(json.dumps(result, indent=1))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--key", type=Path, required=True)
    ap.add_argument("--reader", type=Path, required=True)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("slug")
    p.add_argument("page")
    p.add_argument("--docs-root", help="MkDocs docs dir, to resolve --8<-- includes")
    p.add_argument("--label", default="")
    for name in ("full", "budget", "ablate", "sheet", "score"):
        sub.add_parser(name).add_argument("slug")
    a = ap.parse_args()
    {
        "prepare": cmd_prepare,
        "full": cmd_full,
        "budget": cmd_budget,
        "ablate": cmd_ablate,
        "sheet": cmd_sheet,
        "score": cmd_score,
    }[a.cmd](a)


if __name__ == "__main__":
    main()

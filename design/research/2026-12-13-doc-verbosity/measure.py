"""Measure documentation verbosity across hassette and peer projects, like-for-like.

Reads corpora.toml (per-corpus include/exclude/type rules from the surveys in surveys/), clones each peer at its
pinned SHA into --peers-dir if missing, strips markup to prose, and writes:

- <out>/results.json: every metric, per page and per corpus
- <out>/stripped/<corpus>/<page>.txt: the prose each page was reduced to, for the trust check
- stdout: summary tables

Run from the hassette repo root:

    uv run python design/research/2026-12-13-doc-verbosity/measure.py --peers-dir <dir> --out <dir>
"""

import argparse
import ast
import html
import json
import re
import statistics
import subprocess
import sys
import tomllib
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
SHINGLE_SIZE = 8
CODE_TOKEN = "CODE"  # noqa: S105 - placeholder for inline code, not a secret
# Phrases that usually add words without adding information. Reported per phrase so the list can be judged.
FILLER_PHRASES = [
    "note that",
    "it's worth",
    "it is worth",
    "worth noting",
    "in other words",
    "this means",
    "keep in mind",
    "in practice",
    "that said",
    "importantly",
    "essentially",
    "basically",
    "simply",
    "just",
    "actually",
    "really",
    "of course",
    "as mentioned",
    "as noted",
    "as described",
    "as shown",
    "under the hood",
    "out of the box",
    "make sure",
    "be aware",
    "it's important",
    "it is important",
    "in order to",
    "you'll want to",
    "you may want to",
    "you might want to",
    "for example",
    "e.g.",
    "i.e.",
]
# Counted per phrase, but left out of the filler rate: they introduce examples rather than pad.
EXAMPLE_MARKERS = {"for example", "e.g.", "i.e."}
FILLER_RES = {p: re.compile(rf"(?<![\w']){re.escape(p)}(?![\w'])", re.IGNORECASE) for p in FILLER_PHRASES}
WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9'\u2019_.-]*")
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])[\"')\]]*\s+(?=[A-Z\"'(\[]|CODE)")
TABLE_SEP_RE = re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?$|^\|\s*:?-{3,}:?\s*\|$")
LIST_ITEM_RE = re.compile(r"^\s*([-*+]|\d+[.)]|#\.)\s+")

ADMONITION_RST = {
    "note",
    "warning",
    "tip",
    "caution",
    "important",
    "admonition",
    "hint",
    "danger",
    "attention",
    "seealso",
    "error",
}
CODE_DIRECTIVES_RST = {
    "code",
    "code-block",
    "sourcecode",
    "literalinclude",
    "highlight",
    "raw",
    "toctree",
    "image",
    "figure",
    "autoclass",
    "automethod",
    "autofunction",
    "automodule",
    "autoattribute",
    "autodata",
    "autoexception",
    "include",
    "contents",
    "csv-table",
    "graphviz",
    "mermaid",
    "only",
    "index",
}
TABLE_DIRECTIVES_RST = {"list-table", "table"}


@dataclass
class Page:
    path: str
    type: str
    prose_words: int = 0
    paragraph_words: int = 0
    list_words: int = 0
    table_words: int = 0
    code_lines: int = 0
    includes: int = 0
    admonitions: int = 0
    sentences: list[int] = field(default_factory=list)
    sections: list[tuple[str, int]] = field(default_factory=list)
    filler: dict[str, int] = field(default_factory=dict)
    shingles: set[tuple[str, ...]] = field(default_factory=set)
    text: str = ""


def glob_to_re(pattern: str) -> re.Pattern[str]:
    out = ""
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
            continue
        if pattern.startswith("**", i):
            out += ".*"
            i += 2
            continue
        if c == "[" and (close := pattern.find("]", i)) > i:
            out += pattern[i : close + 1]
            i = close + 1
            continue
        out += {"*": "[^/]*", "?": "[^/]"}.get(c, re.escape(c))
        i += 1
    return re.compile(f"^{out}$")


def select(root: Path, include: list[str], exclude: list[str]) -> list[Path]:
    inc = [glob_to_re(g) for g in include]
    exc = [glob_to_re(g) for g in exclude]
    found = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        if any(r.match(rel) for r in inc) and not any(r.match(rel) for r in exc):
            found.append(p)
    return found


def ensure_checkout(peers_dir: Path, name: str, url: str, sha: str) -> Path:
    dest = peers_dir / name / "repo"
    if dest.exists():
        head = subprocess.run(["git", "-C", str(dest), "rev-parse", "HEAD"], capture_output=True, text=True).stdout  # noqa: S603, S607 - fixed git argv
        if head.strip() != sha:
            sys.exit(f"{dest} is at {head.strip()}, expected {sha}")
        return dest
    dest.mkdir(parents=True)
    for args in (["init", "-q"], ["fetch", "-q", "--depth", "1", url, sha], ["checkout", "-q", "FETCH_HEAD"]):
        subprocess.run(["git", "-C", str(dest), *args], check=True)  # noqa: S603, S607 - fixed git argv
    return dest


def words(text: str) -> list[str]:
    return WORD_RE.findall(text)


def inline_markdown(line: str) -> str:
    line = re.sub(r"`[^`\n]+`", f" {CODE_TOKEN} ", line)
    line = re.sub(r"!\[[^\]]*\]\([^)]*\)(\{[^}]*\})?", " ", line)
    line = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", line)
    line = re.sub(r"\[([^\]]*)\]\[[^\]]*\]", r"\1", line)
    line = re.sub(r"<abbr[^>]*>(.*?)</abbr>", r"\1", line)
    line = re.sub(r"<[^>]+>", " ", line)
    line = re.sub(r"https?://\S+", " ", line)
    line = re.sub(r"\s*\{\s*#[^}]*\}", "", line)
    line = re.sub(r"\{:[^}]*\}|\{\.[^}]*\}", "", line)
    line = line.replace("\\{", "{").replace("\\}", "}")
    line = re.sub(r"(\*\*|__|\*|~~)", "", line)
    return html.unescape(line)


def inline_rst(line: str) -> str:
    line = re.sub(r"``[^`]+``", f" {CODE_TOKEN} ", line)
    line = re.sub(r":[\w:.-]+:`([^`<]*?)\s*(<[^>]*>)?`", r"\1", line)
    line = re.sub(r"`([^`<]+?)\s*<[^>]+>`__?", r"\1", line)
    line = re.sub(r"`([^`]+)`__?", r"\1", line)
    line = re.sub(r"`([^`]+)`", r"\1", line)
    line = re.sub(r"\|[\w -]+\|_?", " ", line)
    line = re.sub(r"https?://\S+", " ", line)
    line = re.sub(r"(\*\*|\*)", "", line)
    if line.rstrip().endswith("::"):
        line = line.rstrip()[:-1]
    return line


@dataclass
class Stripped:
    blocks: list[tuple[str, str]]  # (kind, text): kind in heading/para/list/table
    code_lines: int
    includes: int
    admonitions: int


def strip_markdown(raw: str, *, indented_code: bool) -> Stripped:
    text = re.sub(r"\A---\n.*?\n---\n", "", raw, flags=re.DOTALL)
    text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    code_lines = 0

    def liquid_code(m: re.Match[str]) -> str:
        nonlocal code_lines
        code_lines += m.group(0).count("\n") + 1
        return "\n"

    text = re.sub(r"\{%\s*highlight[^%]*%\}.*?\{%\s*endhighlight\s*%\}", liquid_code, text, flags=re.DOTALL)
    text = re.sub(r"\{%\s*/?(end)?raw\s*%\}", "", text)

    lines = text.split("\n")
    out: list[str] = []
    includes = admonitions = 0
    fence: tuple[str, int] | None = None
    prev_blank = True
    in_indented = False
    in_list = False
    for line in lines:
        stripped = line.strip()
        if fence:
            code_lines += 1
            char, n = fence
            if re.match(rf"^{re.escape(char)}{{{n},}}\s*$", stripped):
                fence = None
            continue
        m = re.match(r"^(`{3,}|~{3,})", stripped)
        if m:
            fence = (m.group(1)[0], len(m.group(1)))
            code_lines += 1
            continue
        # kramdown indented code: a 4-space block after a blank line, unless it continues a list item.
        if indented_code and re.match(r"^( {4,}|\t)\S", line) and (in_indented or (prev_blank and not in_list)):
            in_indented = True
            code_lines += 1
            continue
        if stripped:
            in_indented = False
            if LIST_ITEM_RE.match(line):
                in_list = True
            elif not line.startswith((" ", "\t")):
                in_list = False
        prev_blank = not stripped
        if re.match(r"^--8<--|^\{\*.*\*\}$|^\{!.*!\}$", stripped):
            includes += 1
            continue
        adm = (
            re.match(r'^(?:!!!|\?\?\?\+?)\s+\w+(?:\s+"([^"]*)")?', stripped)
            or re.match(r"^/{3}\s*(?!/)(?!details\b)\w+(?:\s*\|\s*(.*))?$", stripped)
            or re.match(r"^:::+\s*\{?(?:note|tip|info|warning|danger|caution|important)\}?(?:\s+(.*))?$", stripped)
        )
        if adm:
            admonitions += 1
            if adm.group(1):
                out.extend(["", adm.group(1), ""])
            continue
        details = re.match(r"^/{3}\s*details(?:\s*\|\s*(.*))?$", stripped)
        if details:
            if details.group(1):
                out.extend(["", details.group(1), ""])
            continue
        if re.match(r"^/{3,4}\s*$|^/{4}\s*tab\b", stripped) or re.match(r"^:::+\s*$", stripped):
            continue
        if re.match(r'^===\s+"', stripped) or re.match(r"^::: [\w.]+", stripped):
            continue
        if re.match(r"^import .+ from ['\"].+['\"];?$", stripped):
            continue
        if re.match(r"^\{:[^}]*\}$", stripped):
            if "doc-callout" in stripped:
                admonitions += 1
            continue
        if 'class="doc-callout"' in line:
            admonitions += 1
        out.append(line)

    text = "\n".join(out)
    # Inline code first, so a literal `<script>` in prose can't open an HTML block.
    text = re.sub(r"`[^`\n]+`", f" {CODE_TOKEN} ", text)
    text = re.sub(r"<code\b[^>]*>.*?</code>", f" {CODE_TOKEN} ", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(
        r"<(li|dt|dd)\b[^>]*>", lambda m: "\n- " if m.group(1).lower() == "li" else "\n\n", text, flags=re.IGNORECASE
    )
    text = re.sub(r"</(li|dt|dd|ul|ol|dl|p|div)>", "\n\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<(script|style|pre)\b.*?</\1>", liquid_code, text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"\{%.*?%\}|\{\{.*?\}\}", " ", text, flags=re.DOTALL)
    blocks: list[tuple[str, str]] = []
    table_rows: list[str] = []

    def flush_table() -> None:
        if table_rows:
            blocks.append(("table", " ".join(table_rows)))
            table_rows.clear()

    # HTML tables become table text before tag stripping.
    text = re.sub(
        r"<table\b.*?</table>",
        lambda m: "\n\x00TABLE " + re.sub(r"<[^>]+>", " ", m.group(0)).replace("\n", " ") + "\n",
        text,
        flags=re.DOTALL | re.IGNORECASE,
    )
    para: list[str] = []
    para_kind = "para"

    def flush_para() -> None:
        nonlocal para_kind
        if para:
            blocks.append((para_kind, " ".join(para)))
            para.clear()
        para_kind = "para"

    all_lines = text.split("\n")
    table_idx = set()
    for k, ln in enumerate(all_lines):
        if TABLE_SEP_RE.match(ln.strip()):
            j = k
            while j > 0 and "|" in all_lines[j - 1] and all_lines[j - 1].strip():
                j -= 1
            e = k
            while e + 1 < len(all_lines) and "|" in all_lines[e + 1] and all_lines[e + 1].strip():
                e += 1
            table_idx.update(range(j, e + 1))
    for k, line in enumerate(all_lines):
        s = line.strip()
        if k in table_idx or (s.startswith("|") and s.count("|") >= 2):
            flush_para()
            if not TABLE_SEP_RE.match(s):
                table_rows.append(inline_markdown(s.replace("|", " ")))
            continue
        if s.startswith("\x00TABLE "):
            flush_para()
            blocks.append(("table", html.unescape(s[7:])))
            continue
        flush_table()
        if not s or re.match(r"^(-{3,}|\*{3,}|_{3,})$", s):
            flush_para()
            continue
        h = re.match(r"^#{1,6}\s+(.*)$", s)
        if h:
            flush_para()
            blocks.append(("heading", inline_markdown(h.group(1))))
            continue
        if LIST_ITEM_RE.match(s):
            flush_para()
            para_kind = "list"
            s = LIST_ITEM_RE.sub("", s)
        para.append(inline_markdown(s))
    flush_para()
    flush_table()
    return Stripped(blocks, code_lines, includes, admonitions)


def strip_rst(raw: str) -> Stripped:
    lines = raw.split("\n")
    code_lines = includes = admonitions = 0
    blocks: list[tuple[str, str]] = []
    para: list[str] = []
    para_kind = "para"
    table_rows: list[str] = []

    def flush() -> None:
        nonlocal para_kind
        if para:
            blocks.append((para_kind, " ".join(inline_rst(p) for p in para)))
            para.clear()
        para_kind = "para"

    def body_end(start: int, indent: int) -> int:
        """Index after the indented body that follows line start-1 (blank lines inside are part of it)."""
        j = start
        last = start
        while j < len(lines):
            ln = lines[j]
            if ln.strip() and (len(ln) - len(ln.lstrip())) <= indent:
                break
            if ln.strip():
                last = j + 1
            j += 1
        return last

    underline = re.compile(r"^([=\-~^\"'`#*+_:.])\1{2,}\s*$")
    i = 0
    expect_literal = False
    literal_indent = 0
    while i < len(lines):
        line = lines[i]
        s = line.strip()
        indent = len(line) - len(line.lstrip())
        if not s:
            flush()
            if expect_literal:
                j = i + 1
                while j < len(lines) and not lines[j].strip():
                    j += 1
                if j < len(lines) and (len(lines[j]) - len(lines[j].lstrip())) > literal_indent:
                    end = body_end(j, literal_indent)
                    code_lines += end - j
                    i = end
                    expect_literal = False
                    continue
                expect_literal = False
            i += 1
            continue
        d = re.match(r"^\.\.\s+([\w:-]+)::(.*)$", s)
        if d:
            flush()
            name = d.group(1).split(":")[-1].lower()
            end = body_end(i + 1, indent)
            if name in CODE_DIRECTIVES_RST or name.startswith("auto"):
                code_lines += end - i
                if name in ("literalinclude", "include"):
                    includes += 1
                i = end
                continue
            if name in TABLE_DIRECTIVES_RST:
                cells = [re.sub(r"^\s*(\*\s+-|-)\s*", "", lines[k]) for k in range(i + 1, end)]
                cells = [c for c in cells if c.strip() and not re.match(r"^\s*:[\w-]+:", c)]
                blocks.append(("table", " ".join(inline_rst(c.strip()) for c in cells)))
                i = end
                continue
            if name in ADMONITION_RST:
                admonitions += 1
            # Keep the body as prose; drop the directive line and its option lines.
            arg = d.group(2).strip()
            if arg and name in ADMONITION_RST:
                para.append(arg)
                flush()
            i += 1
            while i < end and re.match(r"^\s*:[\w-]+:", lines[i]):
                i += 1
            continue
        if re.match(r"^\.\.(\s|$)", s):
            flush()
            i = body_end(i + 1, indent)
            continue
        if re.match(r"^=+(\s+=+)+\s*$", s) or (underline.match(s) and len(s) >= 3):
            # Simple-table border, or an overline / stray rule (underlines are handled with their title line).
            if re.match(r"^=+(\s+=+)+\s*$", s):
                # Simple table border: consume until the closing border.
                flush()
                j = i + 1
                borders = 1
                while j < len(lines) and borders < 3:
                    if re.match(r"^=+(\s+=+)+\s*$", lines[j].strip()):
                        borders += 1
                    elif lines[j].strip():
                        table_rows.append(inline_rst(lines[j].strip()))
                    if not lines[j].strip() and borders >= 2 and j + 1 < len(lines) and not lines[j + 1].strip():
                        break
                    j += 1
                blocks.append(("table", " ".join(table_rows)))
                table_rows.clear()
                i = j + 1
                continue
            i += 1
            continue
        if i + 1 < len(lines) and underline.match(lines[i + 1].strip()) and len(lines[i + 1].strip()) >= len(s) - 2:
            flush()
            blocks.append(("heading", inline_rst(s)))
            i += 2
            continue
        if re.match(r"^\+[-=+]+\+$", s) or (s.startswith("|") and s.endswith("|") and len(s) > 2 and " | " in s):
            flush()
            blocks.append(("table", inline_rst(s.strip("|+").replace("|", " "))))
            i += 1
            continue
        if LIST_ITEM_RE.match(s):
            flush()
            para_kind = "list"
            s = LIST_ITEM_RE.sub("", s)
        para.append(s)
        if s.endswith("::"):
            expect_literal = True
            literal_indent = indent
        i += 1
    flush()
    return Stripped(blocks, code_lines, includes, admonitions)


def classify(rel: str, types: dict[str, list[str]]) -> str:
    for type_, patterns in types.items():
        if any(re.search(p, rel) for p in patterns):
            return type_
    return "UNMAPPED"


def tokens(text: str) -> list[str]:
    return [w.lower() for w in words(text)]


def shingles_of(toks: list[str]) -> set[tuple[str, ...]]:
    return {tuple(toks[i : i + SHINGLE_SIZE]) for i in range(len(toks) - SHINGLE_SIZE + 1)}


def measure_page(path: Path, rel: str, type_: str, *, indented_code: bool) -> Page:
    raw = path.read_text(encoding="utf-8", errors="replace")
    st = strip_rst(raw) if path.suffix == ".rst" else strip_markdown(raw, indented_code=indented_code)
    page = Page(path=rel, type=type_, code_lines=st.code_lines, includes=st.includes, admonitions=st.admonitions)
    out_lines = []
    section_title, section_words = "(top)", 0
    prose_toks: list[str] = []
    for kind, text in st.blocks:
        n = len(words(text))
        if kind == "heading":
            if section_words or section_title != "(top)":
                page.sections.append((section_title, section_words))
            section_title, section_words = text.strip(), 0
            out_lines.append(f"\n## {text.strip()}")
            continue
        if kind == "table":
            page.table_words += n
            out_lines.append(f"[TABLE {n} words]")
            continue
        section_words += n
        page.prose_words += n
        prose_toks += tokens(text)
        if kind == "list":
            page.list_words += n
            out_lines.append(f"- {text}")
        else:
            page.paragraph_words += n
            page.sentences += [len(words(s)) for s in SENTENCE_SPLIT_RE.split(text) if words(s)]
            out_lines.append(text)
        for phrase, rx in FILLER_RES.items():
            if c := len(rx.findall(text)):
                page.filler[phrase] = page.filler.get(phrase, 0) + c
    page.sections.append((section_title, section_words))
    page.shingles = shingles_of(prose_toks)
    page.text = "\n".join(out_lines)
    return page


def count_source(root: Path, include: list[str], exclude: list[str]) -> tuple[int, int]:
    """Non-blank source lines and, for Python, docstring words."""
    total = doc_words = 0
    for p in select(root, include, exclude):
        text = p.read_text(encoding="utf-8", errors="replace")
        total += sum(1 for ln in text.splitlines() if ln.strip())
        if p.suffix == ".py":
            doc_words += sum(len(words(d)) for d in docstrings(text))
    return total, doc_words


def docstrings(source: str) -> list[str]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    nodes = [tree, *(n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)))]
    return [d for n in nodes if (d := ast.get_docstring(n))]


def hassette_reference_docstring_shingles() -> set[tuple[str, ...]]:
    """Shingles of docstrings in the modules the generated API reference renders (PUBLIC_MODULES)."""
    src = (REPO_ROOT / "tools" / "docs" / "gen_ref_pages.py").read_text()
    tree = ast.parse(src)
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "PUBLIC_MODULES":
            modules = {
                c.value for c in ast.walk(node.value) if isinstance(c, ast.Constant) and isinstance(c.value, str)
            }
    found: set[tuple[str, ...]] = set()
    for mod in modules:
        top = mod.split(".")[0]
        base = {
            "hassette": REPO_ROOT / "src",
            "hassette_wire": REPO_ROOT / "wire" / "src",
            "hassette_client": REPO_ROOT / "client" / "src",
        }.get(top)
        if base is None:
            continue
        rel = Path(*mod.split("."))
        for cand in (base / rel.with_suffix(".py"), base / rel / "__init__.py"):
            if cand.exists():
                files = [cand] if cand.name != "__init__.py" else sorted(cand.parent.rglob("*.py"))
                for f in files:
                    for d in docstrings(f.read_text()):
                        found |= shingles_of(tokens(inline_markdown(d)))
                break
    return found


def median(xs: list[int]) -> float:
    return float(statistics.median(xs)) if xs else 0.0


def summarize(
    name: str, pages: list[Page], cfg: dict, src_lines: int, doc_words: int, variant_lines: int | None
) -> dict:
    by_shingle: dict[tuple[str, ...], set[str]] = defaultdict(set)
    for p in pages:
        for sh in p.shingles:
            by_shingle[sh].add(p.path)
    shared = {sh for sh, ps in by_shingle.items() if len(ps) > 1}
    total_sh = sum(len(p.shingles) for p in pages)
    shared_sh = sum(len(p.shingles & shared) for p in pages)
    prose = sum(p.prose_words for p in pages)
    sentences = [n for p in pages for n in p.sentences]
    sections = [w for p in pages for _, w in p.sections if w]
    filler = Counter()
    for p in pages:
        filler.update(p.filler)
    by_type: dict[str, list[Page]] = defaultdict(list)
    for p in pages:
        by_type[p.type].append(p)
    return {
        "corpus": name,
        "pages": len(pages),
        "prose_words": prose,
        "paragraph_words": sum(p.paragraph_words for p in pages),
        "list_words": sum(p.list_words for p in pages),
        "table_words": sum(p.table_words for p in pages),
        "code_lines": sum(p.code_lines for p in pages),
        "includes": sum(p.includes for p in pages),
        "admonitions": sum(p.admonitions for p in pages),
        "admonitions_per_1k": round(1000 * sum(p.admonitions for p in pages) / prose, 2) if prose else 0,
        "median_page_words": median([p.prose_words for p in pages]),
        "median_section_words": median(sections),
        "p90_section_words": float(statistics.quantiles(sections, n=10)[-1]) if len(sections) > 10 else 0.0,
        "sentence_mean": round(statistics.mean(sentences), 1) if sentences else 0,
        "sentence_median": median(sentences),
        "sentences_over_30_pct": round(100 * sum(n > 30 for n in sentences) / len(sentences), 1) if sentences else 0,
        "filler_per_1k": (
            round(1000 * sum(n for k, n in filler.items() if k not in EXAMPLE_MARKERS) / prose, 2) if prose else 0
        ),
        "filler": dict(filler.most_common()),
        "shared_shingle_pct": round(100 * shared_sh / total_sh, 1) if total_sh else 0,
        "source_lines": src_lines,
        "source_lines_variant": variant_lines,
        "prose_words_per_1k_source_lines": round(1000 * prose / src_lines) if src_lines else None,
        "ratio_comparable": cfg.get("ratio_comparable", True),
        "source_docstring_words": doc_words,
        "by_type": {
            t: {
                "pages": len(ps),
                "prose_words": sum(p.prose_words for p in ps),
                "median_page_words": median([p.prose_words for p in ps]),
                "median_section_words": median([w for p in ps for _, w in p.sections if w]),
            }
            for t, ps in sorted(by_type.items())
        },
        "top_repeated": [
            {"pages": len(ps), "text": " ".join(sh)}
            for sh, ps in sorted(((sh, ps) for sh, ps in by_shingle.items() if len(ps) > 2), key=lambda x: -len(x[1]))[
                :15
            ]
        ],
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--peers-dir", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--only", nargs="*", help="limit to these corpus names")
    args = ap.parse_args()
    config = tomllib.loads((HERE / "corpora.toml").read_text())
    results = []
    for cfg in config["corpus"]:
        name = cfg["name"]
        if args.only and name not in args.only:
            continue
        root = ensure_checkout(args.peers_dir, cfg["repo"], cfg["url"], cfg["sha"]) if "repo" in cfg else REPO_ROOT
        src_root = (
            ensure_checkout(args.peers_dir, cfg["source_repo"], cfg["source_url"], cfg["source_sha"])
            if "source_repo" in cfg
            else root
        )
        docs_root = root / cfg["docs_root"]
        pages = [
            measure_page(p, rel, classify(rel, cfg["types"]), indented_code=cfg.get("indented_code", False))
            for p in select(docs_root, cfg["include"], cfg["exclude"])
            if (rel := p.relative_to(docs_root).as_posix())
        ]
        dump = args.out / "stripped" / name
        for p in pages:
            target = dump / (p.path + ".txt")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(p.text)
        source_base = src_root / cfg["source_root"]
        src_lines, doc_words = count_source(source_base, cfg["source_include"], cfg["source_exclude"])
        variant = None
        if "source_variant_include" in cfg:
            v_lines, _ = count_source(source_base, cfg["source_variant_include"], cfg["source_exclude"])
            variant = src_lines + v_lines
        summary = summarize(name, pages, cfg, src_lines, doc_words, variant)
        summary["unmapped"] = [p.path for p in pages if p.type == "UNMAPPED"]
        if "overlap_pages" in cfg:
            ref = hassette_reference_docstring_shingles()
            summary["docstring_overlap"] = {
                p.path: {
                    "prose_words": p.prose_words,
                    "shingles_in_docstrings_pct": round(100 * len(p.shingles & ref) / len(p.shingles), 1)
                    if p.shingles
                    else 0,
                }
                for p in pages
                if re.search(cfg["overlap_pages"], p.path)
            }
        summary["page_detail"] = [
            {k: v for k, v in asdict(p).items() if k not in ("shingles", "text", "sentences")} for p in pages
        ]
        results.append(summary)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "results.json").write_text(json.dumps(results, indent=2, default=list))
    print_tables(results)


def print_tables(results: list[dict]) -> None:
    cols = [
        ("corpus", "corpus"),
        ("pages", "pages"),
        ("prose_words", "prose"),
        ("table_words", "table"),
        ("code_lines", "code_ln"),
        ("median_page_words", "med_page"),
        ("median_section_words", "med_sect"),
        ("p90_section_words", "p90_sect"),
        ("sentence_mean", "sent_avg"),
        ("sentences_over_30_pct", "sent>30%"),
        ("filler_per_1k", "filler/1k"),
        ("admonitions_per_1k", "adm/1k"),
        ("shared_shingle_pct", "shared%"),
        ("source_lines", "src_ln"),
        ("prose_words_per_1k_source_lines", "words/1kLOC"),
    ]
    print(" | ".join(h for _, h in cols))
    for r in results:
        print(" | ".join(str(r[k]) for k, _ in cols))
    print()
    for r in results:
        print(
            f"{r['corpus']}: "
            + ", ".join(
                f"{t} {v['pages']}p/{v['prose_words']}w med {v['median_page_words']:.0f}"
                for t, v in r["by_type"].items()
            )
        )
        if r["unmapped"]:
            print(f"  UNMAPPED: {r['unmapped']}")


if __name__ == "__main__":
    main()

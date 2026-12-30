"""`wiki-weaver reweave`: bring an existing wiki in line with its lens and its standing
corrections, from what the wiki already holds.

    detect (code, per planner) -> plan (MODEL, one call per planner with triggers)
      -> plan check (code) -> .wiki/reweave/plan.json + plan.md       [--dry-run stops here]
      -> per item: gather (code) -> build | edit (MODEL) -> apply + verify (code)
           -> commit: page, index line, log entry, history note | once more with findings | hold
      -> lint delta -> record applied (code)

Every function here is deterministic: the three model calls are the box nodes of
pipeline/reweave.dot, whose `rw_*` steps (wiki_weaver.reweave_steps) drive this module.

Planners are pluggable (`Planner`, `PLANNERS`). A planner says what changed since the wiki was
last brought in line (`detect`), gives the plan model its instructions (a file in
data/reweave/), checks the items it gets back (`check`) and records what was applied
(`record`). Shipped: `lens` (lens.md against the last applied lens) and `corrections`
(lens/corrections/*.md against the applied set). Feedback is a later planner on the same
core. Dreaming is not one: `wiki-weaver dream` (wiki_weaver.dream) stands on its own.

`wiki-weaver ingest` starts and watches this: it records the baseline of a wiki that has none
(`mark_applied`) and reports what changed since (`changed_since_baseline`). Only a completed
plan, or `--mark-applied`, moves a baseline that exists.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import statistics
from collections import Counter
from collections.abc import Collection
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from . import checks as ck
from . import ledger as lg
from . import steps as st
from .index_slim import slim_index
from .lens import describe, page_type_for, parse_page_types, type_key
from .lib import (
    NON_PAGE_FILES,
    atomic_write_text,
    contained_file,
    corrections_dir,
    is_valid_slug,
    page_files,
    wiki_work,
)
from .rollover import (
    HISTORY_DIR,
    HISTORY_ITEM_RE,
    _scalar,
    add_sources,
    budget_for,
    has_history,
)
from .sources import FRONTMATTER_RE, normalize_ws, read_text, source_meta, split_frontmatter

STATE_DIR = ".wiki/reweave"
APPLIED_REL = f"{STATE_DIR}/applied.json"
LENS_APPLIED_REL = f"{STATE_DIR}/lens.applied.md"
PLAN_REL = f"{STATE_DIR}/plan.json"
PLAN_MD_REL = f"{STATE_DIR}/plan.md"
LAST_REL = ".wiki/last-reweave.json"
CURRENT = "rw_current.json"  # the item in flight, in .wiki/work/
DATA = Path(__file__).resolve().parent / "data" / "reweave"

MAX_ITEMS_PER_RUN = 25  # items per engine run (the engine bounds its steps): one pass
# Passes per reweave: a cost guard (4 x 25 = 100 items, roughly $130), not a budget. A plan
# that is not finished stops with items pending and says so. Raise it here (and redeploy) for
# a deliberately large lens change; see docs/REWEAVE.md "Long plans".
MAX_PASSES = 4
PART_MAX_PAGES = 40  # an edit call reads at most this many pages' matches...
PART_MAX_CHARS = 150_000  # ...and this many characters of matched lines
EDIT_MAX_PAGES = 200  # an edit item matching more pages is refused as too broad
MATERIAL_MAX_CHARS = 8_000_000  # gathered lines for one new page
EDIT_MAX_SHRINK = 0.15  # edits may remove at most this share of a page's body...
EDIT_MAX_SHRINK_CHARS = 500  # ...or this many characters, whichever is more
EDIT_MAX_GROWTH = 0.10  # edits may add at most this share of a page's body...
EDIT_MAX_GROWTH_CHARS = 800  # ...or this many characters, whichever is more
ATTEMPTS = 2  # one model call, then once more with the findings

PENDING, APPLIED, FAILED, SKIPPED = "pending", "applied", "failed", "skipped"
RUNNABLE = (PENDING, FAILED)
STATUSES = (PENDING, APPLIED, FAILED, SKIPPED)

# plan.json's form. Version 2 (2026-12-14): the plan carries its lint baseline (`lint_baseline`,
# the lint findings when it was made), and its history notes are named for it. A plan of
# another form is not applied: `--replan` makes a new one.
PLAN_VERSION = 2
PLAN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")  # its run dir's name
MADE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
ITEM_ID_RE = {"create": re.compile(r"^c\d+$"), "edit": re.compile(r"^e\d+(?:\.\d+)?$")}
BASE_RE = re.compile(r"^e\d+$")
ONE_LINE_RE = re.compile(r"[\r\n]")
TITLE_BAD_RE = re.compile(r"[\[\]\r\n]")  # an index line is `- [title](file.md)`
REPLAN = "wiki-weaver reweave --dry-run --replan"
NO_REVIEWED_PLAN = (
    "no reviewed plan: reweave applies only a plan made by an earlier `--dry-run`. Run "
    "`wiki-weaver reweave --dry-run`, read .wiki/reweave/plan.md, then run `wiki-weaver reweave` "
    "to apply it (or pass --yes to plan and apply in one run, unreviewed)"
)
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DAY_RE = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)")
ENTRY_DATE_WINDOW = 60  # an entry's own date is in its first characters (as roll-over reads it)
UNDATED = "undated"
CS_HEADING_RE = re.compile(r"^## Current state\b[^\n]*$", re.MULTILINE | re.IGNORECASE)


# ---------------------------------------------------------------- small helpers


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def today() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def jread(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def jwrite(path: Path, data) -> None:
    atomic_write_text(Path(path), json.dumps(data, indent=2, ensure_ascii=False) + "\n", 0o644)


def _short(text: str, n: int) -> str:
    text = normalize_ws(text or "")
    return text if len(text) <= n else text[: n - 1].rstrip() + "\u2026"


def _names(files: list[str], n: int = 12) -> str:
    more = f" (+{len(files) - n} more)" if len(files) > n else ""
    return ", ".join(files[:n]) + more


def safe_name(name, suffix: str = ".md") -> bool:
    """A file name that stays in the directory it is joined to: text with the suffix, no
    separator, no leading dot (so neither `..` nor a hidden file)."""
    return (
        isinstance(name, str)
        and name.endswith(suffix)
        and len(name) > len(suffix)
        and not name.startswith(".")
        and not any(c in name for c in "/\\\x00")
    )


class PlanError(Exception):
    """`.wiki/reweave/plan.json` exists but cannot be applied as it stands."""


class StepStop(Exception):
    """A step stops the run; its message is the reason result.json gives (errored[])."""


# ---------------------------------------------------------------- applied state


def read_state(wiki: Path) -> dict:
    """`.wiki/reweave/applied.json`: the lens sha the wiki is in line with, each applied
    correction's sha, and one row per plan completed or baseline marked. {} when absent."""
    data = jread(Path(wiki) / APPLIED_REL, {})
    return data if isinstance(data, dict) else {}


def write_state(wiki: Path, state: dict) -> None:
    state.setdefault("version", 1)
    jwrite(Path(wiki) / APPLIED_REL, state)


def has_baseline(wiki: Path) -> bool:
    return (Path(wiki) / LENS_APPLIED_REL).is_file()


def applied_lens(wiki: Path) -> str | None:
    p = contained_file(wiki, LENS_APPLIED_REL)
    return read_text(p) if p else None


def lens_text(wiki: Path) -> str:
    p = contained_file(wiki, "lens.md")
    if p is None:
        raise FileNotFoundError("lens.md is missing or resolves outside the corpus")
    return read_text(p)


def current_corrections(wiki: Path) -> dict[str, str]:
    """{file name: sha256} for every standing correction (`lens/corrections/*.md`)."""
    d = corrections_dir(wiki)
    out: dict[str, str] = {}
    for c in sorted(d.glob("*.md")) if d.is_dir() else []:
        safe = contained_file(wiki, Path("lens") / "corrections" / c.name)
        if safe is not None:
            out[c.name] = hashlib.sha256(safe.read_bytes()).hexdigest()
    return out


def unapplied_corrections(current: dict[str, str], state: dict) -> dict[str, str]:
    """{file name: "new" or "changed"} for each of the ``current`` corrections (name to
    sha256) that ``state`` (applied.json) does not record as applied as it stands."""
    done = state.get("corrections")
    done = done if isinstance(done, dict) else {}
    out = {}
    for name, sha in current.items():
        if done.get(name) != sha:
            out[name] = "changed" if name in done else "new"
    return out


LENS_CHANGED = "lens.md changed since the wiki was last brought in line"


def changed_since_baseline(wiki: Path) -> list[str]:
    """Why a reweave is suggested, one line per change: what the planners below would be
    triggered by, compared by sha256 alone, so an ingest can ask on every run. A removed
    correction is no reason (removing one undoes nothing). [] when nothing changed, or when
    there is no baseline."""
    if not has_baseline(wiki):
        return []
    old = applied_lens(wiki)
    out = []
    if old is not None and sha256_text(old) != sha256_text(lens_text(wiki)):
        out.append(LENS_CHANGED)
    changed = unapplied_corrections(current_corrections(wiki), read_state(wiki))
    return out + [f"{kind} correction: {name}" for name, kind in changed.items()]


def mark_applied(
    wiki: Path, run_id: str, how: str = "mark-applied", keep_plan: bool = False
) -> list[str]:
    """Record the current lens and corrections as applied: no model, no page change (an
    ingest does it for a wiki that has no baseline, an owner after a fix made by hand). A
    pending plan is discarded unless ``keep_plan``. Returns the paths written."""
    wiki = Path(wiki)
    text = lens_text(wiki)
    state = read_state(wiki)
    state.update(
        lens_sha256=sha256_text(text),
        corrections=current_corrections(wiki),
    )
    state.setdefault("history", []).append(
        {"at": now_iso(), "run_id": run_id, "how": how, "lens_sha256": sha256_text(text)}
    )
    write_state(wiki, state)
    # last, because it is what has_baseline looks for: a run killed in between leaves no
    # baseline, never one that has lost its corrections
    atomic_write_text(wiki / LENS_APPLIED_REL, text, 0o644)
    paths = [APPLIED_REL, LENS_APPLIED_REL]
    plan = wiki / PLAN_REL
    if plan.exists() and not keep_plan:
        plan.unlink()
        paths.append(PLAN_REL)
    return paths


# ---------------------------------------------------------------- corrections

_LABELS = {
    "what's wrong": "wrong",
    "whats wrong": "wrong",
    "what is wrong": "wrong",
    "fix": "fix",
    "why": "why",
    "pages": "pages",
    "scope": "scope",
}
LABEL_RE = re.compile(
    r"^\s*(?:[-*]\s+)?\**\s*(what'?s wrong|what is wrong|fix|why|pages|scope)\s*\**\s*:\**\s*(.*)$",
    re.IGNORECASE,
)


def parse_correction(text: str) -> dict:
    """A standing correction in the light format - `What's wrong:`, `Fix:`, `Why:`, and
    optional `Pages:` and `Scope:`, matched case-insensitively at line start; a label's value
    runs to the next label or blank line; other text is kept as notes. A file with no labels
    is free-form and taken whole. `missing_why` flags a correction that gives no reason."""
    got: dict[str, list[str]] = {}
    notes: list[str] = []
    cur: str | None = None
    for line in text.replace("\u2019", "'").splitlines():
        m = LABEL_RE.match(line)
        if m:
            cur = _LABELS[m.group(1).lower()]
            got[cur] = [m.group(2).strip()]
        elif not line.strip():
            cur = None
        elif cur:
            got[cur].append(line.strip())
        else:
            notes.append(line.strip())
    val = {k: " ".join(x for x in v if x).strip() for k, v in got.items()}
    pages = [p.strip().strip("`") for p in re.split(r"[,;]", val.get("pages", "")) if p.strip()]
    why = val.get("why", "")
    if not got:
        m = re.search(r"\bWhy\s*:\s*(.+)", text, re.IGNORECASE | re.DOTALL)
        why = normalize_ws(m.group(1)) if m else ""
    return {
        "form": "light" if got else "free",
        "wrong": val.get("wrong", ""),
        "fix": val.get("fix", ""),
        "why": why,
        "pages": [p if p.endswith(".md") else f"{p}.md" for p in pages],
        "scope": val.get("scope", ""),
        "notes": "\n".join(notes) if got else "",
        "missing_why": not why,
    }


# ---------------------------------------------------------------- the planner interface


@dataclass
class Trigger:
    """One change a planner found: what the plan model is asked to handle."""

    planner: str
    key: str  # "lens.md", or a correction's file name
    sha: str  # sha256 of the text the trigger was made for
    title: str  # one line for plan.md
    body: str = ""  # the planner's input for it (a diff, a correction)
    removed: bool = False  # a correction removed since it was applied: listed, not un-applied

    def brief(self) -> dict:
        return {k: v for k, v in asdict(self).items() if k != "body"}


@dataclass
class Ctx:
    """What plan check and the items read about the wiki: the lens now, its page types, and
    every page's frontmatter in brief."""

    wiki: Path
    lens: str
    types: dict
    pages: dict[str, dict] = field(default_factory=dict)  # name -> {title, type, chars, ...}

    @classmethod
    def load(cls, wiki: Path) -> Ctx:
        text = lens_text(wiki)
        return cls(Path(wiki), text, parse_page_types(text), manifest(wiki))

    def type_of(self, name: str) -> str:
        return type_key(str(self.pages.get(name, {}).get("type") or ""))


class Planner:
    """A source of plan items. ``detect`` is code: what changed since the wiki was last
    brought in line (``state`` is applied.json; ``previous_lens`` overrides the applied lens
    text). ``instructions`` names the file in data/reweave/ that tells the plan model what to
    plan. ``check`` refuses an item this planner may not make (None: keep it). ``record``
    marks a completed plan's triggers applied in ``state``."""

    name = ""
    instructions = ""

    def detect(self, wiki: Path, state: dict, previous_lens: str | None) -> list[Trigger]:
        raise NotImplementedError

    def check(self, item: dict, triggers: list[Trigger], ctx: Ctx) -> str | None:
        return None

    def record(self, wiki: Path, state: dict, plan: dict) -> list[str]:
        return []


class LensPlanner(Planner):
    """lens.md against the lens the wiki was last brought in line with."""

    name = "lens"
    instructions = "plan-lens.md"

    def detect(self, wiki: Path, state: dict, previous_lens: str | None) -> list[Trigger]:
        new = lens_text(wiki)
        old = previous_lens if previous_lens is not None else applied_lens(wiki)
        if old is None or sha256_text(old) == sha256_text(new):
            return []
        diff = "".join(
            difflib.unified_diff(
                old.splitlines(keepends=True),
                new.splitlines(keepends=True),
                fromfile="lens.md (last applied)",
                tofile="lens.md (now)",
                n=2,
            )
        )
        body = f"```diff\n{diff}```\n\n" + types_change(old, new)
        return [Trigger(self.name, "lens.md", sha256_text(new), "lens.md changed", body)]

    def check(self, item: dict, triggers: list[Trigger], ctx: Ctx) -> str | None:
        if item.get("trigger") != "lens.md":
            return f"the lens planner's item names trigger {item.get('trigger')!r}, not lens.md"
        return None

    def record(self, wiki: Path, state: dict, plan: dict) -> list[str]:
        state["lens_sha256"] = plan["lens_sha256"]
        atomic_write_text(Path(wiki) / LENS_APPLIED_REL, plan["lens_text"], 0o644)
        return [LENS_APPLIED_REL]


class CorrectionsPlanner(Planner):
    """Standing corrections (lens/corrections/*.md) new or changed since last applied."""

    name = "corrections"
    instructions = "plan-corrections.md"

    def detect(self, wiki: Path, state: dict, previous_lens: str | None) -> list[Trigger]:
        cur = current_corrections(wiki)
        done = state.get("corrections") or {}
        out = []
        for name, kind in unapplied_corrections(cur, state).items():
            text = read_text(Path(wiki) / "lens" / "corrections" / name)
            c = parse_correction(text)
            body = render_correction(name, text, c)
            out.append(Trigger(self.name, name, cur[name], f"correction {kind}: {name}", body))
        for name in sorted(set(done) - set(cur)):
            out.append(
                Trigger(self.name, name, str(done[name]), f"correction removed: {name}", "", True)
            )
        return out

    def check(self, item: dict, triggers: list[Trigger], ctx: Ctx) -> str | None:
        if item.get("kind") == "create":
            return "a correction does not create pages; a new page comes only from a lens line"
        keys = {t.key for t in triggers if not t.removed}
        if item.get("trigger") not in keys:
            return f"names trigger {item.get('trigger')!r}, not one of this run's corrections"
        return None

    def record(self, wiki: Path, state: dict, plan: dict) -> list[str]:
        covered = {
            t["key"]
            for t in plan.get("triggers", [])
            if t.get("planner") == self.name and t.get("covered")
        }
        old = state.get("corrections") or {}
        new: dict[str, str] = {}
        for name, sha in plan.get("corrections", {}).items():
            if name in covered or old.get(name) == sha:
                new[name] = sha
            elif name in old:
                new[name] = old[name]  # not handled: its old version stays the applied one
        new.update(plan.get("generated") or {})
        state["corrections"] = new
        return []


PLANNERS: list[Planner] = [LensPlanner(), CorrectionsPlanner()]


def planner_named(name: str) -> Planner:
    for p in PLANNERS:
        if p.name == name:
            return p
    raise KeyError(name)


def detect_all(wiki: Path, previous_lens: str | None = None) -> list[Trigger]:
    state = read_state(wiki)
    return [t for p in PLANNERS for t in p.detect(Path(wiki), state, previous_lens)]


def types_change(old: str, new: str) -> str:
    """The lens's page types as parsed, old against new: what was added, removed or changed."""
    a = {d["key"]: d for d in describe(parse_page_types(old))}
    b = {d["key"]: d for d in describe(parse_page_types(new))}
    lines = []
    for k in sorted(set(a) | set(b)):
        if k not in a:
            lines.append(f"- added page type: {b[k]['type']} ({b[k]['rule']})")
        elif k not in b:
            lines.append(f"- removed page type: {a[k]['type']}")
        elif a[k] != b[k]:
            lines.append(f"- changed page type {b[k]['type']}: {a[k]} -> {b[k]}")
    return "Page types, as parsed: " + ("\n" + "\n".join(lines) if lines else "unchanged.") + "\n"


def render_correction(name: str, text: str, c: dict) -> str:
    out = [f"File: lens/corrections/{name} ({c['form']} format)\n"]
    if c["form"] == "light":
        for label, key in (("What's wrong", "wrong"), ("Fix", "fix"), ("Why", "why")):
            out.append(f"- {label}: {c[key] or '(not given)'}\n")
        if c["pages"]:
            out.append(f"- Pages: {', '.join(c['pages'])}\n")
        if c["scope"]:
            out.append(f"- Scope: {c['scope']}\n")
        if c["notes"]:
            out.append(f"- Notes: {c['notes']}\n")
    if c["missing_why"]:
        out.append("- (This correction gives no Why.)\n")
    out.append(f"\nAs written:\n\n```\n{text.strip()}\n```\n")
    return "".join(out)


# ---------------------------------------------------------------- the wiki in brief


def manifest(wiki: Path) -> dict[str, dict]:
    """Every page's frontmatter in brief: title, type, size, number of sources, last_updated
    and whether it has history volumes."""
    out = {}
    for p in page_files(wiki):
        text = read_text(p)
        fm = split_frontmatter(text)[0] or {}
        srcs = fm.get("sources") if isinstance(fm.get("sources"), list) else []
        out[p.name] = {
            "title": str(fm.get("title") or p.stem),
            "type": str(fm.get("type") or ""),
            "chars": len(text),
            "sources": len(srcs or []),
            "last_updated": str(fm.get("last_updated") or ""),
            "history": not p.name.startswith("source-") and has_history(text),
        }
    return out


def manifest_lines(ctx: Ctx) -> str:
    hubs = [(n, m) for n, m in ctx.pages.items() if not n.startswith("source-")]
    lines = [
        f"- {n} | title: {m['title']} | type: {m['type'] or '?'} | {m['chars']:,} chars | "
        f"{m['sources']} sources | last_updated: {m['last_updated'] or '?'}"
        + (" | has history volumes" if m["history"] else "")
        + "\n"
        for n, m in hubs
    ]
    n_src = len(ctx.pages) - len(hubs)
    return "".join(lines) + f"\n({n_src} source summary pages, source-*.md, are not listed.)\n"


def source_date(wiki: Path, name: str) -> str:
    """A source's date: from `_sources/<name>` when the job has it, else from its name."""
    p = contained_file(wiki, Path("_sources") / name)
    meta = source_meta(p) if p is not None else source_meta(Path(name), text="")
    d = str(meta.get("date") or "")[:10]
    return d if DATE_RE.match(d) else ""


def source_text_counts(wiki: Path) -> tuple[int, int]:
    """(sources whose text this job carries, sources the ledger knows). A quote is checked
    against its source's text, so a new page needs that text in the job."""
    return len(lg.source_versions(wiki)), len(lg.known_sources(wiki))


def no_source_text(have: int, known: int) -> str:
    """Why a create item is refused in a job without source text (`have` is 0)."""
    return (
        f"no source text: _sources/ holds the text of {have} of the {known} sources the ledger "
        "lists, so a new page's quotes cannot be checked against what they quote. Ship "
        "_sources/ with the job, or set the item's status to skipped in .wiki/reweave/plan.json"
    )


NOT_VERIFIABLE = "not verifiable"  # check_citations: a quote whose source text is not here


def gate_lint(wiki: Path) -> list[str]:
    """The lint findings reweave's run-level gate compares, sorted: `wiki-weaver lint`'s over
    the whole wiki, except quotes from sources the ledger knows whose text this job does not
    carry (no reweave write can add one: a new quote must be found in its source's text). A
    plan keeps these from when it was made (`lint_baseline`); its record compares against
    them, however many runs the plan takes."""
    errs, _ = ck.lint_errors(Path(wiki), known=lg.known_sources(wiki))
    return sorted(e for e in errs if NOT_VERIFIABLE not in e)


# ---------------------------------------------------------------- patterns and matches


def compile_patterns(patterns) -> list[re.Pattern]:
    if not isinstance(patterns, list) or not patterns:
        raise ValueError("no patterns")
    out = []
    for p in patterns:
        if not isinstance(p, str) or not p.strip():
            raise ValueError(f"empty or non-text pattern: {p!r}")
        try:
            out.append(re.compile(p))
        except re.error as e:
            raise ValueError(f"pattern {p!r} does not compile: {e}") from None
        if out[-1].search("") is not None:
            raise ValueError(f"pattern {p!r} matches the empty string")
    return out


def _outside_citations(line: str, rxs: list[re.Pattern]) -> bool:
    """A match on ``line`` that is not inside a `[sN: "..."]` citation."""
    spans = [(c.start(), c.end()) for c in ck.CITE_RE.finditer(line)]
    for rx in rxs:
        for m in rx.finditer(line):
            if not any(a <= m.start() < b for a, b in spans):
                return True
    return False


def page_hits(text: str, rxs: list[re.Pattern]) -> list[tuple[int, str]]:
    """(line number, line) for each body line where a pattern matches outside citations. A line
    of the `## History` list is code's, with the summary a dream puts beside a volume: an edit
    there fails the History check, so it is never one."""
    m = FRONTMATTER_RE.match(text)
    skip = text[: m.end()].count("\n") if m else 0
    out = []
    for i, line in enumerate(text.split("\n"), 1):
        if i > skip and not HISTORY_ITEM_RE.match(line) and _outside_citations(line, rxs):
            out.append((i, line))
    return out


def live_page(wiki: Path, name) -> Path | None:
    """``name`` as a page at the corpus root that an edit may change: a regular file, never
    a link and never index.md, log.md, lens.md or READING.md. None otherwise."""
    if not safe_name(name) or name in NON_PAGE_FILES:
        return None
    p = Path(wiki) / name
    return p if p.is_file() and not p.is_symlink() else None


def edit_hits(
    wiki: Path, rxs: list[re.Pattern], ctx: Ctx, pages=None, types=None
) -> dict[str, list[tuple[int, str]]]:
    """The live pages (never history/) an edit may touch, with their matching lines:
    ``pages`` and ``types`` narrow the set when given."""
    keys = {type_key(t) for t in types or []}
    names = list(pages) if pages else list(ctx.pages)
    out = {}
    for name in names:
        if keys and ctx.type_of(name) not in keys:
            continue
        p = live_page(wiki, name)
        if p is None:
            continue
        hits = page_hits(read_text(p), rxs)
        if hits:
            out[name] = hits
    return out


def history_hits(wiki: Path, rxs: list[re.Pattern]) -> tuple[int, int]:
    """(matching lines, volumes) in history/: what a history note stands for."""
    lines = vols = 0
    for f in sorted((Path(wiki) / HISTORY_DIR).glob("*.md")):
        n = len(page_hits(read_text(f), rxs))
        lines += n
        vols += bool(n)
    return lines, vols


def split_parts(hits: dict[str, list[tuple[int, str]]]) -> list[list[str]]:
    """Pages in parts of at most PART_MAX_PAGES pages and PART_MAX_CHARS characters of
    matched lines: one edit call each. Topic and person pages first, then source pages."""
    order = sorted(hits, key=lambda n: (n.startswith("source-"), n))
    parts: list[list[str]] = []
    cur: list[str] = []
    size = 0
    for name in order:
        n = sum(len(line) + 12 for _, line in hits[name]) + len(name) + 8
        if cur and (len(cur) >= PART_MAX_PAGES or size + n > PART_MAX_CHARS):
            parts.append(cur)
            cur, size = [], 0
        cur.append(name)
        size += n
    if cur:
        parts.append(cur)
    return parts


# ---------------------------------------------------------------- plan check


def near_duplicate(slug: str, title: str, tkey: str, ctx: Ctx) -> str | None:
    """An existing page of the same type that a new page would likely duplicate: the same
    title, or one slug a hyphen-prefix of the other (`brian.md` blocks `brian-krabach.md`)."""
    want = normalize_ws(title).casefold()
    for name, m in ctx.pages.items():
        if name.startswith("source-") or type_key(m["type"]) != tkey:
            continue
        stem = name[:-3]
        if normalize_ws(m["title"]).casefold() == want:
            return name
        if stem == slug or slug.startswith(stem + "-") or stem.startswith(slug + "-"):
            return name
    return None


def frontmatter_type(tkey: str, pt, ctx: Ctx) -> str:
    """The `type:` a new page of this type carries: the one its siblings use, else the
    lens's type name."""
    seen = Counter(
        m["type"] for m in ctx.pages.values() if m["type"] and type_key(m["type"]) == tkey
    )
    return seen.most_common(1)[0][0] if seen else pt.name


def _str_list(v) -> list[str]:
    return [str(x).strip() for x in v if str(x).strip()] if isinstance(v, list) else []


def clean_title(title: str) -> str:
    """A page title as index.md and the frontmatter can carry it: one line, square brackets
    turned to round ones (an index line is `- [title](file.md)`)."""
    return normalize_ws(title).replace("[", "(").replace("]", ")")


def check_create(item: dict, ctx: Ctx) -> str | None:
    slug = str(item.get("slug") or "").strip().removesuffix(".md")
    item["slug"] = slug
    if not is_valid_slug(slug) or slug.startswith("source-"):
        return f"slug {slug!r} is not a valid page name"
    if (ctx.wiki / f"{slug}.md").exists() or (ctx.wiki / f"{slug}.md").is_symlink():
        return f"{slug}.md already exists"
    pt = page_type_for(ctx.types, item.get("type"))
    if pt is None:
        return f"type {item.get('type')!r} is not a page type the lens names"
    title = clean_title(str(item.get("title") or ""))
    if not title:
        return "no title"
    because = normalize_ws(str(item.get("because") or ""))
    if not because or because not in normalize_ws(ctx.lens):
        return "`because` is not text the lens has (it must quote the lens line that calls for the page)"
    tkey = type_key(pt.name)
    dup = near_duplicate(slug, title, tkey, ctx)
    if dup and not item.get("duplicate_ok"):
        return (
            f"likely duplicate of {dup} ({ctx.pages[dup]['title']}); to keep it, set "
            '"duplicate_ok": true on the item in .wiki/reweave/plan.json and run again'
        )
    item.update(title=title, type_key=tkey, fm_type=frontmatter_type(tkey, pt, ctx))
    return None


def check_edit(item: dict, ctx: Ctx) -> str | None:
    pages = _str_list(item.get("pages"))
    bad = [
        p
        for p in pages
        if "/" in p or not p.endswith(".md") or p in NON_PAGE_FILES or p not in ctx.pages
    ]
    if pages and len(bad) == len(pages):
        return f"none of its pages is a live page of the wiki: {_names(bad)}"
    item["pages"] = [p for p in pages if p not in bad]
    if bad:
        item.setdefault("notes", "")
        item["notes"] = (item["notes"] + f" Pages dropped (not live pages): {_names(bad)}.").strip()
    item["types"] = _str_list(item.get("types"))
    if not str(item.get("instruction") or "").strip():
        return "no instruction for the editor"
    return None


def correction_pages(wiki: Path, name) -> list[str]:
    """The `Pages:` of the standing correction ``name`` ([] when it names none, or when
    ``name`` is not a correction file of this wiki)."""
    if not safe_name(name):
        return []
    p = contained_file(wiki, Path("lens") / "corrections" / name)
    return parse_correction(read_text(p))["pages"] if p is not None else []


def scope_to_correction(item: dict, ctx: Ctx) -> str | None:
    """A correction that names `Pages:` bounds its edit to them: the item keeps the pages it
    names that are among them, or all of them when it names none. The reason to drop it
    when no live page is left; None to keep it."""
    scope = correction_pages(ctx.wiki, item["trigger"])
    if not scope:
        return None
    named = item.get("pages") or []
    outside = [p for p in named if p not in scope]
    if outside:
        item["notes"] = (
            str(item.get("notes") or "")
            + f" Pages outside its correction's Pages: dropped: {_names(outside)}."
        ).strip()
    item["pages"] = [p for p in ([p for p in named if p in scope] or scope) if p in ctx.pages]
    if named and not [p for p in named if p in scope]:
        return f"none of its pages is in its correction's Pages: ({', '.join(scope)})"
    if not item["pages"]:
        return f"its correction's Pages: ({', '.join(scope)}) names no live page of the wiki"
    return None


NOTHING_TO_CHANGE = "nothing to change: its patterns match nothing on the live pages in its scope"


def check_items(
    raw: list[dict], triggers: list[Trigger], ctx: Ctx
) -> tuple[list[dict], list[dict]]:
    """Plan check: each item the plan model proposed is kept (normalized, with its matches
    counted and an edit split into parts) or dropped with the reason. Creates first."""
    kept: list[dict] = []
    dropped: list[dict] = []
    by_planner: dict[str, list[Trigger]] = {}
    for t in triggers:
        by_planner.setdefault(t.planner, []).append(t)
    for item in raw:
        why = _check_one(item, by_planner, ctx)
        if why == NOTHING_TO_CHANGE:
            # already in line: a no_change for its trigger, so the trigger counts as handled
            dropped.append({"item": item, "reason": why, "no_change": True})
        elif why:
            dropped.append({"item": item, "reason": why})
        else:
            kept.append(item)
    creates = [i for i in kept if i["kind"] == "create"]
    edits = [i for i in kept if i["kind"] == "edit"]
    out = []
    for n, item in enumerate(creates, 1):
        item.update(id=f"c{n}", status=PENDING, attempts=0)
        out.append(item)
    for n, item in enumerate(edits, 1):
        parts = item.pop("_parts")
        for k, pages in enumerate(parts, 1):
            part = {**item, "id": f"e{n}" if len(parts) == 1 else f"e{n}.{k}", "base": f"e{n}"}
            part.update(
                part=[k, len(parts)],
                part_pages=pages,
                hits=sum(item["_hits"].get(p, 0) for p in pages),
                status=PENDING,
                attempts=0,
            )
            part.pop("_hits", None)
            out.append(part)
    return out, dropped


def _check_one(item: dict, by_planner: dict[str, list[Trigger]], ctx: Ctx) -> str | None:
    if not isinstance(item, dict):
        return "not an object"
    kind = item.get("kind")
    if kind not in ("create", "edit"):
        return f"kind {kind!r} is neither create nor edit"
    planner = planner_named(str(item.get("planner") or ""))
    mine = by_planner.get(planner.name, [])
    live = [t for t in mine if not t.removed]
    if not item.get("trigger") and len(live) == 1:
        item["trigger"] = live[0].key
    try:
        rxs = compile_patterns(item.get("patterns"))
    except ValueError as e:
        return str(e)
    item["patterns"] = [rx.pattern for rx in rxs]
    item["why"] = normalize_ws(str(item.get("why") or ""))
    why = planner.check(item, mine, ctx)
    if why:
        return why
    if kind == "create":
        return check_create(item, ctx)
    why = check_edit(item, ctx)
    if why:
        return why
    if planner.name == "corrections":
        why = scope_to_correction(item, ctx)
        if why:
            return why
    hits = edit_hits(ctx.wiki, rxs, ctx, item["pages"] or None, item["types"] or None)
    hlines, hvols = history_hits(ctx.wiki, rxs)
    item.update(history_hits=hlines, history_volumes=hvols)
    note = str(item.get("history_note") or "").strip()
    if not hits and not (note and hlines and planner.name == "lens"):
        return NOTHING_TO_CHANGE
    if len(hits) > EDIT_MAX_PAGES:
        return (
            f"too broad: matches {len(hits)} pages (at most {EDIT_MAX_PAGES}); narrow the patterns"
        )
    item["_parts"] = split_parts(hits) or [[]]
    item["_hits"] = {p: len(h) for p, h in hits.items()}
    item["matched_pages"] = len(hits)
    return None


def take_items(raw, planner: Planner) -> tuple[list[dict], list[dict], str | None]:
    """The plan model's plan_items.json for one planner: (items, no_change, problem)."""
    if not isinstance(raw, dict) or not isinstance(raw.get("items", []), list):
        return [], [], 'plan_items.json is not an object with an "items" list'
    items = [dict(i, planner=planner.name) for i in raw.get("items", []) if isinstance(i, dict)]
    nc = raw.get("no_change") or []
    no_change = [
        {
            "planner": planner.name,
            "trigger": str(x.get("trigger") or ""),
            "what": str(x.get("what") or ""),
            "why": str(x.get("why") or ""),
        }
        for x in (nc if isinstance(nc, list) else [])
        if isinstance(x, dict)
    ]
    return items, no_change, None


def coverage(triggers: list[Trigger], items: list[dict], no_change: list[dict], ran: set[str]):
    """Each trigger with whether the plan covers it: the lens once its planner ran; a
    correction by a kept item or a no_change entry naming it; a removed correction always
    (listed, not un-applied)."""
    out = []
    named = {i.get("trigger") for i in items} | {n.get("trigger") for n in no_change}
    for t in triggers:
        if t.removed:
            covered = True
        elif t.planner == "lens":
            covered = t.planner in ran
        else:
            covered = t.key in named
        out.append({**t.brief(), "covered": covered})
    return out


# ---------------------------------------------------------------- plan.json / plan.md


def load_plan(wiki: Path) -> dict | None:
    """The pending plan, or None when there is none. A plan.json that exists but cannot be
    read, does not parse, or fails plan_problems raises PlanError: a plan under review is
    never taken for "no plan" and replaced. It fails closed; `--replan` discards it."""
    p = Path(wiki) / PLAN_REL
    if not p.exists() and not p.is_symlink():
        return None
    if p.is_symlink() or not p.is_file():
        raise PlanError(f"{PLAN_REL} is not a regular file")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as e:
        raise PlanError(f"{PLAN_REL} cannot be read: {e}") from None
    except ValueError as e:
        raise PlanError(f"{PLAN_REL} does not parse as JSON ({e})") from None
    problems = plan_problems(Path(wiki), data)
    if problems:
        raise PlanError(f"{PLAN_REL} cannot be applied as it stands: " + "; ".join(problems))
    return data


def plan_or_none(wiki: Path) -> dict | None:
    """load_plan for reporting: None when there is no plan or it cannot be loaded."""
    try:
        return load_plan(wiki)
    except PlanError:
        return None


def plan_error_message(e: PlanError) -> str:
    return (
        f"{e}. Nothing was applied and nothing was planned in its place. Fix "
        f".wiki/reweave/plan.json by hand (.wiki/reweave/plan.md shows the plan as it was made), "
        f"or run `{REPLAN}` to discard it and plan again"
    )


def save_plan(wiki: Path, plan: dict) -> None:
    jwrite(Path(wiki) / PLAN_REL, plan)


def plan_problems(wiki: Path, plan) -> list[str]:
    """Why a plan.json, which a person may edit by hand, cannot be applied as it stands: its
    form and version, its hashes, its lint baseline and every item (item_problems). Nothing
    in it may name a file outside the wiki. [] when it can be applied."""
    if not isinstance(plan, dict):
        return ["it is not a JSON object"]
    out = []
    if plan.get("version") != PLAN_VERSION:
        out.append(
            f"version {plan.get('version')!r} is not {PLAN_VERSION}, the plan form this "
            "wiki-weaver applies"
        )
    for key, rx, form in (
        ("plan_id", PLAN_ID_RE, "a run id like reweave-20261214T120000.000000Z"),
        ("made", MADE_RE, "a UTC time like 2026-12-14T12:00:00Z"),
        ("lens_sha256", SHA_RE, "a sha256"),
    ):
        if not isinstance(plan.get(key), str) or not rx.match(plan[key]):
            out.append(f"{key} {plan.get(key)!r} is not {form}")
    text = plan.get("lens_text")
    if not isinstance(text, str) or sha256_text(text) != plan.get("lens_sha256"):
        out.append("lens_text is not the text lens_sha256 names")
    for key, d in (
        ("corrections", plan.get("corrections")),
        ("generated", plan.get("generated", {})),
    ):
        if not isinstance(d, dict) or not all(
            safe_name(k) and isinstance(v, str) and SHA_RE.match(v) for k, v in d.items()
        ):
            out.append(f"{key} is not a map of correction file names to sha256")
    for key in ("triggers", "dropped", "no_change"):
        if not isinstance(plan.get(key, []), list):
            out.append(f"{key} is not a list")
    lint = plan.get("lint_baseline")
    if not isinstance(lint, list) or not all(isinstance(x, str) for x in lint):
        out.append(
            "no lint baseline (lint_baseline: the lint findings when the plan was made); a plan "
            "made by an earlier wiki-weaver has none"
        )
    notes = plan.get("notes", [])
    if not isinstance(notes, list) or not all(
        isinstance(n, dict) and safe_name(n.get("file")) for n in notes
    ):
        out.append("notes is not a list of history notes in lens/corrections/")
    items = plan.get("items")
    if not isinstance(items, list):
        return [*out, "items is not a list"]
    seen: set[str] = set()
    for n, item in enumerate(items, 1):
        out += item_problems(Path(wiki), item, n, seen)
    return out


def item_problems(wiki: Path, item, n: int, seen: set[str]) -> list[str]:
    """Why one plan item cannot run as it stands: its id, kind, status, planner, trigger and
    patterns, then what its kind needs (_create_problems, _edit_problems)."""
    if not isinstance(item, dict):
        return [f"item {n} is not an object"]
    iid, kind, status = item.get("id"), item.get("kind"), item.get("status")
    where = f"item {iid}" if isinstance(iid, str) and iid else f"item {n}"
    if kind not in ITEM_ID_RE:
        return [f"{where}: kind {kind!r} is neither create nor edit"]
    out = []
    if not isinstance(iid, str) or not ITEM_ID_RE[kind].match(iid):
        out.append(f"{where}: id {iid!r} is not a {kind} item's id")
    elif iid in seen:
        out.append(f"{where}: its id is used twice")
    else:
        seen.add(iid)
    if status not in STATUSES:
        out.append(
            f"{where}: status {status!r} is not one of {', '.join(STATUSES)} (to leave an item "
            'out, set "skipped")'
        )
    if item.get("planner") not in {p.name for p in PLANNERS}:
        out.append(f"{where}: planner {item.get('planner')!r} is not one this wiki-weaver has")
    if item.get("trigger") != "lens.md" and not safe_name(item.get("trigger")):
        out.append(
            f"{where}: trigger {item.get('trigger')!r} is neither lens.md nor a file in "
            "lens/corrections/"
        )
    try:
        compile_patterns(item.get("patterns"))
    except ValueError as e:
        out.append(f"{where}: {e}")
    check = _create_problems if kind == "create" else _edit_problems
    return out + [f"{where}: {x}" for x in check(wiki, item, status in RUNNABLE)]


def _create_problems(wiki: Path, item: dict, runnable: bool) -> list[str]:
    """A create's slug (a page name at the root, never a link) and its one-line title, type
    and frontmatter type."""
    out = []
    slug = item.get("slug")
    if not isinstance(slug, str) or not is_valid_slug(slug) or slug.startswith("source-"):
        out.append(f"slug {slug!r} is not a page name at the wiki root")
    elif runnable and (wiki / f"{slug}.md").is_symlink():
        out.append(f"slug {slug!r} names a symbolic link")
    title = item.get("title")
    if not isinstance(title, str) or not title.strip() or TITLE_BAD_RE.search(title):
        out.append(f"title {title!r} is empty or holds [, ] or a line break")
    for k in ("type", "type_key", "fm_type", "because"):
        v = item.get(k)
        if not isinstance(v, str) or not v.strip() or (k != "because" and ONE_LINE_RE.search(v)):
            out.append(f"{k} {v!r} is not one line of text")
    return out


def _edit_problems(wiki: Path, item: dict, runnable: bool) -> list[str]:
    """An edit's base and instruction, and its pages: pages at the root, never links, and
    within its correction's `Pages:`."""
    out = []
    iid, base = item.get("id"), item.get("base")
    if (
        not isinstance(base, str)
        or not BASE_RE.match(base)
        or (isinstance(iid, str) and iid != base and not iid.startswith(base + "."))
    ):
        out.append(f"base {base!r} is not its edit's id (e<n>)")
    if not isinstance(item.get("instruction"), str) or not item["instruction"].strip():
        out.append("no instruction")
    pages = item.get("part_pages")
    if not isinstance(pages, list):
        return [*out, "part_pages is not a list"]
    bad = [str(p) for p in pages if not safe_name(p) or p in NON_PAGE_FILES]
    if bad:
        out.append(f"part_pages names files that are not pages at the wiki root: {_names(bad)}")
    if not runnable:
        return out
    links = [p for p in pages if str(p) not in bad and (wiki / p).is_symlink()]
    if links:
        out.append(f"part_pages names symbolic links: {_names(links)}")
    scope = (
        correction_pages(wiki, item.get("trigger")) if item.get("planner") == "corrections" else []
    )
    outside = [str(p) for p in pages if scope and p not in scope]
    if outside:
        out.append(
            f"part_pages lie outside its correction's Pages: ({', '.join(scope)}): "
            f"{_names(outside)}"
        )
    return out


def stale_reasons(wiki: Path, plan: dict) -> list[str]:
    """What changed since the pending plan was made: lens.md, or a standing correction
    added, changed or removed (the plan's own history notes aside). [] when it runs as
    reviewed."""
    out = []
    if plan.get("lens_sha256") != sha256_text(lens_text(wiki)):
        out.append("lens.md changed")
    gen = set(plan.get("generated") or {})
    now = {k: v for k, v in current_corrections(wiki).items() if k not in gen}
    was = plan.get("corrections") or {}
    for name in sorted(set(now) | set(was)):
        if name not in was:
            out.append(f"correction {name} added")
        elif name not in now:
            out.append(f"correction {name} removed")
        elif now[name] != was[name]:
            out.append(f"correction {name} changed")
    return out


def plan_matches(wiki: Path, plan: dict) -> bool:
    """The pending plan was made for the lens and the corrections as they are now (its own
    generated history notes aside): it runs as reviewed."""
    return not stale_reasons(wiki, plan)


def stale_message(plan: dict, reasons: list[str]) -> str:
    applied = plan_counts(plan)["applied"]
    kept = f" Its {applied} applied item(s) stay applied." if applied else ""
    return (
        f"the pending plan {plan.get('plan_id')} ({PLAN_REL}) was made for another lens or other "
        f"corrections ({'; '.join(reasons)}): it is not applied, and nothing is planned in its "
        f"place.{kept} Run `{REPLAN}` to plan again for the lens and corrections as they are "
        "now (read .wiki/reweave/plan.md, then run `wiki-weaver reweave`), or put back the lens "
        "and corrections it was made for"
    )


def plan_counts(plan: dict) -> dict[str, int]:
    c = Counter(i.get("status") for i in plan.get("items", []))
    return {
        "items": len(plan.get("items", [])),
        "applied": c[APPLIED],
        "failed": c[FAILED],
        "skipped": c[SKIPPED],
        "pending": c[PENDING],
        "dropped": len(plan.get("dropped", [])),
    }


def items_left(plan: dict, tried: Collection[str]) -> list[dict]:
    """The items a run has still to try, creates first: the pending ones, and those that
    failed in an earlier run. ``tried`` holds the ids it has tried: it tries each once."""
    left = [i for i in plan["items"] if i["status"] in RUNNABLE and i["id"] not in tried]
    return sorted(left, key=lambda i: i["kind"] != "create")


def plan_complete(plan: dict) -> bool:
    return all(i.get("status") in (APPLIED, SKIPPED) for i in plan.get("items", []))


def _trigger_label(plan: dict, key: str) -> str:
    return "lens.md changed" if key == "lens.md" else f'correction "{key}"'


def render_plan_md(plan: dict, note: str = "") -> str:
    c = plan_counts(plan)
    out = [
        f"# Reweave plan {plan['plan_id']}\n\n",
        (
            f"Made {plan['made']} for lens.md sha256 {plan['lens_sha256'][:12]} "
            f"(last applied: {(plan.get('baseline_lens_sha256') or 'none')[:12]}).\n\n"
        ),
        (
            f"**Status ({now_iso()}):** {c['items']} items: {c['applied']} applied, {c['failed']} "
            f"failed, {c['skipped']} skipped, {c['pending']} pending; {c['dropped']} dropped by plan "
            "check."
        ),
        f" {note}" if note else "",
        "\n\n## What changed\n\n",
    ]
    for t in plan.get("triggers", []):
        cov = "" if t.get("covered") else " - **not covered by the plan: stays unapplied**"
        out.append(f"### {t['title']}{cov}\n\n")
        if t.get("removed"):
            out.append("Removed since it was applied. Removing a correction undoes nothing.\n\n")
        elif t.get("body"):
            out.append(t["body"].rstrip() + "\n\n")
    out.append("## Items\n\n| id | kind | status | page(s) | trigger |\n|---|---|---|---|---|\n")
    for i in plan.get("items", []):
        what = (
            f"{i['slug']}.md"
            if i["kind"] == "create"
            else f"{len(i.get('part_pages') or [])} pages, {i.get('hits', 0)} matching lines"
        )
        out.append(f"| {i['id']} | {i['kind']} | {i['status']} | {what} | {i.get('trigger')} |\n")
    for i in plan.get("items", []):
        out.append("\n" + _item_md(i))
    if plan.get("dropped"):
        out.append("\n## Dropped by plan check\n\n")
        for d in plan["dropped"]:
            it = d.get("item") or {}
            name = it.get("slug") or _short(str(it.get("instruction") or ""), 80)
            out.append(f"- {it.get('kind', '?')} {name}: {d['reason']}\n")
    if plan.get("no_change"):
        out.append("\n## Needs nothing on existing pages\n\n")
        for n in plan["no_change"]:
            out.append(f"- ({n.get('trigger')}) {n.get('what')}: {n.get('why')}\n")
    out.append(
        "\n## How to apply\n\nRun `wiki-weaver reweave` (without `--dry-run`): it applies this "
        "plan as it stands, and only while lens.md and lens/corrections/ are as they were when "
        "it was made. To leave an item out, set its `status` to `skipped` with a `reason` in "
        "`.wiki/reweave/plan.json`: a skipped item is never applied. To keep a dropped "
        'near-duplicate, set `"duplicate_ok": true` on it there. A plan.json that does not '
        "parse, names a status other than pending, applied, failed or skipped, or names a file "
        "outside the wiki stops the run, and so does a change to the lens or the corrections "
        f"after the plan was made: nothing is applied and nothing is planned in its place. "
        f"`{REPLAN}` discards the plan and plans again. The run records the lens and corrections "
        "as applied only when every item is applied or skipped and `wiki-weaver lint` finds no "
        "error the wiki did not have when the plan was made.\n"
    )
    return "".join(out)


def _item_md(i: dict) -> str:
    head = f"### {i['id']} \u00b7 {i['kind']}"
    if i["kind"] == "create":
        head += f' {i["slug"]}.md ({i.get("fm_type") or i.get("type")}, "{i.get("title")}")'
    elif i.get("part") and i["part"][1] > 1:
        head += f" (part {i['part'][0]} of {i['part'][1]})"
    lines = [f"{head} \u00b7 {i['status']}\n\n", f"- Trigger: {i.get('trigger')}\n"]
    if i.get("why"):
        lines.append(f"- Why: {i['why']}\n")
    if i["kind"] == "create":
        lines.append(f'- The lens says: "{_short(i.get("because", ""), 300)}"\n')
    else:
        lines.append(f"- Instruction: {i.get('instruction')}\n")
        pages = i.get("part_pages") or []
        if pages:
            lines.append(f"- Pages ({len(pages)}): {_names(pages, 50)}\n")
        if i.get("history_hits"):
            note = " (standing correction planned)" if i.get("history_note") else ""
            lines.append(
                f"- history/: {i['history_hits']} matching lines in {i.get('history_volumes')} "
                f"volumes, never edited{note}\n"
            )
    lines.append(f"- Patterns: {', '.join(f'`{p}`' for p in i.get('patterns', []))}\n")
    if i.get("notes"):
        lines.append(f"- Notes: {i['notes']}\n")
    if i.get("reason"):
        lines.append(f"- Reason: {i['reason']}\n")
    res = i.get("result") or {}
    if res.get("summary"):
        lines.append(f"- Result: {res['summary']}\n")
    lines += _result_notes(res)
    if res.get("skipped"):
        lines.append(
            "- Skipped by the guards:\n"
            + "".join(f"  - {skipped_line(r)}\n" for r in res["skipped"])
        )
    if i.get("findings"):
        lines.append("- Findings:\n" + "".join(f"  - {f}\n" for f in i["findings"][:10]))
    return "".join(lines)


def _result_notes(res: dict) -> list[str]:
    """What an applied item left for a person to look at: the months of its material a new
    page cites nothing from, and matching lines its editor neither replaced nor kept."""
    out = []
    if res.get("months_not_cited"):
        months = ", ".join(f"{m} ({n} citations)" for m, n in res["months_not_cited"])
        out.append(f"- Months of the material the page cites nothing from: {months}\n")
    if res.get("unaddressed"):
        shown = ", ".join(res.get("unaddressed_lines") or [])
        out.append(f"- Matching lines left with no decision ({res['unaddressed']}): {shown}\n")
    return out


# ---------------------------------------------------------------- item input


def lens_type_block(lens: str, tkey: str) -> str:
    """The lens's bullet for a page type, with its attribute lines."""
    out, inside, grab = [], False, False
    for line in lens.splitlines():
        if line.startswith("## "):
            inside = line[3:].strip().lower() == "page types"
            grab = False
            continue
        if not inside:
            continue
        m = re.match(r"^[-*]\s+\**\s*([A-Za-z][A-Za-z \-]*?)\s*\**\s*(?::|\s-\s|\s\u2014\s)", line)
        if m:
            grab = type_key(m.group(1)) == tkey
        if grab and line.strip():
            out.append(line)
    return "\n".join(out) or "(the lens says nothing more about this type)"


def style_page(ctx: Ctx, tkey: str) -> str | None:
    """A page of the type to follow for shape: one without history volumes, of median size."""
    same = [
        (m["chars"], n)
        for n, m in ctx.pages.items()
        if not n.startswith("source-") and type_key(m["type"]) == tkey
    ]
    plain = [x for x in same if not ctx.pages[x[1]]["history"]] or same
    if not plain:
        return None
    mid = statistics.median(c for c, _ in plain)
    return min(plain, key=lambda x: (abs(x[0] - mid), x[1]))[1]


def corrections_text(wiki: Path, extra: list[tuple[str, str]] | None = None) -> str:
    out = []
    for name in current_corrections(wiki):
        out.append(f"## {name}\n{read_text(Path(wiki) / 'lens' / 'corrections' / name).strip()}\n")
    for name, text in extra or []:
        out.append(f"## {name} (this plan adds it)\n{text.strip()}\n")
    return "\n".join(out) or "(none)\n"


@dataclass
class Material:
    """What gather found for a new page. ``text`` is material.txt: the matching lines in date
    order under one `# YYYY-MM` heading per month. ``months`` is {month: [lines kept, lines
    found]}, ``top`` the files most of a month's lines come from, ``cited`` the material's
    citations counted by the month of their source (what the breadth check weighs)."""

    text: str
    lines: int
    files: int
    cut: bool
    months: dict[str, list[int]] = field(default_factory=dict)
    top: dict[str, list[tuple[str, int]]] = field(default_factory=dict)
    cited: dict[str, int] = field(default_factory=dict)


class SourceDates:
    """Source id -> its date (YYYY-MM-DD, or ""), read once per source."""

    def __init__(self, wiki: Path, known: dict[int, str] | None = None):
        self.wiki = Path(wiki)
        self.known = lg.known_sources(wiki) if known is None else known
        self._by_file: dict[str, str] = {}

    def __call__(self, sid: int) -> str:
        name = self.known.get(sid)
        if not name:
            return ""
        if name not in self._by_file:
            self._by_file[name] = source_date(self.wiki, name)
        return self._by_file[name]


def line_date(rel: str, line: str, cited: list[str]) -> str:
    """A material line's date: the date that opens it (an entry's own date, as roll-over
    reads it), else the latest date of the sources it cites, else the first date in its
    file's name; "" when none."""
    m = DAY_RE.search(line[:ENTRY_DATE_WINDOW])
    if m:
        return m.group(1)
    if cited:
        return max(cited)
    m = DAY_RE.search(Path(rel).name)
    return m.group(1) if m else ""


def fair_shares(sizes: dict[str, int], cap: int) -> dict[str, int]:
    """Characters each month may keep under ``cap``: an equal share, a month that needs less
    leaving the rest to the others, so a cut thins every month instead of dropping the oldest."""
    out: dict[str, int] = {}
    left, todo = cap, sorted(sizes, key=lambda k: sizes[k])
    while todo:
        share = left // len(todo)
        if sizes[todo[0]] > share:
            out.update({k: share for k in todo})
            break
        k = todo.pop(0)
        out[k] = sizes[k]
        left -= sizes[k]
    return out


def gather_material(
    wiki: Path, rxs: list[re.Pattern], with_sources: bool, dates: SourceDates | None = None
) -> Material:
    """Every line on root pages (hubs and source summaries), history volumes (and with
    --sources, raw sources) that a pattern matches, as `file:line: text`, in date order: the
    whole period the wiki holds, oldest first, one `# YYYY-MM` heading per month (undated
    lines last). Over MATERIAL_MAX_CHARS each month keeps an equal share, so breadth across
    time survives a cut."""
    wiki = Path(wiki)
    dates = dates or SourceDates(wiki)
    files = page_files(wiki) + sorted((wiki / HISTORY_DIR).glob("*.md"))
    if with_sources:
        files += sorted(p for p in (wiki / "_sources").glob("*") if p.is_file())
    found: list[tuple[str, str, int, str]] = []  # (date, file, line number, row)
    cited: Counter = Counter()
    for f in files:
        rel = f.relative_to(wiki).as_posix()
        for i, line in enumerate(read_text(f).split("\n"), 1):
            if not any(rx.search(line) for rx in rxs):
                continue
            ids = {int(c.group(1)) for c in ck.CITE_RE.finditer(line)}
            when = sorted(d for d in (dates(s) for s in ids) if d)
            cited.update(d[:7] for d in when)
            found.append((line_date(rel, line, when), rel, i, f"{rel}:{i}: {line}"))
    found.sort(key=lambda r: (r[0] or "9999", r[1], r[2]))
    by_month: dict[str, list[tuple[str, str, int, str]]] = {}
    for r in found:
        by_month.setdefault(r[0][:7] or UNDATED, []).append(r)
    sizes = {m: sum(len(r[3]) + 1 for r in rs) for m, rs in by_month.items()}
    cut = sum(sizes.values()) > MATERIAL_MAX_CHARS
    shares = fair_shares(sizes, MATERIAL_MAX_CHARS) if cut else sizes
    out, months, top, seen, n = [], {}, {}, set(), 0
    for month, rs in by_month.items():
        kept, size = [], 0
        for r in rs:
            if size + len(r[3]) + 1 > shares[month]:
                break
            kept.append(r)
            size += len(r[3]) + 1
        months[month] = [len(kept), len(rs)]
        top[month] = Counter(r[1] for r in rs).most_common(3)
        out.append(
            f"# {month} \u00b7 {len(kept)} lines"
            + (f" of {len(rs)}" if len(kept) < len(rs) else "")
        )
        out += [r[3] for r in kept]
        seen.update(r[1] for r in kept)
        n += len(kept)
    return Material("\n".join(out) + "\n", n, len(seen), cut, months, top, dict(cited))


def material_months_md(mat: Material) -> str:
    """item.md's table of the material by month: the whole period, at a glance."""
    rows = ["| month | lines | most of them in |", "|---|---|---|"]
    for month, (kept, found) in mat.months.items():
        files = ", ".join(f"{f} ({c})" for f, c in mat.top.get(month, []))
        count = str(found) if kept == found else f"{kept} of {found} (cut)"
        rows.append(f"| {month} | {count} | {files} |")
    return "\n".join(rows) + "\n"


BREADTH_SHARE = 0.10  # a month holding this share of the material's citations...
BREADTH_MIN = 5  # ...and at least this many is cited at least once on a new page


def months_not_cited(text: str, cited: dict[str, int], dates: SourceDates) -> list[tuple[str, int]]:
    """The months, by source date, that hold a large share of the material's citations
    (BREADTH_SHARE, at least BREADTH_MIN) and none of the page's: (month, citations)."""
    total = sum(cited.values())
    if not total:
        return []
    on_page = {d[:7] for d in (dates(int(c.group(1))) for c in ck.CITE_RE.finditer(text)) if d}
    need = max(BREADTH_MIN, BREADTH_SHARE * total)
    return [(m, n) for m, n in sorted(cited.items()) if n >= need and m not in on_page]


def breadth_finding(name: str, gaps: list[tuple[str, int]], cited: dict[str, int]) -> str:
    share = round(100 * sum(n for _, n in gaps) / max(1, sum(cited.values())))
    months = ", ".join(f"{m} ({n})" for m, n in gaps)
    return (
        f"{name}: the page cites no source from {months}, though {share}% of the material's "
        "citations are to sources of those months: cover the subject's standing roles and "
        "long-running work across the whole period (material.txt, by month), not only recent "
        "weeks; leave a month out only if nothing in it matters for this page"
    )


def render_create_item(
    wiki: Path, plan: dict, item: dict, ctx: Ctx, mat: Material, opts: dict
) -> str:
    n_lines, n_files, cut = mat.lines, mat.files, mat.cut
    trig = next((t for t in plan["triggers"] if t["key"] == item["trigger"]), {})
    notes = [
        (f"(planned) {plan_note_name(plan, i)}", i["history_note"])
        for i in plan["items"]
        if i["kind"] == "edit" and i.get("history_note") and i.get("history_hits")
    ]
    style = style_page(ctx, item["type_key"])
    budget = budget_for(item["type_key"])
    rules = (DATA / "build.md").read_text(encoding="utf-8").replace("{budget}", f"{budget:,}")
    raw = (Path(wiki) / "_sources").is_dir() and any((Path(wiki) / "_sources").iterdir())
    parts = [
        f"# Reweave item {item['id']}: create {item['slug']}.md\n\n",
        "## The page\n\n",
        f"- File: {item['slug']}.md; frontmatter type: {item['fm_type']}; title: {item['title']}\n",
        f"- Why: {item.get('why') or '(not given)'}\n",
        f'- The lens text that calls for it: "{item["because"]}"\n',
        f"- Notes from the plan: {item['notes']}\n" if item.get("notes") else "",
        f"- Trigger: {trig.get('title', item['trigger'])}\n\n",
        "## How to build it\n\n",
        rules.strip(),
        "\n\n## The page type, as the lens describes it\n\n",
        lens_type_block(ctx.lens, item["type_key"]),
        "\n\n## A page of this type to follow for shape\n\n",
        f"{style}: read it for shape and voice; take nothing from it but its form.\n\n"
        if style
        else "(no page of this type exists yet)\n\n",
        "## Material\n\n",
        (
            f"- .wiki/work/material.txt: {n_lines} lines from {n_files} files that match the plan's "
            f"patterns ({', '.join(f'`{p}`' for p in item['patterns'])}), as file:line: text, in "
            "date order (oldest first) under one `# YYYY-MM` heading per month: each line is "
            "dated by the date that opens it, else by the sources it cites. Root pages are hubs "
            "and source summaries (source-*.md); history/*.md are older entries moved off hubs."
        ),
        (
            " It was cut at the size limit: every month kept an equal share of it (the table "
            "shows what each kept)."
            if cut
            else ""
        ),
        "\n- The material by month (the whole period the wiki holds on this subject):\n\n",
        material_months_md(mat),
        (
            "\n- .wiki/work/sid-map.tsv: source id -> _sources/ file name, for every id the wiki "
            "uses.\n"
        ),
        "- Raw sources: _sources/ is in this job; check a new quote against its file.\n"
        if raw
        else "- Raw sources: not in this job. Reuse citations that stand on the wiki.\n",
        " With --sources the material also holds the raw source lines that match.\n"
        if opts.get("sources")
        else "",
        "\n## What changed\n\n",
        trig.get("body") or "(see the plan)",
        "\n\n## Standing corrections\n\n",
        corrections_text(wiki, notes),
        "\n## The lens\n\n",
        ctx.lens.strip(),
        "\n",
    ]
    return "".join(parts)


def render_edit_item(plan: dict, item: dict, hits: dict[str, list[tuple[int, str]]]) -> str:
    trig = next((t for t in plan["triggers"] if t["key"] == item["trigger"]), {})
    part = item.get("part") or [1, 1]
    rules = (DATA / "edit.md").read_text(encoding="utf-8")
    out = [
        f"# Reweave item {item['id']}: edit"
        + (f" (part {part[0]} of {part[1]})" if part[1] > 1 else "")
        + "\n\n## The change to make\n\n",
        f"- Instruction: {item['instruction']}\n",
        f"- Why: {item.get('why') or '(not given)'}\n",
        f"- Trigger: {trig.get('title', item['trigger'])}\n\n",
        "## How to edit\n\n",
        rules.strip(),
        "\n\n## What changed\n\n",
        trig.get("body") or "(see the plan)",
        "\n\n## Matching lines, by page\n\n",
        (
            f"{sum(len(v) for v in hits.values())} lines on {len(hits)} pages. Each line is shown "
            "whole, as `L<number>: <line>`; each gets a replacement or a keep.\n"
        ),
    ]
    for name in sorted(hits, key=lambda n: (n.startswith("source-"), n)):
        out.append(f"\n### {name}\n\n")
        out += [f"L{i}: {line}\n" for i, line in hits[name]]
    return "".join(out)


# ---------------------------------------------------------------- apply and verify


def plan_note_name(plan: dict, item: dict) -> str:
    """The standing correction an edit's history note is written as: dated, and named for
    its plan and its edit, so the notes of two plans made on one day never share a name."""
    key = str(plan["plan_id"]).removeprefix("reweave-")
    return f"{plan['made'][:10]} reweave {key} {item.get('base') or item['id']}.md"


def free_note_name(wiki: Path, name: str) -> str:
    """``name``, or the first of `<stem> 2.md`, `<stem> 3.md`, ... that lens/corrections/
    does not hold yet: a history note never replaces a file there."""
    d = corrections_dir(wiki)
    stem, n, out = name.removesuffix(".md"), 1, name
    while (d / out).exists() or (d / out).is_symlink():
        n += 1
        out = f"{stem} {n}.md"
    return out


def sync_frontmatter(wiki: Path, text: str, item: dict, known: dict[int, str]) -> str:
    """A new page's frontmatter, set by code: its title and type from the plan, `sources:`
    exactly the files its citations name (first cited first) and last_updated today. Its
    `## Current state` heading is dated by the latest of those sources."""
    m = FRONTMATTER_RE.match(text)
    body = text[m.end() :] if m else text
    files: list[str] = []
    for c in ck.CITE_RE.finditer(body):
        f = known.get(int(c.group(1)))
        if f and f not in files:
            files.append(f)
    dates = sorted(d for d in (source_date(wiki, f) for f in files) if d)
    if dates:
        body = CS_HEADING_RE.sub(f"## Current state (as of {dates[-1]})", body, count=1)
    fm = [
        "---",
        f"title: {_scalar(item['title'])}",
        f"type: {_scalar(item['fm_type'])}",
        "sources:" if files else "sources: []",
        *(f"  - {_scalar(f)}" for f in files),
        f"last_updated: {today()}",
        "---",
        "",
        "",
    ]
    return "\n".join(fm) + body.lstrip("\n")


def take_stray(wiki: Path, item: dict) -> list[str]:
    """Undo whatever the model step wrote in the corpus itself: the tree is clean when an
    item starts and after a failed attempt, and the model writes only .wiki/work/ (which git
    ignores). A builder that wrote its page straight to `<slug>.md` keeps its text as the
    draft. Returns the findings (none for that case)."""
    stray = st.changed_paths()
    if not stray:
        return []
    name = f"{item.get('slug')}.md"
    draft = wiki_work(wiki) / "draft.md"
    if item["kind"] == "create" and name in stray and not draft.is_file():
        draft.write_text(read_text(Path(wiki) / name), encoding="utf-8")
        stray_others = [p for p in stray if p != name]
    else:
        stray_others = stray
    st.journal_update(paths=stray)
    st._revert_writes(set(stray))
    if not stray_others:
        return []
    return [f"the model step wrote outside .wiki/work/ (reverted): {_names(stray_others)}"]


def apply_create(wiki: Path, item: dict, known: dict[int, str]) -> tuple[list[str], list[str]]:
    """Place the builder's draft as `<slug>.md`, a new file at the corpus root (never over a
    page, never through a link). Returns (findings, paths written)."""
    draft = wiki_work(wiki) / "draft.md"
    if not draft.is_file() or not read_text(draft).strip():
        return ["build: no draft (.wiki/work/draft.md was not written)"], []
    slug = str(item.get("slug") or "")
    if not is_valid_slug(slug) or slug.startswith("source-"):
        return [f"build: {slug!r} is not a page name; nothing is written"], []
    name = f"{slug}.md"
    if (Path(wiki) / name).exists() or (Path(wiki) / name).is_symlink():
        return [f"{name} exists already; a new page is never written over one"], []
    page = sync_frontmatter(wiki, read_text(draft), item, known)
    atomic_write_text(Path(wiki) / name, page, 0o644)
    return [], [name]


def read_edits(wiki: Path) -> tuple[list[dict] | None, str | None]:
    raw = jread(wiki_work(wiki) / "edits.json", None)
    if raw is None:
        return None, "edit: no output (.wiki/work/edits.json is missing or not JSON)"
    if isinstance(raw, dict):
        raw = raw.get("edits")
    if not isinstance(raw, list) or not all(isinstance(e, dict) for e in raw):
        return (
            None,
            "edit: edits.json is not a list of {page, old, new, why} and {page, line, keep}",
        )
    return raw, None


ALL_LINES = "all"


def split_keeps(entries: list[dict]) -> tuple[list[dict], dict[str, set[int] | str]]:
    """The editor's entries: the replacements ({page, old, new, why}), and the matching lines
    it keeps as they are ({page, line, keep: true, why}) as {page: {line numbers}}, or
    {page: "all"} for `"line": "all"`. `line` may be a number, "L12" or a list of them."""
    reps: list[dict] = []
    keeps: dict[str, set[int] | str] = {}
    for e in entries:
        if not e.get("keep"):
            reps.append(e)
            continue
        page = str(e.get("page") or "")
        lines = e.get("line", e.get("lines"))
        if str(lines).strip().lower() == ALL_LINES:
            keeps[page] = ALL_LINES
            continue
        nums = keeps.setdefault(page, set())
        if isinstance(nums, set):
            for x in lines if isinstance(lines, list) else [lines]:
                m = re.fullmatch(r"\s*L?(\d+)\s*", str(x))
                if m:
                    nums.add(int(m.group(1)))
    return reps, keeps


def unaddressed_lines(
    wiki: Path, item: dict, keeps: dict[str, set[int] | str]
) -> tuple[list[tuple[str, int, str]], int]:
    """The matching lines the editor was shown (its pages as the item found them, in
    .wiki/work/before/) that no replacement changed and that it did not keep, as (page, line
    number, line): each is a decision the editor did not make. Also how many matching lines
    it kept."""
    rxs = compile_patterns(item["patterns"])
    before = wiki_work(wiki) / "before"
    left: list[tuple[str, int, str]] = []
    kept_n = 0
    for page in item.get("part_pages") or []:
        if not (before / page).is_file():
            continue
        hits = page_hits(read_text(before / page), rxs)
        kept = keeps.get(page, set())
        if isinstance(kept, str):  # "all": every matching line of the page kept
            kept_n += len(hits)
            continue
        now = set(read_text(Path(wiki) / page).split("\n"))
        kept_n += sum(1 for i, _ in hits if i in kept)
        left += [(page, i, line) for i, line in hits if i not in kept and line in now]
    return left, kept_n


UNADDRESSED_SHOWN = 20  # lines named in the findings; the rest are counted


def unaddressed_findings(left: list[tuple[str, int, str]]) -> list[str]:
    out = [
        f'edit: {page} L{i} got no replacement and is not kept; replace it, or keep it with why: "{_short(line, 160)}"'
        for page, i, line in left[:UNADDRESSED_SHOWN]
    ]
    if len(left) > UNADDRESSED_SHOWN:
        out.append(
            f"edit: and {len(left) - UNADDRESSED_SHOWN} more matching lines with no replacement "
            "that are not kept"
        )
    return out


OFF_MATCHED_LINES = (
    "the change is on a line the item's patterns do not match; change only the matching lines shown"
)
ADDS_UNCITED = (
    "the change gives words to a line with no citation; on such a line remove the wrong words "
    "rather than rewrite them, or cite what the new words say on that line"
)
LINK_RE = re.compile(r"\[\[[^\]\n]*\]\]|\[[^\]\n]*\]\([^)\s]*\)")
# words that carry no claim of their own: a replacement may add them to an uncited line
FUNCTION_WORDS = frozenset(
    {
        "a", "also", "an", "and", "are", "as", "at", "be", "by", "for", "from", "in", "is",
        "it", "its", "of", "on", "or", "s", "see", "that", "the", "these", "this", "those",
        "to", "was", "were", "with",
    }
)  # fmt: skip


def claim_words(line: str) -> Counter:
    """The words of ``line`` that can state something: its citations, its links and
    function words ("see", "and", "the", ...) aside."""
    text = LINK_RE.sub(" ", ck.CITE_RE.sub(" ", line))
    return Counter(w for w in re.findall(r"\w+", text.casefold()) if w not in FUNCTION_WORDS)


@dataclass
class EditPage:
    """A page under edit: its text, and per line whether a replacement may change it (a
    line the item's patterns match, or one a replacement made from such lines)."""

    text: str
    editable: list[bool]

    @classmethod
    def read(cls, path: Path, rxs: list[re.Pattern]) -> EditPage:
        text = read_text(path)
        hits = {i for i, _ in page_hits(text, rxs)}
        return cls(text, [i in hits for i in range(1, text.count("\n") + 2)])


@dataclass
class LineChange:
    """A replacement of text[a:b] by ``mid``, by whole lines: the index of the first line it
    touches, those lines before and after it, and the difflib opcodes between them."""

    a: int
    b: int
    mid: str
    first: int
    before: list[str]
    after: list[str]
    ops: list

    @classmethod
    def of(cls, text: str, a: int, b: int, mid: str) -> LineChange:
        start = text.rfind("\n", 0, a) + 1
        end = text.find("\n", b)
        end = len(text) if end < 0 else end
        before = text[start:end].split("\n")
        after = (text[start:a] + mid + text[b:end]).split("\n")
        ops = difflib.SequenceMatcher(None, before, after, autojunk=False).get_opcodes()
        return cls(a, b, mid, text.count("\n", 0, start), before, after, ops)

    def removed(self) -> list[int]:
        """The page's line indexes the replacement changes or removes."""
        return [
            self.first + i for t, i1, i2, _, _ in self.ops if t != "equal" for i in range(i1, i2)
        ]

    def added(self) -> list[str]:
        """The lines it changes or adds, as they read after it."""
        return [x for t, _, _, j1, j2 in self.ops if t != "equal" for x in self.after[j1:j2]]

    def finding(self, page: EditPage) -> str | None:
        """OFF_MATCHED_LINES when it changes a line that is not editable (a blank line may go
        with an editable one), or, adding whole lines, sits by none that is; ADDS_UNCITED
        when a line it changes or adds has words the lines it replaces did not and no
        citation. None when it may be applied."""
        removed = self.removed()
        if removed:
            blank = {i for i in removed if not self.before[i - self.first].strip()}
            ok = all(page.editable[i] or i in blank for i in removed)
            ok = ok and any(page.editable[i] for i in removed)
        else:
            ok = any(page.editable[self.first : self.first + len(self.before)])
        if not ok:
            return OFF_MATCHED_LINES
        gone: Counter = Counter()
        for i in removed:
            gone += claim_words(self.before[i - self.first])
        for line in self.added():
            if claim_words(line) - gone and not ck.CITE_RE.search(line):
                return ADDS_UNCITED
        return None

    def apply(self, page: EditPage) -> None:
        tags = page.editable
        mid: list[bool] = []
        for t, i1, i2, j1, j2 in self.ops:
            mid += tags[self.first + i1 : self.first + i2] if t == "equal" else [True] * (j2 - j1)
        page.editable = tags[: self.first] + mid + tags[self.first + len(self.before) :]
        page.text = page.text[: self.a] + self.mid + page.text[self.b :]


def apply_edits(
    wiki: Path, item: dict, edits: list[dict], known: dict[int, str]
) -> tuple[list[dict], list[dict], list[str]]:
    """Apply each replacement with the guards: the page is one of this part's pages; `old`
    occurs exactly once there; the text it changes is outside the frontmatter and every
    citation, and on lines the item's patterns match; a line it gives words it did not have
    carries a citation (removing words, or adding a link, needs none). A replacement that
    fails a guard is skipped and listed. Cited sources the new text adds are added to
    `sources:`. Returns (applied, rejected, paths written)."""
    allowed = set(item.get("part_pages") or [])
    rxs = compile_patterns(item.get("patterns"))
    pages: dict[str, EditPage] = {}
    applied, rejected = [], []
    for e in edits:
        page, old, new = str(e.get("page") or ""), e.get("old"), e.get("new")
        why, change = _edit_guard(wiki, page, old, new, allowed, pages, rxs)
        if why or change is None:
            rejected.append({"page": page, "old": _short(str(old or ""), 120), "reason": why})
            continue
        change.apply(pages[page])
        applied.append({"page": page, "old": old, "new": new, "why": str(e.get("why") or "")})
    written = []
    for page, pg in pages.items():
        path = Path(wiki) / page
        if pg.text == read_text(path):
            continue
        was = Counter(ck.CITE_RE.findall(read_text(path)))
        new_ids = (Counter(ck.CITE_RE.findall(pg.text)) - was).keys()
        text = add_sources(pg.text, sorted({known[int(i)] for i, _ in new_ids if int(i) in known}))
        atomic_write_text(path, text, path.stat().st_mode & 0o777)
        written.append(page)
    return applied, rejected, written


def _edit_guard(
    wiki, page, old, new, allowed, pages: dict[str, EditPage], rxs
) -> tuple[str | None, LineChange | None]:
    if page not in allowed:
        return "not one of this item's pages", None
    if not isinstance(old, str) or not old or not isinstance(new, str):
        return "old and new must be text, old not empty", None
    if old == new:
        return "no change", None
    if page not in pages:
        p = live_page(wiki, page)
        if p is None:
            return "not a live page", None
        pages[page] = EditPage.read(p, rxs)
    text = pages[page].text
    n = text.count(old)
    if n != 1:
        return f"old occurs {n} times on the page (it must occur exactly once)", None
    pos = text.find(old)
    p0, p1 = changed_span(old, new)
    a, b = pos + p0, pos + p1
    m = FRONTMATTER_RE.match(text)
    if m and a < m.end():
        return "the change is in the frontmatter, which code keeps", None
    for c in ck.CITE_RE.finditer(text):
        if (c.start() < b and a < c.end()) if a < b else (c.start() < a < c.end()):
            return "the change touches a citation; citations are never edited", None
    change = LineChange.of(text, a, b, new[p0 : len(new) - (len(old) - p1)])
    why = change.finding(pages[page])
    return (why, None) if why else (None, change)


def changed_span(old: str, new: str) -> tuple[int, int]:
    """The part of `old` a replacement changes: `old` minus the start and the end it shares
    with `new`, as offsets into `old` (equal offsets: a pure insertion). An `old` that takes
    in part of a citation for context, unchanged, does not touch the citation."""
    n = min(len(old), len(new))
    p = 0
    while p < n and old[p] == new[p]:
        p += 1
    s = 0
    while s < n - p and old[-1 - s] == new[-1 - s]:
        s += 1
    return p, len(old) - s


def verify(
    wiki: Path,
    item: dict,
    written: list[str],
    ctx: Ctx,
) -> list[str]:
    """The item's checks: the engine's page checks (frontmatter, headings, Current state
    form, History unchanged, lens sections, kept lists, links, and every new quote verbatim
    in its source's text, which must be in the job), plus a new page's budget and a citation
    on every paragraph and bullet of it, and an edit's citations kept and its pages neither
    cut by more than EDIT_MAX_SHRINK nor grown by more than EDIT_MAX_GROWTH."""
    before = wiki_work(wiki) / "before"
    findings = ck.run_page_checks(
        Path(wiki),
        written,
        before,
        lg.source_versions(wiki),
        None,
        ctx.types,
        known=lg.known_sources(wiki),
    )
    if item["kind"] == "edit":
        # an edit rewrites lines by design; the line-loss rule gives way to a size rule
        findings = [f for f in findings if "superseded text must stay" not in f]
        for name in written:
            old, new = read_text(before / name), read_text(Path(wiki) / name)
            if Counter(ck.CITE_RE.findall(old)) - Counter(ck.CITE_RE.findall(new)):
                findings.append(f"{name}: an edit removed or changed a citation")
            a, b = len(split_frontmatter(old)[1]), len(split_frontmatter(new)[1])
            if a - b > max(EDIT_MAX_SHRINK * a, EDIT_MAX_SHRINK_CHARS):
                findings.append(
                    f"{name}: the edits cut {a - b} of {a} characters (at most 15%, or "
                    f"{EDIT_MAX_SHRINK_CHARS} characters, may go)"
                )
            if b - a > max(EDIT_MAX_GROWTH * a, EDIT_MAX_GROWTH_CHARS):
                findings.append(
                    f"{name}: the edits add {b - a} characters to {a} (at most 10%, or "
                    f"{EDIT_MAX_GROWTH_CHARS} characters, may be added)"
                )
    else:
        for name in written:
            text = read_text(Path(wiki) / name)
            budget = budget_for(item["type_key"])
            if len(text) > budget:
                findings.append(
                    f"{name}: {len(text):,} characters, over its type's budget ({budget:,})"
                )
            if has_history(text):
                findings.append(f"{name}: a new page has no ## History section (code writes it)")
            if not ck.CITE_RE.search(text):
                findings.append(f"{name}: no citations; every claim needs one")
            findings += ck.check_uncited_lines(name, text)
    return findings


# ---------------------------------------------------------------- index and log


def index_entry(wiki: Path, name: str, text: str, summary: str) -> str:
    """`- [title](file.md) · first to last source date · one sentence`, as index.md has it."""
    fm = split_frontmatter(text)[0] or {}
    title = clean_title(str(fm.get("title") or name[:-3]))
    srcs = [s for s in (fm.get("sources") or []) if isinstance(s, str)]
    dates = sorted(d for d in (source_date(wiki, s) for s in srcs) if d)
    span = (
        "undated"
        if not dates
        else dates[0]
        if dates[0] == dates[-1]
        else f"{dates[0]} to {dates[-1]}"
    )
    one = normalize_ws(summary)
    if not one:
        body = ck.CITE_RE.sub("", split_frontmatter(text)[1])
        paras = [p for p in body.split("\n\n") if p.strip() and not p.lstrip().startswith("#")]
        one = _short(paras[0] if paras else title, 240)
    return f"- [{title}]({name}) \u00b7 {span} \u00b7 {one}"


LINK_LINE_RE = re.compile(r"^- \[([^\]\n]*)\]\(([^)\s]+)\)")


def insert_index_line(index: str, entry: str, tkey: str, ctx: Ctx, group_name: str) -> str:
    """``index`` with ``entry`` added under the `##` group that lists pages of the same type
    (the one with most of them), at its title's alphabetical place; a new group, before
    `## Sources`, when no group lists that type."""
    lines = index.split("\n") if index.strip() else ["# Index", ""]
    heads = [i for i, ln in enumerate(lines) if ln.startswith("## ")]
    best = None
    for k, start in enumerate(heads):
        end = heads[k + 1] if k + 1 < len(heads) else len(lines)
        n = sum(
            1
            for ln in lines[start + 1 : end]
            if (m := LINK_LINE_RE.match(ln)) and ctx.type_of(m.group(2)) == tkey
        )
        if n and (best is None or n > best[0]):
            best = (n, start, end)
    own = LINK_LINE_RE.match(entry)
    title = (own.group(1) if own else entry).casefold()
    if best is None:
        at = next((i for i in heads if lines[i].strip().lower() == "## sources"), len(lines))
        block = [f"## {group_name}", "", entry, ""]
        if at == len(lines) and lines and lines[-1].strip():
            block = ["", *block]
        return "\n".join(lines[:at] + block + lines[at:])
    _, start, end = best
    items = [(i, m.group(1)) for i in range(start + 1, end) if (m := LINK_LINE_RE.match(lines[i]))]
    at = next((i for i, t in items if t.casefold() > title), None)
    if at is None:
        at = (items[-1][0] + 1) if items else start + 2
    return "\n".join(lines[:at] + [entry] + lines[at:])


def append_log(wiki: Path, text: str) -> None:
    """Append to log.md (append-only, as ingest keeps it)."""
    log = Path(wiki) / "log.md"
    old = read_text(log) if log.exists() else "# Log\n"
    atomic_write_text(log, old.rstrip("\n") + "\n\n" + text.rstrip("\n") + "\n", 0o644)


def log_entry(plan: dict, item: dict, result: dict) -> str:
    trig = _trigger_label(plan, item["trigger"])
    if item["kind"] == "create":
        gaps = result.get("months_not_cited") or []
        thin = (
            " Months of the material it cites nothing from: "
            + ", ".join(f"{m} ({n})" for m, n in gaps)
            + "."
            if gaps
            else ""
        )
        return (
            f"- **Created {item['slug']}.md** ({item['id']}; {trig}). {item.get('why') or ''} "
            f"{result.get('citations', 0)} citations from {result.get('sources', 0)} sources.{thin} "
            f'Files: {item["slug"]}.md, index.md. Lens text: "{_short(item["because"], 200)}"'
        )
    part = item.get("part") or [1, 1]
    pid = item["id"] + (f", part {part[0]} of {part[1]}" if part[1] > 1 else "")
    pages = result.get("pages") or []
    note = (
        f" Standing correction for history/: lens/corrections/{result['note']}."
        if result.get("note")
        else ""
    )
    if not pages:
        return f"- **{pid}: nothing to change on live pages** ({trig}). {item['instruction']}{note}"
    rej = ""
    if result.get("rejected"):
        shown = result.get("rejected_edits") or result.get("skipped") or []
        rej = f"; {result['rejected']} skipped by the guards: " + "; ".join(
            skipped_line(r) for r in shown[:5]
        )
        rej += " (more in plan.md)" if result["rejected"] > 5 else ""
    kept = f"; {result['kept']} matching line(s) kept as they were" if result.get("kept") else ""
    left = (
        f"; {result['unaddressed']} matching line(s) left with no decision: "
        + ", ".join(result.get("unaddressed_lines") or [])
        if result.get("unaddressed")
        else ""
    )
    return (
        f"- **Edited {len(pages)} page(s)** ({pid}; {trig}): {_short(item['instruction'], 240)} "
        f"Why: {item.get('why') or '(not given)'} {result.get('applied', 0)} replacement(s)"
        f"{kept}{rej}{left}. Files: {_names(pages)}.{note}"
    )


def skipped_line(r: dict) -> str:
    """One replacement the guards skipped, for log.md and plan.md: page, reason, its `old`."""
    old = str(r.get("old") or "").replace("`", "'")
    return f"{r.get('page')}: {r.get('reason')} (`{old}`)"


# ---------------------------------------------------------------- record


def record_plan(wiki: Path, plan: dict, run_id: str) -> list[str]:
    """Every item applied or skipped: the planners mark their triggers applied, the plan's
    lens becomes the applied lens, plan.json goes (plan.md stays). Returns paths written."""
    wiki = Path(wiki)
    state = read_state(wiki)
    paths = [APPLIED_REL, PLAN_REL, PLAN_MD_REL]
    for p in PLANNERS:
        paths += p.record(wiki, state, plan)
    c = plan_counts(plan)
    state.setdefault("history", []).append(
        {
            "at": now_iso(),
            "run_id": run_id,
            "how": "plan",
            "plan_id": plan["plan_id"],
            "lens_sha256": plan["lens_sha256"],
            "items": {k: c[k] for k in ("applied", "skipped", "dropped")},
        }
    )
    write_state(wiki, state)
    atomic_write_text(
        wiki / PLAN_MD_REL,
        render_plan_md(plan, "Complete: the wiki is in line with this lens and its corrections."),
        0o644,
    )
    (wiki / PLAN_REL).unlink(missing_ok=True)
    return paths


def missing_index_pages(wiki: Path) -> list[str]:
    """Pages index.md links to that are not on disk: a job that carries part of the wiki
    (as a Team Pulse ingest job does), which reweave refuses."""
    idx = contained_file(wiki, "index.md")
    if idx is None:
        return []
    out = []
    for e in ck.check_links("index.md", read_text(idx), Path(wiki)):
        m = re.search(r"broken (?:link -> |wikilink \[\[)(.+?)(?:\]\])?$", e)
        if m:
            out.append(m.group(1))
    return out


def usage(engine_dir: Path) -> dict:
    """Model calls and tokens by model and by node, from the engine's session logs
    (`provider:response` events; input_tokens counts cache reads too)."""
    by_model: dict[str, dict[str, int]] = {}
    by_node: dict[str, dict[str, int]] = {}
    keys = (("input_tokens", "input"), ("cache_read_tokens", "cache_read"),
            ("cache_write_tokens", "cache_write"), ("output_tokens", "output"))  # fmt: skip
    for log in sorted(Path(engine_dir).rglob("events.jsonl")):
        node = log.parent.parent.parent.name  # <node>/sessions/<id>/events.jsonl
        for ev in st._events(log):
            if ev.get("event") != "provider:response":
                continue
            data = ev.get("data") or {}
            u = data.get("usage") or {}
            for agg, key in ((by_model, str(data.get("model") or "?")), (by_node, node)):
                row = agg.setdefault(key, {"requests": 0, **{k: 0 for _, k in keys}})
                row["requests"] += 1
                for src, dst in keys:
                    try:
                        row[dst] += int(u.get(src) or 0)
                    except (TypeError, ValueError):
                        pass
    return {"by_model": by_model, "by_node": by_node}


def render_plan_input(planner: Planner, triggers: list[Trigger], ctx: Ctx) -> str:
    idx = contained_file(ctx.wiki, "index.md")
    parts = [
        f"# Reweave planning: the {planner.name} planner\n\n",
        (DATA / planner.instructions).read_text(encoding="utf-8").strip(),
        "\n\n",
        (DATA / "plan-output.md").read_text(encoding="utf-8").strip(),
        "\n\n# What changed\n\n",
    ]
    for t in triggers:
        if not t.removed:
            parts += [f"## {t.title} (trigger: {t.key})\n\n", t.body.strip(), "\n\n"]
    parts += [
        "# The lens (lens.md now)\n\n",
        ctx.lens.strip(),
        "\n\n# Standing corrections (lens/corrections/)\n\n",
        corrections_text(ctx.wiki),
        "\n# Pages (source summaries aside)\n\n",
        manifest_lines(ctx),
        "\n# index.md, without source and history lines\n\n",
        slim_index(read_text(idx)) if idx else "(no index.md)\n",
    ]
    return "".join(parts)

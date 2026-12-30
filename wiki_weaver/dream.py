"""`wiki-weaver dream`: a background pass that uses hindsight to make the wiki more useful.

    pick the pages that changed since their last dream (code)
      -> notes on each history file, once ever (MODEL) -> .wiki/dream/notes/
      -> per page: gather its record (code) -> story: Turning points (MODEL) -> now: Current
           state (MODEL) -> compare: the old one against the new (MODEL) -> commit | hold
      -> across the pages (MODEL) -> .wiki/dream/proposals.md; links are carried out (code)

Every function here is deterministic: the five model calls are the box nodes of
pipeline/dream.dot, whose `dr_*` steps (wiki_weaver.dream_steps) drive this module. The
instructions the model follows are the files of data/dream/.

A dream writes two sections of a page, Current state and Turning points (wiki_weaver.derived),
a line on what it covers beside each volume the page's History lists, and in its frontmatter
the sources those sections cite. It never changes history/, _sources/, lens.md,
lens/corrections/ or the ledger. Nothing else in the engine calls it, and it is no reweave
planner: ingest neither runs it nor suggests it.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from . import checks as ck
from . import derived, lists, rollover
from . import ledger as lg
from .index_slim import slim_index
from .lens import PageType, page_type_for, type_key
from .lib import atomic_write_text, contained_file, page_files, wiki_work
from .reweave import (
    LINK_LINE_RE,
    NOT_VERIFIABLE,
    UNDATED,
    SourceDates,
    StepStop,
    _names,
    _short,
    current_corrections,
    fair_shares,
    jwrite,
    lens_text,
    lens_type_block,
    line_date,
    live_page,
    now_iso,
    sha256_text,
    source_date,
)
from .rollover import HISTORY_ITEM_RE
from .sections import pieces, unclosed_fence
from .sources import normalize_ws, read_text, split_frontmatter

STATE_DIR = ".wiki/dream"
STATE_REL = f"{STATE_DIR}/state.json"
NOTES_DIR = f"{STATE_DIR}/notes"
PREVIOUS_DIR = f"{STATE_DIR}/previous"
PROPOSALS_REL = f"{STATE_DIR}/proposals.json"
PROPOSALS_MD_REL = f"{STATE_DIR}/proposals.md"
LAST_REL = ".wiki/last-dream.json"
CURRENT = "dr_current.json"  # the page, batch or group in flight, in .wiki/work/
DATA = Path(__file__).resolve().parent / "data" / "dream"
MODEL_STEPS = ("notes", "story", "now", "compare", "across")

# What a model step reads. Its file tool cuts one read at 128 KiB and a line at 2,000
# characters, both silently, and its session compacts at about 105K tokens (docs/LEARNINGS.md).
# Sizes are counted in UTF-8 bytes, which are never fewer than characters.
FILE_MAX = 100_000  # one input file
NODE_MAX = 220_000  # all the input files of one step
SOURCES_MAX = 80_000  # recent_sources.md
CONTEXT_MAX = 60_000  # the lens and the standing corrections, in every input
LINE_MAX = 1_900
SECTION_ROOM = 12_000  # kept free in an input for the section written, four times: see page_room
DATE_LINE = 22  # `- s<id>: YYYY-MM-DD`, a source's line in the across step's index
ROOM_MIN = 30_000  # with less than this for its record and sources, a page is held

INPUT, RECORD, RECENT = "dream_input.md", "record.md", "recent_sources.md"
PAIR = "sections.md"  # the old Current state and the new, for the comparison only
BATCH, INDEX, SECTIONS = "history_batch.md", "across_index.md", "across_pages.md"
OUT_MD, OUT_JSON = "dream_out.md", "dream_out.json"

ENTRY_DAY_RE = re.compile(r"^(?:\S+: )?- \**(\d{4}-\d{2}-\d{2})\b", re.MULTILINE)  # a dated entry
ATTEMPTS = 2  # one model call, then once more with the findings
ROUNDS = 3  # comparisons of a page's new Current state before the old one stays
MAX_ENTRIES, STORY_MAX = 15, 4_000  # Turning points: entries, and characters of them
NOTES_BAD_MAX = 0.10  # more of a batch's notes than this with a citation not in the file: again
SUMMARY_MAX, RELATION_MAX = 300, 300
LINKS_PER_PAGE, LINKS_PER_RUN = 5, 60  # `Related:` lines

# The engine ends a run after 50 steps per graph node (dream.dot: 21 nodes, 1,050 steps). A
# notes batch and a group of pages cost at most 5 steps each, a page PAGE_STEPS (opening and
# closing it, and two for each model call with every retry taken: the story, then a Current state
# and a comparison a round), a pass's own steps 8: 8 + 5 x 40 + 30 x 20 + 5 x 40 = 1,008.
PAGE_STEPS = 2 + 2 * ATTEMPTS * (1 + 2 * ROUNDS)
PAGES_PER_PASS = 20
BATCHES_PER_PASS = 40
GROUPS_MAX = 40
GIVE_UP = 3  # model steps failing in a row (a provider that is down) end the run

WRITTEN, NONE, HELD = "written", "none", "held"
REPLACED, KEPT_OLD = "replaced", "kept_old"
AGAIN = "again"  # a comparison's third answer: the new section goes back

# data/dream/compare.md's answer: how an old claim fared (tests hold the two together)
LOST, UNSUPPORTED, OVERTAKEN = "lost", "unsupported", "overtaken"
NOT_FOUND = "not_found"
STATUSES = (UNSUPPORTED, NOT_FOUND, OVERTAKEN, "disputed", "kept", "set_aside", LOST)

# What a page's row in changes.jsonl says of it, as result.json `pages[]` gives it.
ROW_KEYS = (
    "status", "story", "story_why", "now", "now_why", "claims", "unsupported_new_claims",
    "claims_not_found", "record_cut", "recent_sources", "model_calls", "wall_seconds",
)  # fmt: skip

OWNER_RE = re.compile(r"per the owner['\u2019]s correction", re.IGNORECASE)
NO_CITATION = "[no citation]"  # how a note says its entry in the history file cites nothing


class TooBig(StepStop):
    """A step's input does not fit what one model step can read whole."""


class Refused(StepStop):
    """What was asked for cannot be done as things stand; the message says why."""


# ---------------------------------------------------------------- small helpers


def size(text: str) -> int:
    return len(text.encode("utf-8"))


def wrap(text: str) -> str:
    """``text`` with every line over LINE_MAX broken at a space, never inside a citation, for
    the model's file tool, which cuts a longer line without a word. Model input only: checks
    collapse whitespace, so a quote copied across a break still matches."""
    out = []
    for line in text.split("\n"):
        while len(line) > LINE_MAX:
            at = _break(line)
            out.append(line[:at].rstrip())
            line = "  " + line[at:].lstrip()
        out.append(line)
    return "\n".join(out)


def _break(line: str) -> int:
    spans = [(m.start(), m.end()) for m in ck.CITE_RE.finditer(line)]
    for i in range(LINE_MAX, LINE_MAX // 4, -1):
        if line[i] == " " and not any(a < i < b for a, b in spans):
            return i
    return LINE_MAX


def clip(text: str, cap: int) -> str:
    """``text`` within ``cap``, cut at a line's end where it can be, and saying so."""
    if size(text) <= cap:
        return text
    mark = "\n[cut here to fit]\n"
    head = text.encode("utf-8")[: max(cap - size(mark), 0)].decode("utf-8", errors="ignore")
    return (head.rsplit("\n", 1)[0] if "\n" in head else head) + mark


def one_line(text, n: int) -> str:
    """Model text as one line a page can carry: no link, citation or list item of its own."""
    flat = ck.WIKILINK_RE.sub(lambda m: m.group(1), normalize_ws(str(text or "")))
    return _short(flat.replace("[", "(").replace("]", ")").strip("- "), n)


def unfence(text: str) -> str:
    """The model's answer without a code fence around the whole of it."""
    m = re.fullmatch(r"\s*(`{3,})[\w-]*[ \t]*\n(.*?)\n?\1\s*", text, re.DOTALL)
    return m.group(2) if m else text


def page_text(wiki: Path, name: str) -> str:
    """Page ``name`` as written: UTF-8, no newline translation, so that it goes back byte for
    byte. UnicodeDecodeError when it is not UTF-8."""
    return (Path(wiki) / name).read_bytes().decode("utf-8")


def instructions(step: str) -> str:
    return (DATA / f"{step}.md").read_text(encoding="utf-8").strip()


def missing_instructions() -> list[str]:
    return [f"{s}.md" for s in MODEL_STEPS if not (DATA / f"{s}.md").is_file()]


def write_inputs(wiki: Path, files: dict[str, str]) -> None:
    """Write a step's input files to .wiki/work/, long lines broken. TooBig, and nothing
    written, when one is over FILE_MAX or they are together over NODE_MAX: a file the model
    cannot read whole is never handed to it."""
    texts = {name: wrap(text) for name, text in files.items()}
    sizes = {name: size(text) for name, text in texts.items()}
    over = [f"{name} is {n:,} characters" for name, n in sizes.items() if n > FILE_MAX]
    if over:
        raise TooBig(f"{'; '.join(over)} (at most {FILE_MAX:,})")
    if sum(sizes.values()) > NODE_MAX:
        raise TooBig(f"the step's input is {sum(sizes.values()):,} characters, over {NODE_MAX:,}")
    work = wiki_work(wiki)
    work.mkdir(parents=True, exist_ok=True)
    for name, text in texts.items():
        (work / name).write_text(text, encoding="utf-8")


# ---------------------------------------------------------------- state, and what is due


def read_state(wiki: Path) -> dict:
    """`.wiki/dream/state.json`: per page, what it was when it was last dreamed (`pages`), and
    whether the step across the pages is owed since (`across_due`). Refused when the file is
    there and cannot be read: taken for empty, it would have every page dreamed again."""
    p = Path(wiki) / STATE_REL
    if not p.exists():
        return {"version": 1, "pages": {}, "across_due": False}
    fix = "restore it, or delete it to have every page dreamed again"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Refused(f"{STATE_REL} cannot be read ({e}): {fix}") from None
    if not isinstance(data, dict) or not isinstance(data.get("pages"), dict):
        raise Refused(f"{STATE_REL} is not a dream's state: {fix}")
    return data


def write_state(wiki: Path, state: dict) -> None:
    jwrite(Path(wiki) / STATE_REL, state)


def page_sha(text: str) -> str:
    """What a page is compared by: all of it but the two sections a dream writes."""
    return sha256_text(derived.without(text))


def own_volumes(wiki: Path, name: str, text: str) -> list[str]:
    """The page's history files: those its History lists and those named for it, oldest first."""
    named = {v for v in rollover.volumes_in(wiki) if Path(v).name.rsplit("--", 2)[0] == name[:-3]}
    found = named | set(rollover.listed_volumes(text))
    return sorted(found, key=lambda v: (lists._first_date(v), v))


def unfit(wiki: Path, name: str, types: dict[str, PageType]) -> tuple[str, bool] | None:
    """Why a dream does not write page ``name``, and whether that is by rule (a source summary, a
    type the lens gives no Current state) rather than something wrong with it; None when it
    does."""
    if name.startswith("source-"):
        return "a source summary page is never dreamed", True
    if live_page(wiki, name) is None:
        return "no page of this name at the wiki's root", False
    try:
        text = page_text(wiki, name)
    except UnicodeDecodeError:
        return "it is not valid UTF-8", False
    pt = _type_of(types, text)
    if pt is not None and not pt.current_state:
        return f"the lens gives its page type ({pt.name}) no Current state", True
    if pt is not None and pt.allows("Turning points"):  # the page's record: not a dream's to write
        return (
            f"the lens gives its page type ({pt.name}) a Turning points section of its own",
            False,
        )
    if (line := unclosed_fence(split_frontmatter(text)[1])) is not None:
        return f"the code fence at body line {line + 1} never closes", False
    return None


def _type_of(types: dict[str, PageType], text: str) -> PageType | None:
    return page_type_for(types, (split_frontmatter(text)[0] or {}).get("type"))


def _kept_names(wiki: Path, text: str) -> list[str]:
    """The sections the lens keeps on a page of this type: Turning points go after them."""
    pt = _type_of(rollover.page_types(wiki), text)
    return [k.name for k in pt.kept] if pt else []


def why_due(wiki: Path, name: str, entry: dict | None) -> str | None:
    """Why page ``name`` is due, against its ``entry`` in state.json; None when nothing about it
    changed since its last dream."""
    if not entry:
        return "never dreamed"
    text = page_text(wiki, name)
    new = [v for v in own_volumes(wiki, name, text) if v not in (entry.get("history") or [])]
    since = f"since its last dream ({str(entry.get('dreamed'))[:10]})"
    if new:
        return f"new history file(s) {since}: {_names(new, 3)}"
    return f"changed {since}" if page_sha(text) != entry.get("sha256") else None


def due_pages(
    wiki: Path, named: Iterable[str] = (), every: bool = False
) -> tuple[list[dict], list[dict]]:
    """(the pages to dream, the pages something is wrong with), each {page, why}: with
    ``named``, those pages and no other, changed or not; with ``every``, every hub page; else
    those due. Never dreamed first, then the longest since. A named page that a dream does not
    write is Refused."""
    types, pages = rollover.page_types(wiki), read_state(wiki)["pages"]
    asked = [n if n.endswith(".md") else f"{n}.md" for n in (x.strip() for x in named) if n]
    if bad := [f"{n}: {got[0]}" for n in asked if (got := unfit(wiki, n, types))]:
        raise Refused("; ".join(bad))
    forced = "named by --pages" if asked else "--all" if every else ""
    due, wrong = [], []
    for name in dict.fromkeys(asked) or [p.name for p in page_files(wiki)]:
        if got := unfit(wiki, name, types):
            if not got[1]:
                wrong.append({"page": name, "why": got[0]})
            continue
        why = why_due(wiki, name, pages.get(name))
        if forced:
            why = f"{forced} ({why or 'not changed since its last dream'})"
        if why:
            due.append({"page": name, "why": why})
    due.sort(key=lambda d: (str((pages.get(d["page"]) or {}).get("dreamed") or ""), d["page"]))
    return due, wrong


# ---------------------------------------------------------------- notes on history files


@dataclass
class Notes:
    """What a later step reads of a history file: a line on what it covers, and its notes."""

    summary: str = ""
    lines: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Part:
    """A history file, or a part of one too long for a batch, as the notes step is given it."""

    file: str
    n: int
    of: int
    text: str

    @property
    def id(self) -> str:
        return f"{self.file}#{self.n}"

    def shown(self) -> str:
        what = self.file + (f", part {self.n} of {self.of}" if self.of > 1 else "")
        return f"----- {what} BEGINS -----\n{self.text.rstrip()}\n----- {what} ENDS -----\n\n"


def notes_rel(vol: str) -> str:
    return f"{NOTES_DIR}/{Path(vol).name}"


def read_notes(wiki: Path, vol: str) -> Notes | None:
    p = Path(wiki) / notes_rel(vol)
    return parse_notes(read_text(p)).get(vol) if p.is_file() else None


def render_notes(vol: str, notes: Notes) -> str:
    return (
        "\n".join([f"### {vol}", f"Summary: {notes.summary}", *(notes.lines or ["None."])]) + "\n"
    )


NOTES_HEAD_RE = re.compile(r"^#{1,6}\s+`?(history/[^\s`()]+\.md)\b")
SUMMARY_RE = re.compile(r"^\**summary:\**\s*(.*)$", re.IGNORECASE)


def parse_notes(text: str) -> dict[str, Notes]:
    """{history file: its notes} from the notes step's answer (and from a file of notes): per
    `### history/<file>.md` a `Summary:` line and one `- ` note per line; an indented line goes
    on with the note above it."""
    out: dict[str, Notes] = {}
    cur: Notes | None = None
    for line in unfence(text).splitlines():
        if m := NOTES_HEAD_RE.match(line):
            cur = out.setdefault(m.group(1), Notes())
        elif cur is None or not line.strip():
            continue
        elif line.startswith("- "):
            cur.lines.append(normalize_ws(line))
        elif not cur.lines and not cur.summary and (m := SUMMARY_RE.match(line)):
            cur.summary = one_line(m.group(1), SUMMARY_MAX)
        elif line[:1] in " \t" and cur.lines:
            cur.lines[-1] += " " + normalize_ws(line)
    return out


def check_notes(vol_text: str, notes: Notes) -> tuple[list[str], list[str]]:
    """(the notes that stand, those that do not): each citation of a note is in the history file
    as it stands there, id and words. A note whose entry cites nothing says so ([no
    citation])."""
    held = [normalize_ws(vol_text)]

    def stands(line: str) -> bool:
        if ck.BARE_CITE_RE.search(line):
            return False
        if ck.CITE_RE.search(line):
            return ck._held(line, held)
        return NO_CITATION in line or bool(OWNER_RE.search(line))

    good = [ln for ln in notes.lines if stands(ln)]
    return good, [ln for ln in notes.lines if ln not in good]


def parts_to_note(wiki: Path) -> list[Part]:
    """Every history file that has no notes yet, whole, or in parts cut at line ends when one
    is over what a batch holds."""
    out = []
    for vol in sorted(rollover.volumes_in(wiki)):
        if (Path(wiki) / notes_rel(vol)).is_file():
            continue
        chunks = _chunks(wrap(read_text(Path(wiki) / vol)), FILE_MAX - 1_000)
        out += [Part(vol, n, len(chunks), text) for n, text in enumerate(chunks, 1)]
    return out


def _chunks(text: str, cap: int) -> list[str]:
    out, cur, n = [], [], 0
    for line in text.split("\n"):
        k = size(line) + 1
        if cur and n + k > cap:
            out.append("\n".join(cur))
            cur, n = [], 0
        cur.append(line)
        n += k
    return [*out, "\n".join(cur)]


def next_batch(todo: list[Part]) -> list[Part]:
    """The first of ``todo`` and those after it that fit one batch file with it; never two
    parts of one file, whose notes could not be told apart."""
    out: list[Part] = []
    room = FILE_MAX - 100
    for p in todo:
        n = size(p.shown())
        if out and (n > room or p.file == out[-1].file):
            break
        out.append(p)
        room -= n
    return out


def merge_parts(parts: list[Notes]) -> Notes:
    """The notes of a file read in parts, as one."""
    summary = "; ".join(p.summary.rstrip(".") for p in parts if p.summary)
    return Notes(_short(summary, SUMMARY_MAX), [ln for p in parts for ln in p.lines])


# ---------------------------------------------------------------- the History list's summaries


def _is_history(piece: str) -> bool:
    return piece.split("\n", 1)[0].rstrip() == rollover.HISTORY_HEADING


def _history_items(piece: str, summaries: dict[str, str] | None) -> str:
    """A `## History` section with the summary of each volume ``summaries`` names set beside
    its link; with None, every summary off."""
    out = []
    for line in piece.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        m = HISTORY_ITEM_RE.match(body)
        new = (summaries or {}).get(m.group(4)) if m else None
        if m and (new or summaries is None):
            item = body[: m.end(4) + 1]  # to the link's closing parenthesis
            line = item + (f" \u2014 {new}" if new else "") + line[len(body) :]
        out.append(line)
    return "".join(out)


def set_summaries(text: str, summaries: dict[str, str]) -> str:
    """Page ``text`` with ` \u2014 <summary>` after the link of each volume in ``summaries``."""
    head, segs = derived.split(text)
    return head + "".join(_history_items(p, summaries) if _is_history(p) else p for p in segs)


# ---------------------------------------------------------------- a page's record


@dataclass(frozen=True)
class Row:
    """A dated piece of the record: an entry of the page, a note, a line from elsewhere."""

    date: str  # YYYY-MM-DD; "" when nothing dates it
    text: str

    @property
    def month(self) -> str:
        return self.date[:7] or UNDATED


Block = tuple[str, list[Row]]  # a heading, which always stays, and its rows
Cut = dict[str, list[int]]  # month -> [rows kept, rows found]


def fit(blocks: list[Block], cap: int, gap: str = "\n") -> tuple[str, Cut]:
    """``blocks`` as text within ``cap``, and what was cut. Over it, each month keeps an equal
    share of the room (reweave's fair_shares), so a cut thins every month instead of dropping
    the oldest."""
    rows = [r for _, rs in blocks for r in rs]
    room = cap - sum(size(head) + 4 for head, _ in blocks)
    sizes: Counter = Counter()
    for r in rows:
        sizes[r.month] += size(r.text) + len(gap)
    if room <= 0:
        return "", {m: [0, sum(r.month == m for r in rows)] for m in sizes}
    whole = sum(sizes.values()) <= room
    shares = dict(sizes) if whole else fair_shares(dict(sizes), room)
    used: Counter = Counter()
    counts: dict[str, list[int]] = {}
    out = []
    for head, rs in blocks:
        shown = []
        for r in rs:
            n, left = size(r.text) + len(gap), shares[r.month] - used[r.month]
            text = r.text if n <= left else ""
            if not text and not used[r.month] and left > 200:  # a month's one long entry
                text = clip(r.text, left - len(gap))
            tally = counts.setdefault(r.month, [0, 0])
            tally[1] += 1
            if text:
                tally[0] += 1
                used[r.month] += size(text) + len(gap)
                shown.append(text)
        if head or shown:
            out.append("\n\n".join(x for x in (head, gap.join(shown)) if x))
    return "\n\n".join(out) + "\n", {} if whole else {
        m: c for m, c in counts.items() if c[0] < c[1]
    }


def own_blocks(text: str, pt: PageType | None) -> list[Block]:
    """The page's own text without its frontmatter, Current state, Turning points and History,
    each section's entries oldest first - as written when the page holds a layout roll-over
    does not split."""
    keep = {rollover._heading_key(h) for h in (pt.sections if pt else [])}
    kept = {rollover._heading_key(k.name) for k in (pt.kept if pt else [])}
    parts = rollover.parse_page(text, keep, kept)
    out = []
    for s in parts.sections:
        if s.kind in (rollover.STATE, rollover.STORY, rollover.HISTORY):
            continue
        rows = [Row(e.date or "", e.text.strip("\n")) for e in s.entries]
        if parts.layout is None:
            rows.sort(key=lambda r: r.date)
        if s.lead.strip():
            rows.insert(0, Row("", s.lead.strip("\n")))
        if s.heading or rows:
            out.append((s.heading.strip(), rows))
    return out


def notes_blocks(wiki: Path, vols: list[str]) -> list[Block]:
    """The notes on ``vols``, a block per file, oldest first."""
    out = []
    for vol in vols:
        notes = read_notes(wiki, vol) or Notes()
        rows = [Row(line_date(vol, ln, []), ln) for ln in notes.lines]
        rows.sort(key=lambda r: r.date)
        if notes.summary:
            rows.insert(0, Row(lists._first_date(vol), f"Summary: {notes.summary}"))
        out.append((f"### {vol}", rows))
    return out


def subject_names(name: str, text: str) -> list[str]:
    """What the page's subject is called: its title, its file name, and any `aliases` in its
    frontmatter."""
    fm = split_frontmatter(text)[0] or {}
    aliases = fm.get("aliases") or []
    aliases = aliases if isinstance(aliases, list) else [aliases]
    out: dict[str, str] = {}
    for n in (str(x or "").strip() for x in (fm.get("title"), name[:-3], *aliases)):
        if len(n) > 1:
            out.setdefault(n.casefold(), n)
    return list(out.values())


def names_re(names: list[str]) -> re.Pattern[str]:
    """One of ``names`` as whole words, any case."""
    return re.compile(rf"(?<!\w)(?:{'|'.join(map(re.escape, names))})(?!\w)", re.IGNORECASE)


def _body_lines(text: str) -> list[str]:
    """The lines of a page's record: its body without the sections a dream writes and without
    History. A line of a superseded block that opened above it says so, being read alone."""
    body = "".join(p for p in derived.split(derived.without(text))[1] if not _is_history(p))
    spans = ck.superseded_spans(body)
    out, at = [], 0
    for line in body.splitlines(keepends=True):
        inside = next((a for a, b in spans if a < at < b), None)
        shown = line.strip()
        if inside is not None and shown:
            m = rollover.DATE_RE.search(body, inside)
            shown = f"(superseded {m.group(0) if m else ''}) {shown}"
        out.append(shown)
        at += len(line)
    return out


def mentions(wiki: Path, name: str, names: list[str], own: set[str]) -> list[Block]:
    """The lines that name the subject on the other hub pages, and among the notes on history
    files not its own, as `file: line` in date order, a block per month. Other pages' Current
    state and Turning points are left out, as the page's own are: a summary is no evidence."""
    if not names:  # a title of one letter names nothing
        return []
    rx, dates = names_re(names), SourceDates(wiki)
    found: list[tuple[str, str, int, str]] = []

    def take(rel: str, lines: list[str]) -> None:
        for i, line in enumerate(lines):
            if line and rx.search(line):
                cited = sorted(d for d in (dates(int(c)) for c, _ in ck.CITE_RE.findall(line)) if d)
                found.append((line_date(rel, line, cited), rel, i, f"{rel}: {line}"))

    for p in page_files(wiki):
        if p.name != name and not p.name.startswith("source-"):
            take(p.name, _body_lines(read_text(p)))
    for vol in sorted(rollover.volumes_in(wiki) - own):
        take(vol, (read_notes(wiki, vol) or Notes()).lines)
    found.sort(key=lambda r: (r[0] or "9999", r[1], r[2]))
    months: dict[str, list[Row]] = {}
    for when, _, _, text in found:
        row = Row(when, text)
        months.setdefault(row.month, []).append(row)
    return [(f"## {m}", rows) for m, rows in months.items()]


@dataclass
class Record:
    """What a page's steps read of its subject (record.md), and what did not fit: {part: Cut}."""

    text: str
    cut: dict[str, Cut] = field(default_factory=dict)


PARTS = (
    "The page's own entries",
    "Notes on the page's history files",
    "From other pages, and from notes on their history files",
)


def gather_record(wiki: Path, name: str, text: str, pt: PageType | None, cap: int) -> Record:
    """The subject's dated record within ``cap``: the page's own entries, then the notes on its
    history files, then what the rest of the wiki says about it, each part in date order. A
    part gets the room those before it leave."""
    vols = own_volumes(wiki, name, text)
    names = subject_names(name, text)
    parts = [
        (own_blocks(text, pt), "\n\n"),
        (notes_blocks(wiki, vols), "\n"),
        (mentions(wiki, name, names, set(vols)), "\n"),
    ]
    room = cap - 2_500  # the headings here, what was cut, and the breaks in long lines
    out, cut = [], {}
    for (blocks, gap), what in zip(parts, PARTS, strict=True):
        body, gone = fit(blocks, room, gap) if blocks else ("(nothing)\n", {})
        if gone:
            cut[what] = gone
        room -= size(body)
        out.append(f"# {what}\n\n{body or '(left out: no room)'}\n")
    head = f"The record of {name}. Its subject goes by: {', '.join(names)}.\n{cut_note(cut)}\n"
    return Record(head + "\n".join(out), cut)


def cut_note(cut: dict[str, Cut]) -> str:
    """One line for the model, and for the log, on what did not fit."""
    if not cut:
        return ""
    parts = []
    for what, months in cut.items():
        shown = [f"{m} {kept} of {found}" for m, (kept, found) in sorted(months.items())]
        parts.append(f"{what} ({_names(shown, 12)})")
    return f"Cut to fit, every month keeping an equal share: {'; '.join(parts)}.\n"


def recent_sources(wiki: Path, text: str, cap: int) -> str:
    """The raw text of the sources the page cites or lists, newest first, within ``cap``: whole
    while they fit, the one that does not cut at a line's end. "" when this job carries the
    text of none of them."""
    versions, known = lg.source_versions(wiki), lg.known_sources(wiki)  # versions: text here
    listed = (split_frontmatter(text)[0] or {}).get("sources")
    mine = set(map(str, listed)) if isinstance(listed, list) else set()
    mine |= {known.get(int(c), "") for c, _ in ck.CITE_RE.findall(text)}
    latest = {fname: sid for sid, (fname, _) in sorted(versions.items())}  # an edited one's last
    rows = [(source_date(wiki, f), sid, f) for f, sid in latest.items() if f in mine]
    out, room = [], cap
    for when, sid, fname in sorted(rows, reverse=True):
        head = f"----- s{sid} \u00b7 {when or 'undated'} \u00b7 {fname} BEGINS -----\n"
        foot = f"\n----- s{sid} ENDS -----\n\n"
        body = wrap(versions[sid][1].strip())
        room -= size(head) + size(foot)
        if room < min(size(body), 2_000):  # not worth a stub
            break
        shown = clip(body, room)
        out.append(head + shown + foot)
        room -= size(shown)
        if shown != body:
            break
    return "".join(out)


# ---------------------------------------------------------------- a step's input


def corrections_shown(wiki: Path) -> tuple[list[str], list[str]]:
    """(the owner's standing corrections as every step is given them, the names of those left
    out). When they do not fit CONTEXT_MAX beside the lens the oldest, by file name, give way."""
    room = CONTEXT_MAX - size(lens_text(wiki).strip())
    shown: list[str] = []
    left_out: list[str] = []
    for name in sorted(current_corrections(wiki), reverse=True):
        block = f"## {name}\n\n{read_text(Path(wiki) / 'lens' / 'corrections' / name).strip()}\n"
        if left_out or size(block) > room:
            left_out.insert(0, name)
            continue
        room -= size(block)
        shown.insert(0, block)
    return shown, left_out


def context_text(wiki: Path) -> str:
    """The lens and the owner's standing corrections, as every step is given them."""
    shown, left_out = corrections_shown(wiki)
    note = f"\n(Left out for length: {_names(left_out)}.)\n" if left_out else ""
    corrections = "\n".join(shown) or "(none)\n"
    lens = lens_text(wiki).strip()
    return f"# The lens\n\n{lens}\n\n# The owner's corrections\n\n{corrections}{note}"


def render_input(wiki: Path, step: str, given: list[str], tail: str = "") -> str:
    """dream_input.md: the instructions of ``step``, what it is ``given``, the lens and the
    owner's corrections, and last what it judges or has to fix."""
    items = "".join(f"- {g}\n" for g in given)
    return (
        f"{instructions(step)}\n\n---\n\n# What you are given\n\n{items}\n"
        f"{context_text(wiki)}" + (f"\n{tail}" if tail else "")
    )


def again(earlier: str, findings: list[str], cap: int = 14_000) -> str:
    """The end of a further attempt's input: the latest one, within ``cap``, and what to fix."""
    listed = "".join(f"- {f}\n" for f in findings)
    return (
        f"# Your latest attempt\n\n{clip(earlier.strip() or '(nothing usable)', cap)}\n\n"
        f"# The checker's findings on it: fix every one\n\n{clip(listed, 8_000)}"
    )


def recheck(cmp: dict, judged: str) -> str:
    """The end of a re-check's input: the earlier check, and the attempt it judged. Without
    them the checker judges unchanged text afresh each time, and no rewrite settles."""
    kept = ("old_claims", "unsupported_new_claims", "gain")
    text = json.dumps({k: cmp.get(k) for k in kept}, ensure_ascii=False, indent=1)
    return (
        "# This is a re-check. The earlier check\n\n"
        f"{clip(text, 24_000)}\n\n# The attempt it judged\n\n{clip(judged.strip(), 14_000)}\n"
    )


def still_quoted(wiki: Path, claims: list[dict]) -> list[str]:
    """Findings for old claims the comparison could not find evidence for (`not_found`) though
    a quote they carry stands in its source: the record is partly a digest, so what it lacks
    may still be so."""
    sources, out = lg.source_versions(wiki), []
    for c in claims:
        cites = [m for m in ck.CITE_RE.finditer(c["claim"]) if c["status"] == NOT_FOUND]
        stands = []
        for m in cites:
            _, text = sources.get(int(m.group(1)), ("", ""))
            if normalize_ws(m.group(2)) in normalize_ws(text):
                stands.append(m.group(0))
        if stands:
            out.append(f"Lost: {normalize_ws(c['claim'])} (Its quote stands in its source.)")
    return out


def page_room(wiki: Path, old_state: str) -> int:
    """How much of NODE_MAX a page's record and recent sources may take: what is left beside
    the longest instructions, the context, the old section, the new one, and an earlier
    attempt with what the checker said of it. TooBig when that is too little to dream from."""
    longest = max(size(instructions(s)) for s in ("story", "now", "compare"))
    fixed = longest + size(context_text(wiki)) + size(old_state) + 4 * SECTION_ROOM
    if (room := NODE_MAX - fixed) < ROOM_MIN:
        raise TooBig(
            f"its Current state ({size(old_state):,} characters), the lens and the corrections "
            f"leave {max(room, 0):,} characters for its record; it needs {ROOM_MIN:,}"
        )
    return room


def listed(name: str, text: str, what: str) -> str:
    """An input file as dream_input.md lists it, with its length: a read stops at 2,000 lines."""
    return f".wiki/work/{name} ({wrap(text).count(chr(10)) + 1:,} lines): {what}"


def page_given(name: str, title: str, kind: str, lens: str, record: str, recent: str) -> list[str]:
    """What the story, now and compare steps are told they have."""
    block = lens_type_block(lens, type_key(kind)) if kind else "(the page names no type)"
    page = f"The page: {name}, titled {title!r}, type {kind or '?'}. Its type, as the lens has it:"
    return [
        f"{page}\n\n{block}\n",
        listed(RECORD, record, "the subject's dated record."),
        listed(RECENT, recent, "the text of the most recent sources the page cites, newest first.")
        if recent
        else "Recent source text: none. This job does not carry the text of the page's sources "
        "(_sources/).",
    ]


# ---------------------------------------------------------------- the two sections


def section_findings(wiki: Path, name: str, page: str, section: str, record: str) -> list[str]:
    """What the engine's own citation and link checks find in ``section``, taken alone, with
    the sources it cites listed as the page will list them - so lint finds nothing new in it
    either. A quote the record holds stands when its source's text is not in this job: it was
    checked when it was first written."""
    sources, known = lg.source_versions(wiki), lg.known_sources(wiki)
    head = derived.split(_with_sources(wiki, page, section))[0]
    stands = " ".join(
        m.group(0) for m in ck.CITE_RE.finditer(record) if int(m.group(1)) not in sources
    )
    only = head + "\n" + section
    return ck.check_citations(name, only, sources, stands, known) + ck.check_links(name, only, wiki)


def _with_sources(wiki: Path, page: str, *sections: str) -> str:
    """``page`` with the files ``sections`` cite added to its frontmatter `sources:`."""
    known = lg.known_sources(wiki)
    ids = sorted({int(c) for s in sections for c, _ in ck.CITE_RE.findall(s)})
    return rollover.add_sources(page, [known[i] for i in ids if i in known])


def real_date(d: str) -> bool:
    """``d`` (YYYY, YYYY-MM or YYYY-MM-DD) is a date there is."""
    try:
        date.fromisoformat(f"{d}-01-01"[:10])
    except ValueError:
        return False
    return True


ENTRY_RE = re.compile(r"^- (\d{4}(?:-\d{2}){0,2}):\s+(\S.*)$")
NONE_RE = re.compile(r"none\.?", re.IGNORECASE)


def read_story(answer: str) -> tuple[list[tuple[str, str]], list[str]]:
    """The story step's answer as (date, text) entries, oldest first - none for `None.` - and
    what is wrong with its form."""
    section = "".join(p for p in pieces(unfence(answer)) if ck.is_turning_points(p))
    if not section:
        return [], ["no `## Turning points` section"]
    lines = [ln for ln in section.splitlines()[1:] if ln.strip()]
    if not lines:
        return [], ["`## Turning points` is empty: write `None.` when there are none"]
    if len(lines) == 1 and NONE_RE.fullmatch(lines[0].strip()):
        return [], []
    entries: list[tuple[str, str]] = []
    problems = []
    for line in lines:
        plain = line.replace("**", "", 2) if line.startswith("- **") else line  # a bold date
        if m := ENTRY_RE.match(plain):
            entries.append((m.group(1), normalize_ws(m.group(2))))
            if not real_date(m.group(1)):
                problems.append(f"{m.group(1)} is not a date: {line[:120]!r}")
        elif entries and line[:1] in " \t":
            entries[-1] = (entries[-1][0], f"{entries[-1][1]} {normalize_ws(line)}")
        else:
            problems.append(f"not an entry (`- YYYY-MM-DD: ...`): {line.strip()[:120]!r}")
    return sorted(entries, key=lambda e: e[0]), problems


def render_story(entries: list[tuple[str, str]]) -> str:
    return "## Turning points\n\n" + "".join(f"- {d}: {t}\n" for d, t in entries) if entries else ""


def check_story(
    wiki: Path, name: str, page: str, answer: str, record: str
) -> tuple[str, list[str]]:
    """(the Turning points section to write - "" for none -, what keeps it off the page)."""
    entries, problems = read_story(answer)
    section = render_story(entries)
    if len(entries) > MAX_ENTRIES:
        problems.append(f"{len(entries)} entries: at most {MAX_ENTRIES}")
    chars = len(section.partition("\n\n")[2])
    if chars > STORY_MAX:
        problems.append(f"{chars:,} characters: at most {STORY_MAX:,}, citations included")
    for when, text in entries:
        if not ck.CITE_RE.search(text) and not OWNER_RE.search(text):
            problems.append(f"entry without a citation: {when}: {text[:120]!r}")
        for f in ck.HISTORY_FILE_RE.findall(text):
            if contained_file(wiki, f"history/{f}") is None:
                problems.append(f"links history/{f}, which does not exist: {when}")
    if section:
        problems += section_findings(wiki, name, page, section, record)
    return section, problems


def check_now(wiki: Path, name: str, page: str, answer: str, record: str) -> tuple[str, list[str]]:
    """(the Current state section to write, what keeps it off the page)."""
    text = unfence(answer)
    segs = pieces(text)
    mine = [p for p in segs if ck.is_current_state(p)]
    if len(mine) != 1:
        return "", ["the answer is not one `## Current state (as of YYYY-MM-DD)` section"]
    heading, _, body = mine[0].partition("\n")
    heading, body = heading.strip(), body.strip()
    problems = [
        f"another section than Current state: {p.splitlines()[0]!r}"
        for p in segs[1:]
        if not ck.is_current_state(p)
    ]
    if not ck.CURRENT_STATE_FORMAT.match(heading) or not real_date(heading[-11:-1]):
        want = "## Current state (as of YYYY-MM-DD)"
        return "", [*problems, f"the heading must read `{want}`, not {heading!r}"]
    if not body:
        problems.append("the section is empty")
    if unclosed_fence(body) is not None:
        problems.append("a code fence in it never closes")
    section = f"## Current state (as of {_as_of(wiki, heading[-11:-1], body, record)})\n\n{body}\n"
    return section, problems + section_findings(wiki, name, page, section, record)


def _as_of(wiki: Path, given: str, body: str, record: str = "") -> str:
    """The section's date: ``given``, unless it is earlier than the latest source the section
    cites, or later than every source the wiki has and every dated entry of the ``record`` (some
    sources have no date of their own); then the latest it cites (or has). A heading must not
    make a page look fresher, or staler, than what it rests on."""
    dates = SourceDates(wiki)
    entries = (m.group(1) for m in ENTRY_DAY_RE.finditer(record))
    newest = max([d for d in map(dates, dates.known) if d] + list(entries), default=given)
    cited = max((d for c, _ in ck.CITE_RE.findall(body) if (d := dates(int(c)))), default="")
    return given if cited <= given <= newest else cited or newest


# ---------------------------------------------------------------- comparing old and new


def read_json(answer: str) -> tuple[dict, list[str]]:
    try:
        data = json.loads(unfence(answer))
    except ValueError as e:
        return {}, [f"not valid JSON: {e}"]
    return (data, []) if isinstance(data, dict) else ({}, ["not a JSON object"])


def _items(data: dict, name: str, fields: tuple[str, ...]) -> tuple[list[dict], list[str]]:
    """The list ``data[name]`` as objects holding each of ``fields`` as text ("" when the model
    left one out), and what is wrong with it."""
    rows = data.get(name)
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        return [], [f"`{name}` is not a list of objects"]
    return [{f: str(r.get(f) or "").strip() for f in fields} for r in rows], []


def read_compare(answer: str, had_old: bool) -> tuple[dict, list[str]]:
    """The compare step's answer, in the shape data/dream/compare.md gives, and what is wrong
    with it. With no old section (``had_old`` False) the old claims are not looked at."""
    data, problems = read_json(answer)
    if problems:
        return {}, problems
    old, p1 = _items(data, "old_claims", ("claim", "status", "evidence", "found_in", "note"))
    new, p2 = _items(data, "unsupported_new_claims", ("claim", "problem", "evidence", "supports"))
    problems = p2 + (p1 if had_old else [])
    if had_old and not p1 and not old:
        problems.append("`old_claims` is empty: account for every claim in the old section")
    for c in old if had_old else []:
        if c["status"] not in STATUSES:
            problems.append(f"status {c['status']!r} is not one of {', '.join(STATUSES)}")
        if not c["claim"]:
            problems.append("an old claim without its text")
    if any(not c["claim"] for c in new):
        problems.append("an unsupported new claim without its text")
    if not isinstance(data.get("gain", ""), str):
        problems.append("`gain` is not text")
    out = {
        "old_claims": old if had_old else [],
        "unsupported_new_claims": new,
        "gain": str(data.get("gain") or "").strip(),
    }
    return out, list(dict.fromkeys(problems))


def verdict(cmp: dict, had_old: bool, last: bool) -> tuple[str, str]:
    """What a comparison decides, and why: AGAIN (the new section goes back; not when this is
    the ``last`` comparison), REPLACED or KEPT_OLD."""
    lost = [c for c in cmp["old_claims"] if c["status"] == LOST]
    unsupported = cmp["unsupported_new_claims"]
    if lost or unsupported:
        why = f"{len(lost)} claim(s) lost, {len(unsupported)} new claim(s) without support"
        return (KEPT_OLD, f"after {ROUNDS} comparisons: {why}") if last else (AGAIN, why)
    wrong = [c for c in cmp["old_claims"] if c["status"] in (UNSUPPORTED, OVERTAKEN)]
    if had_old and not cmp["gain"] and not wrong:
        return KEPT_OLD, "nothing gained: only the wording would differ"
    return REPLACED, cmp["gain"] or (
        "it corrects what no longer held" if had_old else "the page had none"
    )


def compare_findings(cmp: dict) -> list[str]:
    """The comparison as findings for the writer, who has not seen the old section and is not
    shown it: what to restore, with its citation, and what to correct or cut."""
    out = []
    for c in cmp["old_claims"]:
        if c["status"] == LOST:
            cite = f" Citation: {c['evidence']}" if c["evidence"] else ""
            out.append(f"Lost: {(c['note'] or c['claim']).rstrip('.')}.{cite}")
    for c in cmp["unsupported_new_claims"]:
        most = f" At most: {c['supports'].rstrip('.')}." if c["supports"] else ""
        near = f" Closest evidence: {c['evidence']}" if c["evidence"] else ""
        out.append(f"Unsupported: {c['claim']!r}: {c['problem'].rstrip('.')}.{most}{near}")
    return [normalize_ws(f) for f in out]


# ---------------------------------------------------------------- writing a page

RELATED_RE = re.compile(r"^Related: \[\[([^\]|\n]+)\]\]")


def related_lines(section: str) -> list[str]:
    """The `Related:` lines of a section: the links the step across the pages added."""
    return [ln.strip() for ln in section.splitlines() if RELATED_RE.match(ln)]


def without_related(section: str) -> str:
    """``section`` without its `Related:` lines and the blank lines they stood in."""
    if not related_lines(section):
        return section
    lines = [ln for ln in section.splitlines() if not RELATED_RE.match(ln)]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).rstrip("\n") + "\n"


def add_related(section: str, lines: list[str]) -> str:
    """``section`` with ``lines`` after its content, each a paragraph of its own."""
    return section.rstrip() + "\n\n" + "\n\n".join(lines) + "\n" if lines else section


def compose(wiki: Path, name: str, page: str, *, state: str | None, story: str | None) -> str:
    """Page ``name`` as a dream leaves it. ``state`` and ``story`` as `derived.put` takes them:
    None leaves that section as it is, "" takes it off. The links under a section that is
    replaced stay under the new one (or go to Current state, when Turning points go), each
    history file gets its summary in the History list, and the frontmatter gains the sources
    the new sections cite."""

    def links(section: str) -> list[str]:
        pairs = [(ln, RELATED_RE.match(ln)) for ln in related_lines(section)]
        return [ln for ln, m in pairs if m and live_page(wiki, f"{m.group(1)}.md")]

    old = derived.current_state(page)
    loose = links(derived.turning_points(page)) if story is not None else []
    if story:
        story, loose = add_related(story, loose), []
    if state:
        state = add_related(state, [*links(old), *loose])
    elif state is None and old and loose:
        state = add_related(old, loose)
    out = derived.put(page, state=state, story=story, kept=_kept_names(wiki, page))
    notes = {v: read_notes(wiki, v) for v in own_volumes(wiki, name, page)}
    out = set_summaries(out, {v: n.summary for v, n in notes.items() if n and n.summary})
    return _with_sources(wiki, out, state or "", story or "")


def _rest(text: str) -> tuple[dict | None, str, str]:
    """What of a page no dream may change: its frontmatter but `sources` (parsed), its
    frontmatter as written, and its body without the two sections and without the History
    list's summaries."""
    head, segs = derived.split(derived.without(text))
    fm = split_frontmatter(head)[0]
    fixed = {k: v for k, v in fm.items() if k != "sources"} if fm is not None else None
    return fixed, head, "".join(_history_items(p, None) if _is_history(p) else p for p in segs)


def changed_outside(name: str, before: str, after: str) -> list[str]:
    """The invariant of every write here, checked on its own: outside Current state, Turning
    points and the History list's summaries the page is byte for byte as it was - but for the
    line end its last line needs when it had none and a section follows it now - and its
    frontmatter changes in `sources` only, which it can only gain."""
    (fm, head, body), (new_fm, new_head, new_body) = _rest(before), _rest(after)
    same = body == new_body or (not body.endswith("\n") and new_body == body + "\n")
    if same and (head == new_head or (fm == new_fm and lists._sources_added(head, new_head))):
        return []
    return [f"{name}: the page would change outside its Current state and Turning points"]


def new_lint(wiki: Path, name: str, before: str, after: str) -> list[str]:
    """The `wiki-weaver lint` findings on page ``name`` that ``after`` has and ``before`` does
    not. Quotes whose source's text this job does not carry are left aside, as reweave's gate
    leaves them (`reweave.gate_lint`)."""
    sources, known = lg.source_versions(wiki), lg.known_sources(wiki)
    old = Counter(ck.lint_page(name, before, wiki, sources, known))
    new = Counter(ck.lint_page(name, after, wiki, sources, known))
    return sorted(e for e in (new - old).elements() if NOT_VERIFIABLE not in e)


def sections_sha(text: str) -> str:
    """The two sections as the dream wrote them, the links added under them since aside: what
    `--undo` compares before it puts the previous ones back."""
    parts = (derived.current_state(text), derived.turning_points(text))
    return sha256_text("\n".join(without_related(p).strip() for p in parts))


def previous_rel(name: str) -> str:
    return f"{PREVIOUS_DIR}/{name}"


def render_previous(name: str, run_id: str, page: str) -> str:
    """The sections a dream is about to replace, as they stand on ``page``."""
    old = derived.current_state(page), derived.turning_points(page)
    note = f"What {name} said before {run_id}. `wiki-weaver dream --undo {name}` puts it back."
    if not any(old):
        note += " It had neither section."
    return f"<!-- {note} -->\n\n" + "".join(old)


def copy_stands(wiki: Path, name: str, before: str, after: str) -> bool:
    """Whether the copy of what page ``name`` said before its last dream is still the one to go
    back to: this dream changes neither section, and nothing has since that one. Then it is
    left as it is, or the page's last real change could no longer be undone."""
    was = (read_state(wiki)["pages"].get(name) or {}).get("sections_sha256")
    copy = (Path(wiki) / previous_rel(name)).is_file()
    return copy and sections_sha(before) == sections_sha(after) == was


def page_entry(
    wiki: Path, name: str, before: str, after: str, run_id: str, earlier: dict | None = None
) -> dict:
    """The page's entry in state.json once ``after`` is on disk. ``earlier`` is its entry until
    now, when the copy to go back to is still that dream's (copy_stands)."""
    was = (split_frontmatter(before)[0] or {}).get("sources") or []
    now = (split_frontmatter(after)[0] or {}).get("sources") or []
    added = [*((earlier or {}).get("sources_added") or []), *(s for s in now if s not in was)]
    return {
        "sha256": page_sha(after),
        "history": own_volumes(wiki, name, after),
        "dreamed": now_iso(),
        "run_id": run_id,
        "sections_sha256": sections_sha(after),
        "sources_added": added,
    }


def undone(wiki: Path, name: str) -> str:
    """Page ``name`` with the Current state and Turning points it had before its last dream,
    and without the sources only the dream's sections cited. Refused when there is nothing to
    put back, or when either section changed since the dream."""
    if live_page(wiki, name) is None:
        raise Refused(f"{name}: no page of this name at the wiki's root")
    entry, prev = read_state(wiki)["pages"].get(name), Path(wiki) / previous_rel(name)
    if not entry or not prev.is_file():
        raise Refused(f"{name}: no dream to undo ({previous_rel(name)} is not there)")
    page = page_text(wiki, name)
    if sections_sha(page) != entry.get("sections_sha256"):
        raise Refused(
            f"{name}: its Current state or Turning points changed since the dream of "
            f"{str(entry.get('dreamed'))[:10]} ({entry.get('run_id')}), and undoing it would lose "
            f"that change. What the page said before is in {previous_rel(name)}"
        )
    old = prev.read_bytes().decode("utf-8")
    text = derived.put(
        page,
        state=derived.current_state(old),
        story=derived.turning_points(old),
        kept=_kept_names(wiki, page),
    )
    text = _drop_sources(wiki, text, entry.get("sources_added") or [])
    (fm, _, body), (new_fm, _, new_body) = _rest(page), _rest(text)
    if text == page or fm != new_fm or body != new_body:
        why = "changed neither section" if text == page else "cannot be taken back cleanly"
        raise Refused(f"{name}: its last dream {why}; nothing was undone")
    return text


def undo(wiki: Path, name: str) -> list[str]:
    """Write `undone` page ``name``. It then stays as it is until it changes: it is not due.
    Returns the paths written."""
    text, state = undone(wiki, name), read_state(wiki)
    page, prev = Path(wiki) / name, Path(wiki) / previous_rel(name)
    atomic_write_text(page, text, page.stat().st_mode & 0o777)
    state["pages"][name].update(
        sha256=page_sha(text),
        sections_sha256=sections_sha(text),
        sources_added=[],
        undone=now_iso(),
    )
    write_state(wiki, state)
    prev.unlink()
    return [name, STATE_REL, previous_rel(name)]


def _drop_sources(wiki: Path, text: str, files: list[str]) -> str:
    """``text`` without those of ``files`` in its `sources:` that it no longer cites."""
    known = lg.known_sources(wiki)
    cited = {known.get(int(c)) for c, _ in ck.CITE_RE.findall(text)}
    gone = [f for f in files if f not in cited]
    fm = split_frontmatter(text)[0]
    m = derived.FRONTMATTER_RE.match(text)
    if not gone or fm is None or m is None:
        return text
    left = [s for s in fm.get("sources") or [] if s not in gone]
    inner = rollover._set_sources(m.group(1), left)
    out = text[: m.start(1)] + inner + text[m.end(1) :]
    return out if split_frontmatter(out)[0] == {**fm, "sources": left} else text


# ---------------------------------------------------------------- across the pages


def hubs_with_sections(wiki: Path) -> list[tuple[str, str, str]]:
    """(page, type key, its Current state and Turning points) for every hub page that has
    either, by type and name."""
    out = []
    for p in page_files(wiki):
        if p.name.startswith("source-"):
            continue
        text = read_text(p)
        both = derived.current_state(text).strip() + "\n\n" + derived.turning_points(text).strip()
        if both.strip():
            kind = type_key(str((split_frontmatter(text)[0] or {}).get("type") or ""))
            out.append((p.name, kind, both.strip()))
    return sorted(out, key=lambda x: (x[1], x[0]))


def _shown(name: str, kind: str, both: str) -> str:
    return f"# [[{name[:-3]}]] ({kind or 'no type'})\n\n{both}\n\n"


def across_groups(hubs: list[tuple[str, str, str]], cap: int) -> list[list[str]]:
    """The pages in groups whose sections, with the dates of the sources they cite, fit ``cap``
    together, page types kept together: a type is split only when it does not fit alone, and
    small ones share a group."""
    types: dict[str, list[tuple[str, int]]] = {}
    for name, kind, both in hubs:
        dates = DATE_LINE * len({c for c, _ in ck.CITE_RE.findall(both)})
        n = size(wrap(_shown(name, kind, both))) + dates
        types.setdefault(kind, []).append((name, min(n, cap)))
    groups: list[list[str]] = []
    room = 0
    for pages in types.values():
        if groups and sum(n for _, n in pages) > room:
            room = 0  # the type starts a group of its own rather than being split
        for name, n in pages:
            if not groups or n > room:
                groups.append([])
                room = cap
            groups[-1].append(name)
            room -= n
    return groups


def index_lines(wiki: Path, shown: str, cap: int) -> str:
    """index.md's line for each hub page, opening with its `[[name]]`; and the date of each
    source ``shown`` cites, which its statements are dated by. Over ``cap`` the index is cut,
    and the dates only when they do not fit without it."""
    idx = contained_file(wiki, "index.md")
    lines = []
    for ln in slim_index(read_text(idx)).splitlines() if idx else []:
        m = LINK_LINE_RE.match(ln)
        if m and m.group(2).endswith(".md"):
            ln = f"- [[{m.group(2)[:-3]}]] {m.group(1)}{ln[m.end() :]}"
        lines.append(ln)
    text = "\n".join(lines).strip()
    missing = [
        p.stem
        for p in page_files(wiki)
        if not p.name.startswith("source-") and f"[[{p.stem}]]" not in text
    ]
    text += "".join(f"\n- [[{stem}]]" for stem in missing)
    dates = SourceDates(wiki)
    ids = sorted({int(c) for c, _ in ck.CITE_RE.findall(shown)})
    dated = "".join(f"- s{i}: {dates(i) or 'unknown'}\n" for i in ids)
    foot = clip(f"\n\n# Dates of the sources cited, by id\n\n{dated or '(none)'}\n", cap - 1_000)
    return clip(f"# The index\n\n{text}", cap - size(foot)) + foot


def across_inputs(wiki: Path, pages: list[str], findings: str = "") -> dict[str, str]:
    """The input files of the across step for one group of ``pages``. A page too long for a
    group of its own is cut; then the index gives way to what is left."""
    group = [h for h in hubs_with_sections(wiki) if h[0] in pages]
    shown = clip("".join(_shown(*h) for h in group), across_room(wiki))
    left = NODE_MAX - _across_fixed(wiki) - size(shown)
    index = index_lines(wiki, shown, min(FILE_MAX, left) - 1_000)
    given = [
        listed(INDEX, index, "the index, a line per page by its [[name]], and the sources' dates."),
        listed(SECTIONS, shown, f"the Current state and Turning points of {len(group)} pages."),
    ]
    text = render_input(wiki, "across", given, findings)
    return {INPUT: text, INDEX: index, SECTIONS: shown}


def _across_fixed(wiki: Path) -> int:
    """What the across step reads beside the index and the pages: the instructions, the context
    and, on a second attempt, the first one with the findings on it."""
    return size(instructions("across")) + size(context_text(wiki)) + 2 * SECTION_ROOM


def across_room(wiki: Path) -> int:
    """How much of a group's inputs its pages may take, with the dates of the sources they cite:
    what the rest leaves beside the whole index, and ROOM_MIN when that is less."""
    index = size(index_lines(wiki, "", FILE_MAX))
    return max(min(FILE_MAX, NODE_MAX - _across_fixed(wiki) - index) - 2_000, ROOM_MIN)


SIDE = ("page", "statement", "date")


def read_across(answer: str) -> tuple[dict, list[str]]:
    """The across step's answer, in the shape data/dream/across.md gives, and what is wrong
    with it."""
    data, problems = read_json(answer)
    if problems:
        return {}, problems
    links, p1 = _items(data, "links", ("from", "to", "relation", "evidence"))
    clashes, p2 = _items(data, "contradictions", ("about", "settled_by", "why"))
    missing, p3 = _items(data, "missing_pages", ("subject", "page_type", "question"))
    problems = p1 + p2 + p3
    for c, raw in zip(clashes, data.get("contradictions") or [], strict=False):
        for side in ("a", "b"):
            got = raw.get(side)
            if not isinstance(got, dict):
                problems.append(f"a contradiction's `{side}` is not an object")
                got = {}
            c[side] = {k: str(got.get(k) or "").strip() for k in SIDE}
    for m, raw in zip(missing, data.get("missing_pages") or [], strict=False):
        m["mentions"], bad = _items(raw, "mentions", ("page", "statement"))
        problems += bad
    out = {"contradictions": clashes, "links": links, "missing_pages": missing}
    return out, list(dict.fromkeys(problems))


def page_name(ref: str) -> str:
    """A page as the model names it - `x`, `x.md`, `[[x]]`, `[[x|label]]` - as its file."""
    slug = ref.strip().strip("`").removeprefix("[[").removesuffix("]]").split("|")[0].strip()
    return slug if slug.endswith(".md") else f"{slug}.md"


def check_proposals(wiki: Path, answers: list[dict]) -> tuple[dict, list[dict]]:
    """(the proposals, those dropped with why). Every statement a proposal quotes must be on the
    page it names, whitespace aside; a link's evidence on either of its two pages; and a missing
    page needs mentions that stand on two pages or more. A proposal made twice counts once."""
    texts: dict[str, str | None] = {}

    def says(name: str, statement: str) -> bool:
        if name not in texts:
            p = live_page(wiki, name)
            texts[name] = normalize_ws(read_text(p)) if p else None
        want = normalize_ws(statement).removeprefix("- ")
        return bool(want) and want in (texts[name] or "")

    out: dict[str, list[dict]] = {"contradictions": [], "links": [], "missing_pages": []}
    dropped: list[dict] = []
    seen: set[tuple] = set()

    def keep(kind: str, item: dict, mark: tuple, why: str) -> None:
        if why:
            dropped.append({"kind": kind, "why": why, "proposal": item})
        elif (kind, *mark) not in seen:
            seen.add((kind, *mark))
            out[kind].append(item)

    for answer in answers:
        for c in answer["contradictions"]:
            for s in ("a", "b"):
                c[s]["page"] = page_name(c[s]["page"])
            bad = [c[s]["page"] for s in ("a", "b") if not says(c[s]["page"], c[s]["statement"])]
            why = f"its statement is not on {_names(bad)}" if bad else ""
            keep("contradictions", c, (c["a"]["statement"], c["b"]["statement"]), why)
        for ln in answer["links"]:
            ln["from"], ln["to"] = page_name(ln["from"]), page_name(ln["to"])
            stands = says(ln["from"], ln["evidence"]) or says(ln["to"], ln["evidence"])
            why = "" if stands else f"its evidence is on neither {ln['from']} nor {ln['to']}"
            keep("links", ln, (ln["from"], ln["to"]), why)
        for m in answer["missing_pages"]:
            for x in m["mentions"]:
                x["page"] = page_name(x["page"])
            m["mentions"] = [x for x in m["mentions"] if says(x["page"], x["statement"])]
            few = len({x["page"] for x in m["mentions"]}) < 2
            why = "fewer than two pages say what it quotes" if few else ""
            keep("missing_pages", m, (m["subject"].casefold(),), why)
    return out, dropped


def linked_pages(text: str) -> set[str]:
    """The pages ``text`` links to, as files: `[[x]]` and `[label](x.md)` alike."""
    body = split_frontmatter(text)[1]
    wiki_links = {page_name(m.group(1)) for m in ck.WIKILINK_RE.finditer(body)}
    return wiki_links | {
        m.group(1).strip("<>").split("#")[0].removeprefix("./")
        for m in ck.MD_LINK_RE.finditer(body)
    }


def add_links(wiki: Path, links: list[dict]) -> dict[str, str]:
    """{page: its new text} for the ``links`` to carry out, each one's `status` set to `added`,
    or to why it is only proposed. A link is one line, `Related: [[b]] (<relation>)`, under the
    page's Turning points, or its Current state when it has none; a page that a dream does not
    write gets none."""
    types = rollover.page_types(wiki)
    pages: dict[str, str] = {}
    added = 0
    for ln in links:
        src, dst = ln["from"], ln["to"]
        if got := unfit(wiki, src, types):
            ln["status"] = got[0]
            continue
        text = pages.get(src) or page_text(wiki, src)
        why = _why_not_linked(wiki, src, dst, text, added)
        relation = one_line(ln["relation"], RELATION_MAX).rstrip(".")
        if not why and not relation:
            why = "no relation given"
        if not why:
            story, line = derived.turning_points(text), [f"Related: [[{dst[:-3]}]] ({relation})"]
            new = derived.put(
                text,
                story=add_related(story, line) if story else None,
                state=None if story else add_related(derived.current_state(text), line),
                kept=_kept_names(wiki, text),
            )
            problems = changed_outside(src, text, new) or ck.check_links(src, new, wiki, text)
            why = problems[0] if problems else ""
        if not why:
            pages[src] = new
            added += 1
        ln["status"] = why or "added"
    return pages


def _why_not_linked(wiki: Path, src: str, dst: str, text: str, added: int) -> str:
    """Why the link ``src`` -> ``dst`` is left a proposal; "" when it can go on the page."""
    if dst.startswith("source-") or live_page(wiki, dst) is None:
        return f"{dst} is not a page of the wiki's own"
    if src == dst:
        return "a page does not link to itself"
    if dst in linked_pages(text):
        return "the page links there already"
    sections = derived.turning_points(text) + derived.current_state(text)
    if not sections:
        return "the page has neither Turning points nor Current state to put it under"
    if len(related_lines(sections)) >= LINKS_PER_PAGE:
        return f"the page has {LINKS_PER_PAGE} such links"
    if added >= LINKS_PER_RUN:
        return f"{LINKS_PER_RUN} links were added in this run"
    return ""


def render_proposals(run_id: str, found: dict, dropped: list[dict], failed: list[str]) -> str:
    """proposals.md: what a person may want to act on. Only links are carried out."""

    def said(s: dict) -> str:
        when = f" ({s['date'] or 'date unknown'})" if "date" in s else ""
        return f"  - {s['page']}{when}: {normalize_ws(s['statement'])}\n"

    def part(title: str, items: list[str]) -> str:
        return f"\n## {title}\n\n" + ("".join(items) or "None.\n")

    clashes = [
        f"- **{one_line(c['about'], 200)}** (settled by: "
        f"{c[c['settled_by']]['page'] if c['settled_by'] in ('a', 'b') else 'nothing'}). "
        f"{normalize_ws(c['why'])}\n{said(c['a'])}{said(c['b'])}"
        for c in found["contradictions"]
    ]
    links = [
        f"- {ln['from']} \u2192 {ln['to']} ({ln['status']}): {normalize_ws(ln['relation'])}\n"
        f"  - {normalize_ws(ln['evidence'])}\n"
        for ln in found["links"]
    ]
    missing = [
        f"- **{one_line(m['subject'], 200)}** ({m['page_type'] or 'no type'}): "
        f"{normalize_ws(m['question'])}\n{''.join(map(said, m['mentions']))}"
        for m in found["missing_pages"]
    ]
    head = (
        f"# Proposals across the pages ({run_id})\n\nA dream read every page's Current state and "
        "Turning points together. The links marked added are on the pages. Everything else is a "
        "proposal: nothing was done about it.\n"
    )
    out = [
        head,
        part("Contradictions", clashes),
        part("Links", links),
        part("Missing pages", missing),
    ]
    if dropped:
        out.append(f"\n{len(dropped)} proposal(s) dropped: a page does not say what they quote.\n")
    if failed:
        out.append(f"\nNot read this time: {'; '.join(failed)}.\n")
    return "".join(out)

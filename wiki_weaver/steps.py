"""Tool-node glue for the graphs: deterministic shell steps, no inference.

Each graph's parallelogram nodes run ``"$py" -m wiki_weaver.steps <step> [args]`` with the
corpus as the working directory. A step prints one routing token on its last stdout line.
"""

from __future__ import annotations

import difflib
import importlib
import itertools
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from . import checks as ck
from . import derived, lists, rollover
from . import ledger as lg
from . import result as rs
from .index_slim import slim_index
from .lens import parse_page_types
from .lib import (
    GIT_ID,
    MAX_SOURCE_CHARS,
    NON_PAGE_FILES,
    atomic_append_line,
    atomic_copy,
    atomic_temp_files,
    atomic_write_text,
    contained_file,
    corrections_dir,
    is_valid_slug,
    lens_path,
    page_files,
    schema_fragments,
    wiki_failed,
    wiki_inbox,
    wiki_sources,
    wiki_work,
)
from .sections import pieces
from .sources import (
    FRONTMATTER_RE,
    normalize_frontmatter,
    normalize_ws,
    page_frontmatter,
    read_text,
    sha256_file,
    source_meta,
    source_summary_slug,
)

WIKI = Path(".")
MAX_SLUGS = 8
MAX_ASK_PAGES = 6
LENS_HEADINGS = ("Purpose", "What matters", "People", "Question shapes", "Page types", "Owner")


# ---------------------------------------------------------------- helpers


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def jread(p: Path, default=None):
    return json.loads(p.read_text()) if p.exists() else default


def jwrite(p: Path, data) -> None:
    atomic_write_text(p, json.dumps(data, indent=2) + "\n")


def jappend(p: Path, row: dict) -> None:
    atomic_append_line(p, json.dumps(row, ensure_ascii=False))


def jlines(p: Path) -> list[dict]:
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text().splitlines() if line.strip()]


def git(*args: str, check: bool = True) -> str:
    r = subprocess.run(
        ["git", *GIT_ID, *args], cwd=WIKI, capture_output=True, text=True, check=False
    )
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout


def git_fatal(text: str) -> str | None:
    """The first ``fatal:`` line git printed, from ``fatal:`` on, or None. Git follows it
    with hint lines (e.g. how to add a safe.directory), so the last line is not the cause."""
    for line in (text or "").splitlines():
        i = line.find("fatal:")
        if i >= 0:
            return line[i:].strip()[:300]
    return None


def changed_paths() -> list[str]:
    """Paths changed since the last commit (tracked or untracked, not ignored)."""
    out = git("status", "--porcelain", "-z", "--untracked-files=all", "--no-renames")
    paths, parts, i = [], out.split("\0"), 0
    while i < len(parts):
        entry = parts[i]
        if not entry:
            i += 1
            continue
        code, path = entry[:2], entry[3:]
        paths.append(path)
        if code[0] in "RC":
            i += 1  # skip the rename source
        i += 1
    return paths


def root_md_changes() -> list[str]:
    return sorted(p for p in changed_paths() if "/" not in p and p.endswith(".md"))


def current() -> dict:
    return jread(wiki_work(WIKI) / "current.json", {}) or {}


def save_current(cur: dict) -> None:
    jwrite(wiki_work(WIKI) / "current.json", cur)


def record(run_dir: Path, row: dict) -> None:
    """One V1-shaped ledger row, mirrored into this batch's changes.jsonl. The run's
    in-progress result.json (one level up, written by the CLI) then reflects this source
    at once - counts, failed[], sources[] - rather than when the batch ends."""
    row.setdefault("run_id", run_dir.parent.name)
    lg.append_row(WIKI, row)
    jappend(run_dir / "changes.jsonl", row)
    run = run_dir.parent
    if (run / "result.json").is_file():
        rs.refresh(run / "result.json", run_rows(run))


def run_rows(run: Path) -> list[dict]:
    """Every row this run has written so far, across its batches, in order."""
    rows: list[dict] = []
    for b in sorted(run.glob("batch-*")):
        rows += jlines(b / "changes.jsonl")
    return rows


LEDGER_REL = ".wiki/.processed.jsonl"


def commit_paths(paths, message: str) -> None:
    """Stage and commit exactly these paths (additions, edits and deletions). Nothing
    else in the corpus is staged or committed - an owner's unrelated work is left alone."""
    keep = sorted({p for p in paths if p and ((WIKI / p).exists() or _in_head(p))})
    if not keep:
        return
    git("add", "-A", "--", *keep)
    staged = git("diff", "--cached", "--name-only", "--", *keep).strip()
    if staged:
        git("commit", "-q", "--only", "-m", message, "--", *keep)


def check_sources(cur: dict) -> dict[int, tuple[str, str]]:
    """source_id -> (filename, text) for every resolvable version, plus the one in flight."""
    texts = lg.source_versions(WIKI)
    texts[cur["source_id"]] = (cur["filename"], read_text(wiki_inbox(WIKI) / cur["filename"]))
    return texts


def pages_citing(name: str) -> list[str]:
    """Pages that cite any version of source ``name`` or list it in `sources:`."""
    ids = lg.ids_for_source(WIKI, name)
    out = []
    for p in page_files(WIKI):
        text = read_text(p)
        srcs = (page_frontmatter(p) or {}).get("sources") or []
        if name in srcs or any(int(m.group(1)) in ids for m in ck.CITE_RE.finditer(text)):
            out.append(p.name)
    return out


# ---------------------------------------------------------------- ingest


JOURNAL = "journal.json"
# Scratch that is only a copy of committed files, which any run makes again (assemble's slim
# copy of index.md): recovery may drop it though no journal names it.
DERIVED_SCRATCH = frozenset({"index.md"})


class JournalError(Exception):
    pass


def _inside(rel) -> bool:
    """A journal path: a relative string that resolves under the corpus root."""
    if not isinstance(rel, str) or not rel or Path(rel).is_absolute():
        return False
    root = WIKI.resolve()
    try:
        return (root / rel).resolve().is_relative_to(root)
    except (OSError, ValueError, RuntimeError):
        return False


def _validate(j) -> dict:
    if not isinstance(j, dict) or not isinstance(j.get("op"), str):
        raise JournalError("not an object with an op")
    src = j.get("source")
    if src is not None and (not isinstance(src, str) or "/" in src or src in ("", ".", "..")):
        raise JournalError(f"bad source {src!r}")
    if j.get("dest") is not None and not _inside(j["dest"]):
        raise JournalError(f"dest outside the corpus: {j['dest']!r}")
    paths = j.get("paths")
    if not isinstance(paths, list):
        raise JournalError("paths is not a list")
    bad = [p for p in paths if not _inside(p)]
    if bad and str(j["op"]).startswith("reweave"):
        # reweave journals paths from a plan a person may edit; an earlier wiki-weaver took
        # them unchecked. A path outside the corpus is never ours to touch (and git cannot
        # restore it), so recovery reverts the rest and says so, rather than stopping every
        # later run until someone deletes .wiki/work/ by hand.
        print(
            f"recover: the journal names paths outside the corpus, left alone: {bad!r}",
            file=sys.stderr,
        )
        j["paths"] = [p for p in paths if p not in bad]
    elif bad:
        raise JournalError(f"paths outside the corpus: {bad!r}")
    return j


def journal() -> dict | None:
    """The in-flight operation: what it is, its source, where that source is being
    placed, every corpus path it owns, and whether its commit has landed. Recovery
    touches only these paths, and none of them once `committed` is set."""
    j = wiki_work(WIKI) / JOURNAL
    if not j.exists():
        return None
    try:
        data = json.loads(j.read_text())
    except ValueError as e:
        raise JournalError(f"unreadable: {e}") from None
    return _validate(data)


def journal_open(op: str, source: str | None, dest: str | None, paths) -> None:
    jwrite(
        wiki_work(WIKI) / JOURNAL,
        {
            "op": op,
            "source": source,
            "dest": dest,
            "paths": sorted({p for p in paths if p}),
            "committed": False,
        },
    )


def journal_update(op: str | None = None, dest: str | None = None, paths=()) -> None:
    j = journal() or {"op": op, "source": None, "dest": None, "paths": []}
    if op:
        j["op"] = op
    if dest:
        j["dest"] = dest
    j["paths"] = sorted(set(j["paths"]) | {p for p in paths if p})
    jwrite(wiki_work(WIKI) / JOURNAL, j)


def journal_committed() -> None:
    """Mark, atomically, that the operation's commit has landed: from here recovery has
    nothing to revert, only the inbox copy to drop."""
    j = journal()
    if j is not None:
        j["committed"] = True
        jwrite(wiki_work(WIKI) / JOURNAL, j)


def journal_close() -> None:
    (wiki_work(WIKI) / JOURNAL).unlink(missing_ok=True)


def clear_work() -> None:
    """A finished operation leaves no scratch: anything in .wiki/work/ at the start of a
    run means a run died, and recovery decides what to do with it. The journal goes last,
    so a run killed while clearing leaves scratch its journal still names (recovery can
    finish the job), never scratch with no journal (which recovery refuses to touch)."""
    work = wiki_work(WIKI)
    if not work.is_dir():
        return
    for p in work.iterdir():
        if p.name == JOURNAL:
            continue
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p, ignore_errors=True)
        else:
            p.unlink(missing_ok=True)
    shutil.rmtree(work, ignore_errors=True)


def owned_paths() -> set[str]:
    j = journal()
    return set(j["paths"]) if j else set()


def _place(src: Path, dest_dir: Path) -> Path:
    """Copy a source to its retained place atomically. The inbox copy is removed only
    after the commit that records it (see _finish), so a crash leaves it in _inbox/."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / src.name
    tmp = dest_dir / f".{src.name}.tmp"
    shutil.copyfile(src, tmp)
    os.replace(tmp, dest)
    return dest


def _finish(src: Path) -> None:
    """Last step of a source's bookkeeping: drop the inbox copy."""
    src.unlink(missing_ok=True)


def _summary_page(filename: str) -> str:
    base = source_summary_slug(filename)
    page = WIKI / f"{base}.md"
    if page.exists():
        srcs = (page_frontmatter(page) or {}).get("sources") or []
        if srcs and filename not in srcs:
            import hashlib

            base = f"{base}-{hashlib.sha256(filename.encode()).hexdigest()[:6]}"
    return f"{base}.md"


def _attempted(rows: list[dict]) -> int:
    return sum(1 for r in rows if r.get("status") != lg.STATUS_SKIPPED)


def _drained() -> str:
    clear_work()
    return "drained"


def step_select(run_dir: str, cap_s: str, only: str) -> str:
    """Pick the next source. ``cap_s`` bounds attempts in this batch (0 = no cap);
    0-byte sources are skipped (ledgered, left in place) and oversized ones held."""
    run = Path(run_dir)
    work = wiki_work(WIKI)
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    cap = int(cap_s) if cap_s.strip().isdigit() else 0
    inbox = wiki_inbox(WIKI)
    inbox.mkdir(exist_ok=True)
    while True:
        batch = jlines(run / "changes.jsonl")
        if cap > 0 and _attempted(batch) >= cap:
            return _drained()
        if only and only != "-":
            name = Path(only).name
            if any(r.get("source") == name for r in batch):
                return _drained()
            held = wiki_failed(WIKI) / name
            if not (inbox / name).exists() and held.exists():
                # retry: the held copy comes back to _inbox/; record that in git now so
                # the write's scope check sees only the writer's changes
                rel = f".wiki/failed/{name}"
                journal_open("retry", name, rel, [rel])
                _place(held, inbox)
                held.unlink()
                commit_paths([rel], f"retry: {name}")
                journal_committed()
                journal_close()
            p = inbox / name
            if not p.exists() or sha256_file(p) in lg.converged_hashes(lg.read_rows(WIKI)):
                return _drained()
        else:
            cands = lg.eligible(WIKI)
            if not cands:
                return _drained()
            p = cands[0]
        sha = sha256_file(p)
        if p.stat().st_size == 0:
            rel = f".wiki/skipped/{p.name}"
            journal_open("skip", p.name, rel, [rel, LEDGER_REL])
            _place(p, WIKI / ".wiki" / "skipped")
            record(
                run,
                lg.make_row(
                    WIKI,
                    source=p.name,
                    file_hash=sha,
                    status=lg.STATUS_SKIPPED,
                    reason="empty source (0 bytes)",
                    failure_kind=lg.KIND_EMPTY,
                    pages_touched=[],
                    model_calls=0,
                ),
            )
            commit_paths([rel, LEDGER_REL], f"skip: {p.name} (empty)")
            journal_committed()
            _finish(p)
            journal_close()
            if only and only != "-":
                return _drained()
            continue
        if lg.is_oversized(p):
            rel = f".wiki/failed/{p.name}"
            journal_open("oversized", p.name, rel, [rel, LEDGER_REL])
            dest = _place(p, wiki_failed(WIKI))
            record(
                run,
                lg.make_row(
                    WIKI,
                    source=p.name,
                    file_hash=sha,
                    status=lg.STATUS_FAILED,
                    reason=f"oversized: more than {MAX_SOURCE_CHARS} characters",
                    failure_kind=lg.KIND_OVERSIZED,
                    failed_to=str(dest.resolve()),
                    errors=[f"oversized: more than {MAX_SOURCE_CHARS} characters"],
                    pages_touched=[],
                    model_calls=0,
                ),
            )
            commit_paths([rel, LEDGER_REL], f"hold: {p.name} (oversized)")
            journal_committed()
            _finish(p)
            journal_close()
            continue
        rows = lg.read_rows(WIKI)
        prev = wiki_sources(WIKI) / p.name
        prev_sha = sha256_file(prev) if prev.is_file() else None
        changed = prev_sha is not None and prev_sha != sha
        prev_id = lg.source_id_for(rows, prev_sha) if changed else None
        journal_open(
            "source",
            p.name,
            f"_sources/{p.name}",
            [
                LEDGER_REL,
                f"_sources/{p.name}",
                f".wiki/failed/{p.name}",
                f".wiki/source-versions/s{prev_id}.md" if changed else None,
            ],
        )
        save_current(
            {
                "filename": p.name,
                "sha256": sha,
                "source_id": lg.source_id_for(rows, sha),
                "changed": changed,
                "prev_source_id": prev_id,
                "summary_page": _summary_page(p.name),
                "started": now(),
                "t0": time.time(),
                "attempts": 0,
                "model_calls": 0,
                "stage": "select",
            }
        )
        return "source"


def step_assemble() -> str:
    cur = current()
    src = wiki_inbox(WIKI) / cur["filename"]
    meta = source_meta(src)
    lens = contained_file(WIKI, "lens.md")
    if lens is None:
        print(
            "lens.md is missing or resolves outside the corpus; refusing to read it",
            file=sys.stderr,
        )
        sys.exit(1)
    parts = ["# Lens\n", read_text(lens).strip(), "\n\n# Standing corrections\n"]
    cdir = corrections_dir(WIKI)
    corr = []
    for c in sorted(cdir.glob("*.md")) if cdir.is_dir() else []:
        safe = contained_file(WIKI, c.relative_to(WIKI))
        if safe is None:
            print(f"refused correction outside the corpus: {c.name}", file=sys.stderr)
            continue
        corr.append((c.name, read_text(safe).strip()))
    parts += [f"\n## {n}\n{t}\n" for n, t in corr] or ["(none yet)\n"]
    for frag in schema_fragments(WIKI):
        safe = contained_file(WIKI, frag.relative_to(WIKI))
        if safe is None:
            print(f"refused schema fragment outside the corpus: {frag}", file=sys.stderr)
            continue
        parts += [f"\n# Wrapper policy fragment ({frag.as_posix()})\n", read_text(safe).strip()]
    sid = cur["source_id"]
    parts += [
        "\n\n# Source\n",
        f"filename: {cur['filename']}\n",
        f'source id: s{sid} - cite this source as [s{sid}: "five or more words quoted exactly"]\n',
        *(f"{k}: {v}\n" for k, v in meta.items() if k != "filename" and v),
        f"summary page to write: {cur['summary_page']}\n",
    ]
    if cur.get("changed"):
        parts.append(f"ingest date: {now()[:10]}\n")
        old = read_text(wiki_sources(WIKI) / cur["filename"])
        diff = difflib.unified_diff(
            old.splitlines(keepends=True),
            read_text(src).splitlines(keepends=True),
            fromfile=f"s{cur['prev_source_id']} (previous version)",
            tofile=f"s{sid} (this version)",
            n=2,
        )
        parts += [
            (
                "\nCHANGED SOURCE: this source was ingested before and has changed. The "
                f"previous version is s{cur['prev_source_id']}; existing citations of it stay "
                "as they are. A quoted passage that no longer appears in this version is "
                "wrapped in a superseded block, not deleted. The unified diff, previous -> this version:\n\n```diff\n"
            ),
            "".join(diff),
            "```\n",
        ]
    parts += [
        "\n----- SOURCE TEXT BEGINS -----\n",
        read_text(src),
        "\n----- SOURCE TEXT ENDS -----\n",
    ]
    (wiki_work(WIKI) / "context.md").write_text("".join(parts))
    idx = contained_file(WIKI, "index.md")
    if idx is not None:  # the brief reads the wiki's pages, not every source and volume
        (wiki_work(WIKI) / "index.md").write_text(slim_index(read_text(idx)))
    cur.update(stage="brief", model_calls=cur["model_calls"] + 1)
    save_current(cur)
    return "ok"


DEFAULT_MAX_WRITER_CHARS = 3_500_000


def _latest_source_date(sources: list[str], this_date: str) -> str:
    """The `(as of)` date for a page: the latest date among its sources and this one."""
    dates = [this_date] if this_date else []
    for name in sources:
        f = contained_file(WIKI, Path("_sources") / name)
        d = str(source_meta(f).get("date") or "") if f else ""
        if d:
            dates.append(d)
    return max(dates) if dates else ""


def _escapes(rel: str) -> bool:
    """True if ``rel`` exists (or dangles) as a link that resolves outside the corpus."""
    p = WIKI / rel
    if not (p.exists() or p.is_symlink()):
        return False
    return contained_file(WIKI, rel) is None or contained_file(WIKI, rel).parent != WIKI.resolve()


def _parse_slugs(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        s = line.strip().lstrip("-*").strip().strip("`").removesuffix(".md").strip()
        if s and not s.startswith("#"):
            out.append(s)
    return out


def _chosen_slugs(text: str) -> tuple[list[str], list[str]]:
    """The pages the brief chose (slugs.txt), as page_select takes them: no invalid,
    reserved or source- slug, none resolving outside the corpus, no repeat, at most
    MAX_SLUGS. Returns (slugs, notes on what was dropped)."""
    slugs, notes = [], []
    for s in _parse_slugs(text):
        if not is_valid_slug(s) or s.startswith("source-"):
            notes.append(f"dropped invalid or reserved slug: {s}")
        elif _escapes(f"{s}.md"):
            notes.append(f"refused slug resolving outside the corpus: {s}")
        elif s not in slugs:
            slugs.append(s)
    if len(slugs) > MAX_SLUGS:
        notes.append(f"dropped slugs beyond {MAX_SLUGS}: {', '.join(slugs[MAX_SLUGS:])}")
        slugs = slugs[:MAX_SLUGS]
    return slugs, notes


# A compaction shows as a request smaller than the one before it in the same session:
# inside one session a prompt only grows unless history was removed. The margins ignore
# small accounting noise; on 157 Stage 1 brief/write sessions this count equalled the
# hosted context:compaction records exactly (LEARNINGS, 2026-10-15).
COMPACTION_DROP = 0.10
COMPACTION_MIN_TOKENS = 2000
MODEL_NODES: tuple[str, ...] = ("brief", "write")


# context-simple admits at most this much (UTF-8) of any one tool result; the rest is dropped
# behind a "[tool-result truncated at ingress ...]" marker the logs never record. The engine
# does log each tool result whole, so the cut is recomputed from it (LEARNINGS, 2026-10-19).
INGRESS_CAP_BYTES = 128 * 1024


def _events(path: Path):
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return
    for line in lines:
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(ev, dict):
            yield ev


def _session_start(path: Path) -> float | None:
    for ev in _events(path):
        if ev.get("event") == "session:start":
            ts = ev.get("timestamp") or (ev.get("data") or {}).get("timestamp")
            try:
                return datetime.fromisoformat(str(ts)).timestamp()
            except ValueError:
                return None
    return None


def _prompt_sizes(path: Path) -> list[int]:
    """Prompt size of each request: input_tokens (uncached + cache read) + cache writes."""
    sizes = []
    for ev in _events(path):
        if ev.get("event") == "provider:response":
            u = (ev.get("data") or {}).get("usage") or {}
            try:
                sizes.append(int(u["input_tokens"]) + int(u.get("cache_write_tokens") or 0))
            except (KeyError, TypeError, ValueError):
                continue
    return sizes


def count_compactions(path: Path) -> int:
    sizes = _prompt_sizes(path)
    return sum(
        1
        for prev, nxt in itertools.pairwise(sizes)
        if nxt < prev * (1 - COMPACTION_DROP) and prev - nxt >= COMPACTION_MIN_TOKENS
    )


def count_ingress_truncations(path: Path) -> int:
    """Tool results the model received cut at the 128 KiB ingress cap: the result as it is
    serialized for the model (JSON for dict/list output, as amplifier-core does) is larger."""
    n = 0
    for ev in _events(path):
        if ev.get("event") != "tool:post":
            continue
        res = (ev.get("data") or {}).get("result")
        out = res.get("output") if isinstance(res, dict) else res
        text = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
        if len(text.encode("utf-8", errors="replace")) > INGRESS_CAP_BYTES:
            n += 1
    return n


def _per_node(run_dir: Path, since: float, count) -> dict[str, int]:
    out: dict[str, int] = dict.fromkeys(MODEL_NODES, 0)
    for node in MODEL_NODES:
        for log in sorted((Path(run_dir) / "engine" / node / "sessions").glob("*/events.jsonl")):
            start = _session_start(log)
            if start is not None and start >= since:
                out[node] += count(log)
    return out


def node_compactions(run_dir: Path, since: float) -> dict[str, int]:
    """Compactions per model step, over the engine sessions this source started (session
    start at or after ``since``) under ``<run_dir>/engine/<node>/sessions/``."""
    return _per_node(run_dir, since, count_compactions)


def node_ingress_truncations(run_dir: Path, since: float) -> dict[str, int]:
    """Tool results cut at the ingress cap, per model step, over this source's sessions."""
    return _per_node(run_dir, since, count_ingress_truncations)


# The engine's per-node status.json carries the provider's cause in failure_reason (and,
# for a node timeout, notes); it never leaves the container, so the hold reason carries it.
_TIMEOUT_AFTER_RE = re.compile(r"timed out after (\d+(?:\.\d+)?)s")
_HTTP_RE = re.compile(r"\b(?:Error code|status(?: code)?|HTTP)[: ]+([45]\d\d)\b", re.IGNORECASE)


def model_failure(run_dir: Path, node: str) -> tuple[str, str]:
    """(failure_kind, reason) for a failed model step, from
    ``<run_dir>/engine/<node>/status.json``: ``<node>: model step failed — <cause>``."""
    return model_failure_from(Path(run_dir) / "engine" / node / "status.json", node)


def model_failure_from(status_json: Path, node: str) -> tuple[str, str]:
    """`model_failure` from the engine's status.json for ``node`` at that path."""
    base = f"{node}: model step failed"
    try:
        st = jread(Path(status_json), {}) or {}
    except (OSError, ValueError):
        st = {}
    if not isinstance(st, dict):
        return lg.KIND_MODEL_STEP, base
    fr = str(st.get("failure_reason") or "").strip()
    notes = str(st.get("notes") or "").strip()
    text = f"{fr} {notes}".strip()
    if not fr:
        return lg.KIND_MODEL_STEP, base
    low = text.lower()
    if fr.lower() == "timeout" or "timed out" in low:
        m = _TIMEOUT_AFTER_RE.search(text)
        cause = f"timeout after {round(float(m.group(1)))}s" if m else "timeout"
        return lg.KIND_MODEL_TIMEOUT, f"{base} \u2014 {cause}"
    m = _HTTP_RE.search(text)
    code = int(m.group(1)) if m else None
    if code in (401, 403) or "authentication_error" in low or "permission_error" in low:
        word = "authentication" if code != 403 else "permission denied"
        return lg.KIND_MODEL_AUTH, f"{base} \u2014 HTTP {code or 401} {word}"
    if code == 429 or "rate_limit_error" in low:
        return lg.KIND_MODEL_PROVIDER, f"{base} \u2014 HTTP 429 rate limited"
    if code == 529 or "overloaded" in low:
        return lg.KIND_MODEL_PROVIDER, f"{base} \u2014 HTTP 529 overloaded"
    if code is not None and code >= 500:
        return lg.KIND_MODEL_PROVIDER, f"{base} \u2014 HTTP {code} server error"
    if "connection error" in low or "connecterror" in low or "connection refused" in low:
        return lg.KIND_MODEL_CONNECTION, f"{base} \u2014 connection error"
    return lg.KIND_MODEL_STEP, f"{base} \u2014 {fr[:200]}"


def strip_current_state(text: str) -> str:
    """Drop the `## Current state` section, heading and body, from a page's text; every
    other byte is kept. The writer is asked for a fresh roll-up and never sees the old one:
    under the never-delete rule it kept old roll-ups (LEARNINGS, 2026-10-13). Sections are
    cut as the loss guard cuts them (`sections.pieces`): a heading in a code fence is text."""
    m = FRONTMATTER_RE.match(text)
    head, body = (text[: m.end()], text[m.end() :]) if m else ("", text)
    return head + "".join(p for p in pieces(body) if not ck.is_current_state(p))


def _put_back_turning_points(names: list[str]) -> list[str]:
    """Ingest never changes `## Turning points`: `wiki-weaver dream` writes it from the whole
    record, and page_select left it out of what the writer was shown. After a write, each page's
    section goes back as `before/` has it, in its place - or off a page that had none. A line
    the writer put there would be lost with that, so it is a finding: it belongs in the page's
    own sections."""
    types, found = rollover.page_types(WIKI), []
    for name in names:
        path, prior = contained_file(WIKI, name), wiki_work(WIKI) / "before" / name
        if path is None:
            continue
        try:
            text = path.read_bytes().decode("utf-8")  # as written: no newline translation
            was = derived.turning_points(
                prior.read_bytes().decode("utf-8") if prior.exists() else ""
            )
        except UnicodeDecodeError:
            continue
        mine = derived.turning_points(text)
        had = {normalize_ws(ln) for ln in was.splitlines()}
        added = [ln for ln in map(normalize_ws, mine.splitlines()[1:]) if ln and ln not in had]
        fixed = derived.put(text, story=was, kept=[k.name for k in ck._kept_for(types, text)])
        if fixed != text:
            atomic_write_text(path, fixed, mode=stat.S_IMODE(path.stat().st_mode))
        if added:
            found.append(
                f"{name}: Turning points are written by `wiki-weaver dream` and this write's "
                f"were taken off; put what they say in the page's own sections: {added[0][:200]!r}"
            )
    return found


def step_rollover() -> str:
    """After the brief, before page_select reads them: each page the brief chose that is
    over its budget moves its oldest dates into history/ volumes (wiki_weaver.rollover).
    Each roll is journaled, written and committed at once, so a later hold - which returns
    this source's pages to HEAD - keeps it. A page the module will not roll is skipped and
    recorded; a roll that would lose text, or a write or commit that fails, exits 1 and the
    graph stops the run."""
    cur = current()
    sl = wiki_work(WIKI) / "slugs.txt"
    slugs = _chosen_slugs(read_text(sl))[0] if sl.exists() else []  # none: page_select says so
    types, known, taken = (
        rollover.page_types(WIKI),
        lg.known_sources(WIKI),
        rollover.volumes_in(WIKI),
    )
    rolled, over, refused = [], [], []
    for name in (f"{s}.md" for s in slugs):
        if contained_file(WIKI, name) is None:
            continue  # a page the writer will create
        try:
            plan = rollover.plan_page(WIKI, name, types=types, known=known, taken=taken)
        except rollover.RolloverRefused as e:
            refused.append({"page": name, "reason": str(e)})
            print(f"rollover: not rolled: {e}", file=sys.stderr)
            continue
        except rollover.ConservationError as e:
            print(f"rollover: {e}; nothing was written for it", file=sys.stderr)
            sys.exit(1)
        if plan is None:
            continue
        if plan.over_budget:
            over.append(name)
        if not plan.volumes:
            continue
        volumes = [p for p, _ in plan.volumes]
        taken.update(volumes)
        journal_update(paths=[name, *volumes])
        try:
            rollover.write_plan(WIKI, name, plan)
            commit_paths([name, *volumes], rollover.commit_message(name, plan))
        except (OSError, RuntimeError) as e:
            print(f"rollover: writing {name} failed: {e}", file=sys.stderr)
            sys.exit(1)
        rolled += volumes
        print(
            f"rollover: {name}: record {plan.record_before} -> {plan.record_after} chars, "
            f"{len(volumes)} volume(s)",
            file=sys.stderr,
        )
    # kept sections over half a page's budget: reported, never refused (they never move)
    kept_over = [r for r in (rollover.kept_over_half(WIKI, f"{s}.md", types) for s in slugs) if r]
    cur.update(rolled_over=rolled, over_budget=over, refused=refused, kept_over_half=kept_over)
    save_current(cur)
    return "ok"


# The never-move lists (wiki_weaver.lists): after rollover, each pending history file of a
# chosen page whose type keeps sections goes once to the `lists` model step.
LISTS_MAX_SECONDS = 1800  # list work in one source before what is left is deferred
# History files read in one job (one `wiki-weaver ingest`) before the rest are deferred. The
# engine ends a run after 50 steps per graph node (dot-runner 0.4.0: 20 nodes, 1000 steps)
# and reads no graph attribute to raise that. A file costs 3 steps; 40 sources take at most
# 12 each, and the run's ends 6: 486 + 150 x 3 = 936 steps.
LISTS_MAX_FILES_PER_JOB = 150


def _list_work(cur: dict) -> dict:
    """This source's list work, kept in current.json: when it began (``t0``, at the
    source's first lists_prep), the file in flight (``file``, ``page``), and the files done,
    failed ({file, reason}) and deferred."""
    work = cur.setdefault("lists", {})
    work.setdefault("t0", time.time())
    for k in ("done", "failed", "deferred"):
        work.setdefault(k, [])
    return work


def _lists_max_seconds() -> float:
    try:
        return float(os.environ.get("WIKI_WEAVER_LISTS_MAX_SECONDS") or LISTS_MAX_SECONDS)
    except ValueError:
        return LISTS_MAX_SECONDS


def _lists_max_files() -> int:
    try:
        return int(os.environ.get("WIKI_WEAVER_LISTS_MAX_FILES_PER_JOB") or LISTS_MAX_FILES_PER_JOB)
    except ValueError:
        return LISTS_MAX_FILES_PER_JOB


def _job_rows(run_dir: str) -> list[dict]:
    """The rows this job (one `wiki-weaver ingest`) has written so far: those of batch
    ``run_dir`` and of the job's other batches beside it."""
    if not run_dir:
        return []
    batch = Path(run_dir)
    others = [b for b in sorted(batch.parent.glob("batch-*")) if b.name != batch.name]
    return [row for b in [*others, batch] for row in jlines(b / "changes.jsonl")]


def _files_read_in_job(run_dir: str, work: dict) -> int:
    """History files the `lists` step has read in this job, done or failed: in the sources
    before this one (their ledger rows) and in this one."""
    keys = ("lists_done", "lists_failed")
    earlier = sum(r[k] for r in _job_rows(run_dir) for k in keys if isinstance(r.get(k), int))
    return earlier + len(work["done"]) + len(work["failed"])


def step_lists_prep(run_dir: str) -> str:
    """Hand the next history file to the `lists` model step: the oldest pending one
    (`lists.pending`) of the pages the brief chose that exist and whose type keeps sections,
    not tried yet in this source. Its page, what one line of each kept section holds (the
    lens), those sections as they stand and the whole file go to .wiki/work/lists_input.md
    -> `item`. Nothing left -> `done`. Once WIKI_WEAVER_LISTS_MAX_SECONDS (1800) have passed
    since this source's first lists_prep, or this job has read
    WIKI_WEAVER_LISTS_MAX_FILES_PER_JOB (150) history files, the files still pending are
    recorded deferred and committed, for the next time their page is chosen -> `done`."""
    cur = current()
    work = _list_work(cur)
    sl = wiki_work(WIKI) / "slugs.txt"
    slugs = _chosen_slugs(read_text(sl))[0] if sl.exists() else []
    types, state = rollover.page_types(WIKI), lists.read_state(WIKI)
    tried = {*work["done"], *(f["file"] for f in work["failed"]), *work["deferred"]}
    waiting = [
        (vol, name)
        for vol, name in lists.pending(WIKI, [f"{s}.md" for s in slugs], types, state)
        if vol not in tried
    ]
    limit, budget = _lists_max_seconds(), _lists_max_files()
    read = _files_read_in_job(run_dir, work) if waiting else 0
    why = (
        f"deferred: {limit:g}s of list work in one source"
        if waiting and time.time() - work["t0"] >= limit
        else f"deferred: {read} history file(s) read in this job, its budget {budget}"
        if waiting and read >= budget
        else None
    )
    if why:
        for vol, name in waiting:
            lists.mark(state, vol, name, lists.DEFERRED, why)
        journal_update(paths=[lists.STATE_REL])
        lists.write_state(WIKI, state)
        commit_paths([lists.STATE_REL], f"lists: deferred {len(waiting)} history file(s)")
        work["deferred"] += [vol for vol, _ in waiting]
        print(f"lists: deferred {[vol for vol, _ in waiting]}", file=sys.stderr)
        waiting = []
    if not waiting:
        save_current(cur)
        return "done"
    vol, name = waiting[0]
    got = lists.load(WIKI, name, types)
    path = contained_file(WIKI, vol)
    assert got is not None and path is not None  # lists.pending checked both
    (wiki_work(WIKI) / lists.OUTPUT).unlink(missing_ok=True)  # never a stale answer
    text = lists.render_input(name, got[1], got[0], vol, read_text(path))
    (wiki_work(WIKI) / lists.INPUT).write_text(text)
    work.update(file=vol, page=name)
    cur["model_calls"] = cur.get("model_calls", 0) + 1
    save_current(cur)
    print(f"lists: {name} \u2190 {vol}", file=sys.stderr)
    return "item"


def _lists_step_failed(run_dir: str) -> str | None:
    """Why the `lists` model step failed, when the engine recorded it failed in
    <run_dir>/engine/lists/status.json; None when it did not, or left no record."""
    if not run_dir:
        return None
    try:
        st = jread(Path(run_dir) / "engine" / "lists" / "status.json", {})
    except (OSError, ValueError):
        return None
    if not isinstance(st, dict) or st.get("status") != "fail":
        return None
    return model_failure(Path(run_dir), "lists")[1]


def _summary(problems: list[str]) -> str:
    more = f" (+{len(problems) - 3} more)" if len(problems) > 3 else ""
    return "; ".join(problems[:3]) + more


def step_lists_apply(run_dir: str) -> str:
    """After the `lists` model step, failed or not, for the history file lists_prep handed
    out. If .wiki/work/lists.md passes `lists.apply`'s checks, the lists go on the page and
    the page is committed with the file's state, `done` - journaled first, so a run killed
    in between leaves both as they were or both as they are now. Otherwise - the step
    failed, wrote nothing or something invalid, or changed files itself (undone) - the page
    is left as it is and the file is recorded `failed` (reason, one more attempt). Either
    way -> `next`."""
    cur = current()
    work = _list_work(cur)
    vol, name = work.get("file"), work.get("page")
    if not vol or not name:
        print("lists_apply: no history file in flight", file=sys.stderr)
        return "next"
    reason = _lists_step_failed(run_dir)
    stray = changed_paths()  # the step writes only .wiki/work/, which git ignores
    if stray:
        journal_update(paths=stray)
        _revert_writes(set(stray))
        reason = reason or f"lists: the model step changed files itself: {', '.join(stray[:5])}"
    out = wiki_work(WIKI) / lists.OUTPUT
    if reason is None and not out.exists():
        reason = "lists: no output (.wiki/work/lists.md was not written)"
    types, text = rollover.page_types(WIKI), None
    if reason is None:
        try:
            text, problems = lists.apply(
                WIKI,
                name,
                vol,
                read_text(out),
                types,
                lg.source_versions(WIKI),
                lg.known_sources(WIKI),
            )
        except (OSError, ValueError, TypeError) as e:  # the step's output: recorded, not fatal
            text, problems = None, [f"lists_apply: {type(e).__name__}: {e}"]
        reason = _summary(problems) if problems else None
    state = lists.read_state(WIKI)
    if reason is None and text is not None:
        lists.mark(state, vol, name, lists.DONE)
        journal_update(paths=[name, lists.STATE_REL])  # before either is written
        page = WIKI / name
        atomic_write_text(page, text, mode=stat.S_IMODE(page.stat().st_mode))
        lists.write_state(WIKI, state)
        commit_paths([name, lists.STATE_REL], f"lists: {name} \u2190 {vol}")
        work["done"].append(vol)
        over = rollover.kept_over_half(WIKI, name, types)  # reported, never refused
        cur["kept_over_half"] = [
            r for r in cur.get("kept_over_half", []) if r.get("page") != name
        ] + ([over] if over else [])
    else:
        reason = reason or "lists_apply: nothing to apply"
        lists.mark(state, vol, name, lists.FAILED, reason)
        journal_update(paths=[lists.STATE_REL])
        lists.write_state(WIKI, state)
        tries = state[vol]["attempts"]
        commit_paths([lists.STATE_REL], f"lists: {name} \u2190 {vol} failed (attempt {tries})")
        work["failed"].append({"file": vol, "reason": reason})
        print(f"lists: {vol} not applied: {reason}", file=sys.stderr)
    work.pop("file", None)
    work.pop("page", None)
    save_current(cur)
    return "next"


def _current_state_fields(pages: list[str]) -> dict:
    """A ledger row's report of the Current state of each page written but source summaries:
    its size, heading aside (`checks.current_state_chars`), and which of them have history.
    Reported, never limited (docs/DECISIONS.md)."""
    sizes, history = {}, []
    for p in pages:
        path = contained_file(WIKI, p)
        if p.startswith("source-") or path is None:
            continue
        text = read_text(path)
        sizes[p] = ck.current_state_chars(text)
        if rollover.has_history(text):
            history.append(p)
    return {"current_state_chars": sizes, "history_pages": history}


def _list_fields(cur: dict) -> dict:
    """A ledger row's summary of the source's list work: counts, and each failure."""
    work = cur.get("lists") or {}
    return {
        "lists_done": len(work.get("done", [])),
        "lists_failed": len(work.get("failed", [])),
        "lists_deferred": len(work.get("deferred", [])),
        "lists_failures": list(work.get("failed", [])),
    }


def step_page_select() -> str:
    cur = current()
    work = wiki_work(WIKI)
    sl = work / "slugs.txt"
    if not sl.exists():
        print("brief did not write .wiki/work/slugs.txt", file=sys.stderr)
        sys.exit(1)
    slugs, notes = _chosen_slugs(read_text(sl))
    root = WIKI.resolve()
    selected = [cur["summary_page"]] + [f"{s}.md" for s in slugs]
    if cur.get("changed"):
        citing = [n for n in pages_citing(cur["filename"]) if n not in selected]
        selected += citing
        if citing:
            notes.append(f"added because they cite the changed source: {', '.join(citing)}")
    before = work / "before"
    before.mkdir(exist_ok=True)
    out = ["# Selected pages\n", "You may write ONLY these files:\n"]
    out += [f"- {n}\n" for n in selected]
    out += [f"\n({n})\n" for n in notes]
    this_date = str(source_meta(wiki_inbox(WIKI) / cur["filename"]).get("date") or "")
    for name in selected:
        p = contained_file(WIKI, name)
        if p is not None and p.parent == root:
            shutil.copy2(p, before / name)
            srcs = [
                x for x in (page_frontmatter(p) or {}).get("sources") or [] if isinstance(x, str)
            ]
            as_of = _latest_source_date(srcs, this_date)
            head = f"existing, {len(srcs)} sources"
            text = read_text(p)
            # A page with history: its older entries are in volumes the writer cannot see,
            # so the previous Current state is the only summary of them - shown, not stripped.
            history = rollover.has_history(text)
            body = text if history else strip_current_state(text)
            body = derived.without(body, ck.is_turning_points)  # a dream's: never the writer's
        else:
            as_of, head, body, history = this_date, "new page - does not exist yet", "", False
        if not name.startswith("source-") and as_of:
            head += f"; Current state as of {as_of} (the latest source date on the page)"
        if history:
            head += (
                "; has history: previous Current state included - update it and replace it whole"
            )
        out += [f"\n\n## {name} ({head})\n\n", body]
    idx = contained_file(WIKI, "index.md")
    out += ["\n\n# index.md\n\n", slim_index(read_text(idx)) if idx else "(empty)\n"]
    (work / "pages.md").write_text("".join(out))
    (work / "selected.txt").write_text("\n".join(selected) + "\n")
    if _measure_writer_call(cur) == "oversized":
        # held before the write model call: no page entries, nothing for hold to revert
        return "oversized"
    journal_update(paths=selected)
    cur.update(stage="write", model_calls=cur["model_calls"] + 1, selected=selected)
    save_current(cur)
    return "ok"


def _measure_writer_call(cur: dict) -> str:
    """Count what the writer is about to read - brief, context, pages and, on a rewrite,
    the findings - record it as this call's size, and refuse the call over the limit."""
    work = wiki_work(WIKI)
    files = ("context.md", "pages.md", "brief.md", "findings.md")
    chars = sum(len(read_text(work / f)) for f in files if (work / f).exists())
    calls = cur.setdefault("writer_chars_per_call", [])
    calls.append(chars)
    cur["writer_input_chars"] = max(calls)
    limit = int(os.environ.get("WIKI_WEAVER_MAX_WRITER_CHARS") or DEFAULT_MAX_WRITER_CHARS)
    if chars > limit:
        cur.update(stage="oversized-context", hold_reason=f"oversized-context: {chars} chars")
        save_current(cur)
        return "oversized"
    save_current(cur)
    return "ok"


def step_write_guard() -> str:
    """Before the rewrite: the same measurement and limit as the first write call."""
    cur = current()
    if _measure_writer_call(cur) == "oversized":
        return "oversized"
    cur = current()
    cur.update(stage="write", model_calls=cur["model_calls"] + 1)
    save_current(cur)
    return "ok"


def step_checks() -> str:
    cur = current()
    work = wiki_work(WIKI)
    cur["attempts"] += 1
    cur["stage"] = "checks"
    selected = cur["selected"]
    turning = _put_back_turning_points(selected)
    changed = changed_paths()
    outside = [p for p in changed if p not in selected]
    cur["scope_named"] = sorted(set(cur.get("scope_named", [])) | set(outside))
    errs = [f"wrote outside the selected pages: {p}" for p in outside] + turning
    if cur["summary_page"] not in changed:
        errs.append(f"source summary {cur['summary_page']} was not written")
    pages = [p for p in changed if p in selected]
    # A writer may leave a frontmatter value unquoted ("title: Ada : Bo Planning"), which
    # YAML rejects. Re-serialize only what fails to parse; the check below is unchanged.
    for name in pages:
        path = contained_file(WIKI, name)
        if path is not None:
            text = read_text(path)
            fixed = normalize_frontmatter(text)
            if fixed != text:
                atomic_write_text(path, fixed)
    pages += [p for p in selected if p not in pages and (work / "before" / p).exists()]
    lens = contained_file(WIKI, "lens.md")
    types = parse_page_types(read_text(lens)) if lens else {}
    errs += ck.run_page_checks(
        WIKI,
        pages,
        work / "before",
        check_sources(cur),
        cur.get("source_id"),
        types,
        known=lg.known_sources(WIKI),
    )
    if not errs:
        save_current(cur)
        return "pass"
    block = f"\n## Findings after write attempt {cur['attempts']}\n" + "".join(
        f"- {e}\n" for e in errs
    )
    with (work / "findings.md").open("a") as f:
        f.write(block)
    cur["findings"] = errs
    kinds: dict[str, int] = {}
    for e in errs:
        kinds[ck.check_kind(e)] = kinds.get(ck.check_kind(e), 0) + 1
    cur.setdefault("failed_checks", {})[f"write_{cur['attempts']}"] = kinds
    if cur["attempts"] < 2:
        save_current(cur)  # write_guard measures and counts the rewrite call
        return "rewrite"
    save_current(cur)
    return "hold"


def _in_head(path: str) -> bool:
    r = subprocess.run(
        ["git", "cat-file", "-e", f"HEAD:{path}"], cwd=WIKI, capture_output=True, check=False
    )
    return r.returncode == 0


def _revert_writes(only: set[str]) -> tuple[list[str], list[str]]:
    """Return the uncommitted paths in ``only`` (the in-flight operation's own paths) to
    their state at HEAD - from HEAD, not the index, so a staged half-page does not
    survive. Every other uncommitted change is reported and left alone.
    Returns (reverted, untouched)."""
    reverted, untouched = [], []
    for p in changed_paths():
        if p not in only:
            untouched.append(p)
            continue
        if _in_head(p):
            git("checkout", "HEAD", "--", p)
        else:
            git("rm", "-q", "--cached", "--ignore-unmatch", "--", p, check=False)
            (WIKI / p).unlink(missing_ok=True)
        reverted.append(p)
    return reverted, untouched


def _head_bytes_hash(path: str) -> str | None:
    r = subprocess.run(["git", "show", f"HEAD:{path}"], cwd=WIKI, capture_output=True, check=False)
    if r.returncode != 0:
        return None
    import hashlib

    return hashlib.sha256(r.stdout).hexdigest()


def step_recover() -> str:
    """Undo an operation a dead run left half-done, touching only what it owned.

    The journal (.wiki/work/journal.json) names the operation's own paths: its source's
    retained copy, the pages it was given, the ledger, index.md/log.md for the index
    phase. Those return to HEAD; every other uncommitted change - an owner's edit, an
    untracked draft - is reported and left exactly as it is. Then the source is in one
    place: if the operation committed before dying, its leftover inbox copy (identical to
    the committed copy at the journal's destination) is dropped; otherwise it stays in
    _inbox/ and is picked up again."""
    work = wiki_work(WIKI)
    try:
        j = journal()
    except JournalError as e:
        print(
            f"recover: invalid journal in .wiki/work/journal.json ({e}); touching nothing",
            file=sys.stderr,
        )
        sys.exit(1)
    if j is None:
        if work.exists() and any(p.name not in DERIVED_SCRATCH for p in work.iterdir()):
            print(
                "recover: .wiki/work/ holds scratch from a run that died but no journal names "
                "what it owned; touching nothing. Inspect .wiki/work/ and the uncommitted "
                "changes, then remove .wiki/work/ to continue.",
                file=sys.stderr,
            )
            sys.exit(1)
        clear_work()
        return "clean"
    # A write killed before its rename left its temp file beside a path this operation owned;
    # only those go - any other unknown file is reported below and left as it is.
    temps = [t for rel in j["paths"] for t in atomic_temp_files(WIKI / rel)]
    for t in temps:
        t.unlink(missing_ok=True)
    if temps:
        print(
            f"recover: removed interrupted writes' temp files: {[str(t) for t in temps]}",
            file=sys.stderr,
        )
    if j.get("committed"):
        print(
            f"recover: {j.get('op')} ({j.get('source') or 'no source'}) had committed; nothing to revert",
            file=sys.stderr,
        )
    else:
        reverted, untouched = _revert_writes(set(j["paths"]))
        msg = f"recovered interrupted {j.get('op')} ({j.get('source') or 'no source'}): reverted {reverted}"
        if untouched:
            msg += f"; left untouched (not this operation's): {untouched}"
        print(msg, file=sys.stderr)
    src, dest = j.get("source"), j.get("dest")
    if src and dest and dest.split("/")[-1] == src:
        p = wiki_inbox(WIKI) / src
        if p.exists() and _head_bytes_hash(dest) == sha256_file(p):
            p.unlink()
            print(f"recover: {src} is committed at {dest}; dropped its inbox copy", file=sys.stderr)
    clear_work()
    return "recovered"


def step_hold(run_dir: str) -> str:
    cur = current()
    stage = cur.get("stage", "?")
    errors: list[str] = []  # the full list behind `reason`; the ledger row carries it
    if stage == "checks" and cur.get("findings"):
        f = cur["findings"]
        kind = lg.KIND_CHECKS
        reason = f"checks failed twice: {'; '.join(f[:3])}" + (
            f" (+{len(f) - 3} more)" if len(f) > 3 else ""
        )
        errors = list(f[: rs.ERRORS_CAP])
    elif stage == "checks":
        kind, reason = lg.KIND_CHECKS, "failed at checks"
    elif stage in MODEL_NODES:
        # a missing slugs file fails page_select before stage flips to write
        kind, reason = model_failure(Path(run_dir), stage)
        if stage == "brief" and kind == lg.KIND_MODEL_STEP:
            reason = "brief: model step failed or wrote no slugs"
    elif stage == "oversized-context":
        kind, reason = lg.KIND_OVERSIZED_CONTEXT, cur.get("hold_reason", "oversized-context")
    else:
        kind, reason = lg.KIND_UNKNOWN, f"failed at {stage}"
    # Revert exactly two known lists: the journal's owned paths (the pages this source's
    # writer was given) and the paths the scope check named. If no writer ran, there are
    # no page entries and nothing is reverted. Everything else is left as it is.
    named = set(cur.get("scope_named", []))
    _, untouched = _revert_writes((owned_paths() | named) - {LEDGER_REL})
    if untouched:
        print(f"hold: left untouched (not this source's): {untouched}", file=sys.stderr)
    src = wiki_inbox(WIKI) / cur["filename"]
    rel = f".wiki/failed/{cur['filename']}"
    journal_update(op="hold", dest=rel, paths=[rel])
    dest = _place(src, wiki_failed(WIKI)) if src.exists() else wiki_failed(WIKI) / cur["filename"]
    record(
        Path(run_dir),
        lg.make_row(
            WIKI,
            source=cur["filename"],
            file_hash=cur["sha256"],
            status=lg.STATUS_FAILED,
            reason=reason,
            failure_kind=kind,
            failed_to=str(dest.resolve()),
            errors=errors or [reason],
            pages_touched=[],
            model_calls=cur.get("model_calls", 0),
            failed_checks=cur.get("failed_checks", {}),
            writer_input_chars=cur.get("writer_input_chars", 0),
            writer_chars_per_call=cur.get("writer_chars_per_call", []),
            compactions=node_compactions(Path(run_dir), cur.get("t0", 0.0)),
            ingress_truncations=node_ingress_truncations(Path(run_dir), cur.get("t0", 0.0)),
            wall_seconds=round(time.time() - cur.get("t0", time.time()), 1),
            rolled_over=cur.get("rolled_over", []),
            over_budget=cur.get("over_budget", []),
            refused=cur.get("refused", []),
            kept_over_half=cur.get("kept_over_half", []),
            **_list_fields(cur),
        ),
    )
    commit_paths(owned_paths(), f"hold: {cur['filename']} ({kind})")
    journal_committed()
    _finish(src)
    clear_work()
    return "next"


def step_commit(run_dir: str) -> str:
    cur = current()
    selected = set(cur.get("selected", []))
    pages = [p for p in root_md_changes() if p in selected]
    srcs = wiki_sources(WIKI)
    srcs.mkdir(exist_ok=True)
    dest = srcs / cur["filename"]
    src = wiki_inbox(WIKI) / cur["filename"]
    if cur.get("changed") and dest.exists():
        keep = lg.versions_dir(WIKI) / f"s{cur['prev_source_id']}.md"
        keep.parent.mkdir(parents=True, exist_ok=True)
        if not keep.exists():
            atomic_copy(dest, keep)
    _place(src, srcs)
    record(
        Path(run_dir),
        lg.make_row(
            WIKI,
            source=cur["filename"],
            file_hash=cur["sha256"],
            status=lg.STATUS_CONVERGED,
            archived_to=str(dest.resolve()),
            pages_touched=pages,
            **_current_state_fields(pages),
            model_calls=cur.get("model_calls", 0),
            failed_checks=cur.get("failed_checks", {}),
            writer_input_chars=cur.get("writer_input_chars", 0),
            writer_chars_per_call=cur.get("writer_chars_per_call", []),
            compactions=node_compactions(Path(run_dir), cur.get("t0", 0.0)),
            ingress_truncations=node_ingress_truncations(Path(run_dir), cur.get("t0", 0.0)),
            wall_seconds=round(time.time() - cur.get("t0", time.time()), 1),
            rolled_over=cur.get("rolled_over", []),
            over_budget=cur.get("over_budget", []),
            refused=cur.get("refused", []),
            kept_over_half=cur.get("kept_over_half", []),
            **_list_fields(cur),
        ),
    )
    journal_update(op="commit")
    commit_paths(owned_paths(), f"ingest: {cur['filename']}")
    journal_committed()
    _finish(src)  # last: until here a crash leaves the source in _inbox/
    clear_work()
    return "next"


def step_index_prep(run_dir: str) -> str:
    changes = jlines(Path(run_dir) / "changes.jsonl")
    if not any(r.get("converged") for r in changes):
        return "skip"
    work = wiki_work(WIKI)
    work.mkdir(parents=True, exist_ok=True)
    journal_open("index", None, None, ["index.md", "log.md"])  # before anything is written
    dates: dict[str, str] = {}
    for p in wiki_sources(WIKI).glob("*.md"):
        m = source_meta(p)
        dates[p.name] = str(m.get("date") or "")
    out = ["# What changed in this run\n\n"]
    for r in changes:
        line = f"- {r['status']}: {r['source']}"
        line += f" -> pages: {', '.join(r['pages_touched'])}" if r.get("pages_touched") else ""
        line += f" (reason: {r['reason']})" if r.get("reason") else ""
        out.append(line + "\n")
    out.append("\n# Page manifest (every page in the wiki)\n\n")
    ids: dict[str, int] = {}
    for r in lg.read_rows(WIKI):
        if r.get("converged") and isinstance(r.get("source_id"), int):
            ids[r["source"]] = max(ids.get(r["source"], 0), r["source_id"])
    for p in page_files(WIKI):
        fm = page_frontmatter(p) or {}
        srcs = [s for s in (fm.get("sources") or []) if isinstance(s, str)]
        ds = sorted(d for d in (dates.get(s, "") for s in srcs) if d)
        span = f"{ds[0]}..{ds[-1]}" if ds else "undated"
        sid = ""
        if p.name.startswith("source-") and len(srcs) == 1 and srcs[0] in ids:
            sid = f" | source id: s{ids[srcs[0]]}"
        out.append(
            f"- {p.name} | title: {fm.get('title', '?')} | type: {fm.get('type', '?')} | "
            f"source dates: {span} | last_updated: {fm.get('last_updated', '?')}{sid}\n"
        )
    idx, log = WIKI / "index.md", WIKI / "log.md"
    out += ["\n# Current index.md\n\n", read_text(idx) if idx.exists() else "(none)\n"]
    (work / "index_input.md").write_text("".join(out))
    if log.exists():
        atomic_copy(log, work / "log_before.md")
    return "index"


def step_finalize() -> str:
    work = wiki_work(WIKI)
    log, before = WIKI / "log.md", work / "log_before.md"
    if before.exists() and log.exists() and not read_text(log).startswith(read_text(before)):
        # log.md is append-only: restore the prior history and keep the new tail.
        new = read_text(log)
        atomic_write_text(log, read_text(before).rstrip("\n") + "\n\n" + new)
        print("log.md was rewritten, not appended; restored prior history", file=sys.stderr)
    extras = [p for p in changed_paths() if p not in ("index.md", "log.md")]
    if extras:
        print(f"finalize: left untouched (not index.md/log.md): {extras}", file=sys.stderr)
    commit_paths(["index.md", "log.md"], "index: update index.md and log.md")
    journal_committed()
    clear_work()
    return "done"


def step_index_restore() -> str:
    """The index step failed: keep the per-source page commits, return index.md and log.md
    to HEAD, and fail the run. Nothing else is touched."""
    reverted, _ = _revert_writes({"index.md", "log.md"})
    clear_work()
    print(
        f"index step failed; restored from HEAD: {reverted or 'nothing to restore'}",
        file=sys.stderr,
    )
    sys.exit(1)


# ---------------------------------------------------------------- init


def step_init_mode(mode: str) -> str:
    if lens_path(WIKI).exists():
        return "exists"
    return mode if mode in ("plain", "purpose", "interview") else "plain"


def step_default_lens() -> str:
    if not lens_path(WIKI).exists():
        data = Path(__file__).parent / "data" / "default_lens.md"
        atomic_copy(data, lens_path(WIKI))
    return "ok"


def step_lens_check() -> str:
    p = lens_path(WIKI)
    if not p.exists():
        print("lens.md was not written", file=sys.stderr)
        return "bad"
    heads = {h.strip().lower() for h in ck._headings(read_text(p), level=2)}
    missing = [h for h in LENS_HEADINGS if h.lower() not in heads]
    if missing:
        print(f"lens.md missing headings: {', '.join(missing)}", file=sys.stderr)
        rej = WIKI / ".wiki" / "lens.rejected.md"
        rej.parent.mkdir(exist_ok=True)
        shutil.move(str(p), rej)
        return "bad"
    return "ok"


# ---------------------------------------------------------------- ask


def step_ask_assemble(ask_dir: str) -> str:
    d = Path(ask_dir)
    reading = contained_file(WIKI, "READING.md")
    idx = contained_file(WIKI, "index.md")
    parts = [
        "# READING.md\n\n",
        read_text(reading) if reading else "(no READING.md)\n",
        "\n# index.md\n\n",
        read_text(idx) if idx else "(the wiki has no index yet)\n",
        "\n# Question\n\n",
        read_text(d / "question.txt"),
        "\n",
    ]
    (d / "context.md").write_text("".join(parts))
    return "ok"


def step_ask_read(ask_dir: str) -> str:
    d = Path(ask_dir)
    picks = _parse_slugs(read_text(d / "picks.txt")) if (d / "picks.txt").exists() else []
    root = WIKI.resolve()
    chosen = []
    for s in picks:
        name = s if s.endswith(".md") else f"{s}.md"
        target = contained_file(WIKI, name)
        # a page is a file directly under the corpus root; anything else is refused
        if target is None or target.parent != root:
            continue
        name = target.name
        if name not in NON_PAGE_FILES and name not in chosen:
            chosen.append(name)
    chosen = chosen[:MAX_ASK_PAGES]
    out = [f"# Pages picked ({len(chosen)})\n"]
    for n in chosen:
        out += [f"\n\n## {n}\n\n", read_text(WIKI / n)]
    if not chosen:
        out.append("\n(no page in the wiki was picked for this question)\n")
    (d / "pages.md").write_text("".join(out))
    jwrite(d / "pages.json", chosen)
    return "ok"


def step_ask_emit(ask_dir: str, fmt: str) -> str:
    d = Path(ask_dir)
    ans = jread(d / "answer.json", None)
    if not isinstance(ans, dict) or "answer" not in ans:
        print("answer step did not write a valid answer.json", file=sys.stderr)
        sys.exit(1)
    read = jread(d / "pages.json", [])
    used = [p for p in (ans.get("pages_used") or []) if isinstance(p, str)]
    used = [p if p.endswith(".md") else f"{p}.md" for p in used]
    used = [p for p in used if (WIKI / p).is_file()]
    result = {
        "answer": str(ans.get("answer", "")),
        "pages_used": used or ([] if ans.get("refused") else read),
        "refused": bool(ans.get("refused", False)),
    }
    if fmt == "json":
        (d / "out.txt").write_text(json.dumps(result, ensure_ascii=False) + "\n")
    else:
        text = result["answer"]
        if result["pages_used"]:
            text += "\n\nPages used: " + ", ".join(result["pages_used"])
        (d / "out.txt").write_text(text + "\n")
    return "ok"


STEPS = {
    "select": step_select,
    "assemble": step_assemble,
    "rollover": step_rollover,
    "lists_prep": step_lists_prep,
    "lists_apply": step_lists_apply,
    "page_select": step_page_select,
    "checks": step_checks,
    "write_guard": step_write_guard,
    "hold": step_hold,
    "recover": step_recover,
    "commit": step_commit,
    "index_prep": step_index_prep,
    "finalize": step_finalize,
    "index_restore": step_index_restore,
    "init_mode": step_init_mode,
    "default_lens": step_default_lens,
    "lens_check": step_lens_check,
    "ask_assemble": step_ask_assemble,
    "ask_read": step_ask_read,
    "ask_emit": step_ask_emit,
}


# Parameters reach a step through the environment (the graph's tool_env), never through
# shell text: a source name like "Bob's chat $(...)" is data, not a command.
STEP_ENV = {
    "select": ("RUN_DIR", "CAP", "ONLY"),
    "lists_prep": ("RUN_DIR",),
    "lists_apply": ("RUN_DIR",),
    "commit": ("RUN_DIR",),
    "hold": ("RUN_DIR",),
    "index_prep": ("RUN_DIR",),
    "init_mode": ("MODE",),
    "ask_assemble": ("ASK_DIR",),
    "ask_read": ("ASK_DIR",),
    "ask_emit": ("ASK_DIR", "FMT"),
}

# reweave's steps (pipeline/reweave.dot) live in wiki_weaver.reweave_steps, and dream's
# (pipeline/dream.dot) in wiki_weaver.dream_steps, which build on this module; each is imported
# when it runs.
REWEAVE_STEPS = (
    "rw_begin",
    "rw_plan_next",
    "rw_plan_take",
    "rw_plan_check",
    "rw_item_next",
    "rw_check",
    "rw_commit",
    "rw_hold",
    "rw_record",
)


DREAM_STEPS = (
    "dr_begin",
    "dr_notes_next",
    "dr_notes_take",
    "dr_page_next",
    "dr_story_take",
    "dr_now_take",
    "dr_compare_take",
    "dr_page_commit",
    "dr_page_hold",
    "dr_across_next",
    "dr_across_take",
    "dr_across_commit",
    "dr_record",
)


def _step_of(verb: str, name: str):
    """A step of ``verb`` (reweave or dream) that, when it stops the run, says why in the run
    dir (stop.json, which the CLI copies into result.json's errored[]: the engine's logs do not
    leave Resolve). A StepStop or PlanError is a refusal with a reason, not a crash: its
    message, and exit 1."""

    def run(*args: str) -> str:
        from . import reweave, reweave_steps

        try:
            module = importlib.import_module(f".{verb}_steps", __package__)
            return module.STEPS[name](*args)
        except (reweave.StepStop, reweave.PlanError) as e:
            reweave_steps.note_stop(args, name, str(e))
            print(f"{verb}: {name}: {e}", file=sys.stderr)
            sys.exit(1)
        except SystemExit as e:
            if e.code not in (0, None):
                reweave_steps.note_stop(args, name, f"exited {e.code}")
            raise
        except BaseException as e:
            reweave_steps.note_stop(args, name, f"{type(e).__name__}: {e}")
            raise

    run.__name__ = name
    return run


STEPS.update({name: _step_of("reweave", name) for name in REWEAVE_STEPS})
STEPS.update({name: _step_of("dream", name) for name in DREAM_STEPS})
STEP_ENV.update({name: ("RUN_DIR",) for name in (*REWEAVE_STEPS, *DREAM_STEPS)})
STEP_ENV["rw_begin"] = ("RUN_DIR", "DRY_RUN", "SOURCES", "PREVIOUS_LENS", "YES")
STEP_ENV["rw_item_next"] = ("RUN_DIR", "CAP")
STEP_ENV["dr_begin"] = ("RUN_DIR", "PAGES", "ALL", "MAX_PAGES", "NO_ACROSS", "NO_NOW")
STEP_ENV["dr_page_next"] = ("RUN_DIR", "CAP")


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] not in STEPS:
        print(f"usage: python -m wiki_weaver.steps {{{','.join(STEPS)}}} [args]", file=sys.stderr)
        sys.exit(2)
    args = argv[1:] or [os.environ.get(k, "") for k in STEP_ENV.get(argv[0], ())]
    token = STEPS[argv[0]](*args)
    print(token)


if __name__ == "__main__":
    main()

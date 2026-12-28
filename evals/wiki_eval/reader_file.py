"""File reader: an agentic loop with list / search / read over a read-only
folder view, answering with the answering model (common.ANSWER_MODEL).

The view is built from an arm config in common.ARMS: which files under the arm's root are visible (globs,
minus `exclude`, optionally only files that also exist under `also_in`) plus overlays (a file shown in
place of another). Nothing is ever written to the folder. Every arm gets the same system prompt, tools and
limits; only the folder and its front door differ.

read() leaves out a page's YAML front matter by default (a one-line note says how many sources it lists);
the front door does the same. Line numbers are always the file's own, so search hits can be read at once.
"""

from __future__ import annotations

import difflib
import fnmatch
import re
import threading
import time
from pathlib import Path, PurePosixPath

import yaml

from . import common
from .common import content_len
from .llm import add_usage, claude, fit_length, text_of


def system_prompt() -> str:
    """Same for every arm; only the suite's subject, dates and limits vary."""
    return f"""You answer questions about {common.SUBJECT} using only the files in a read-only folder. Depending on the folder, it holds wiki pages, the raw sources they were written from, or both.
Today is {common.TODAY}. The files cover sources up to {common.AS_OF}; answer as of then.

Tools: list(dir), search(regex), read(file, offset, limit). You may make at most {common.FILE_LIMITS["tool_calls"]} tool calls, and everything the tools return (plus the front door you were given) may total at most {common.FILE_LIMITS["chars"]:,} characters. Plan your reading and use the budget: one page is rarely enough.

How to read:
- If the folder has a READING.md, it says how the folder is organised: read it first and follow it. When it exists, it opens the front door you are given.
- Check several pages before you answer, not just the first one that matches. A person, a decision or a change over time is usually covered on more than one page, and older entries may sit on other pages.
- Pages cite the sources they draw on. Before you state a date, a name or a number, follow the citation into the source when the source is in the folder (open the file it names, or search for the words it quotes) and check it against the source's own words.

Rules for the answer:
- Use only what the files say. No outside knowledge, no guessing.
- Cite a file for each statement, as [file name] with its folder if it is in one, for example [page.md] or [folder/file.md].
- Say plainly when the files do not hold the answer, or hold only part of it.
- When files disagree, or a later entry changes an earlier one, give the later state and its date.
- At most {common.ANSWER_CHARS:,} characters (about 350 words), with each cited file name counted as [n]. No preamble."""


TOOLS = [
    {
        "name": "list",
        "description": (
            "List the files and subfolders of a folder, relative to the root ('' is the root). Large groups "
            "of similarly named files are summarised as one line; pass `pattern` (a glob such as "
            "'source-*2026-11*') to list them."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"dir": {"type": "string"}, "pattern": {"type": "string"}},
            "required": ["dir"],
        },
    },
    {
        "name": "search",
        "description": (
            "Case-insensitive regular-expression search over the contents of every file. Returns matching "
            "lines as file:line: text, files with the most matches first, at most 50 lines. Optional `path` "
            "is a glob that limits which files are searched (for example 'history/*' or 'resolve*')."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"regex": {"type": "string"}, "path": {"type": "string"}},
            "required": ["regex"],
        },
    },
    {
        "name": "read",
        "description": (
            "Read a file by lines: `offset` is the first line (1-based, default 1) and `limit` the number of "
            "lines (default 200). Long output is cut; continue with a later offset. "
            "Line numbers are the file's own, as in search results. A page's YAML front matter (the block "
            "between --- lines at the top: title, type and the list of sources the page draws on) is left "
            "out and replaced by a one-line note; pass include_front_matter=true to see it."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "file": {"type": "string"},
                "offset": {"type": "integer"},
                "limit": {"type": "integer"},
                "include_front_matter": {"type": "boolean"},
            },
            "required": ["file"],
        },
    },
]

MAX_SEARCH_LINES = 50
MAX_PER_FILE = 5
LINE_WINDOW = 240
GROUP_MIN = 40
LIST_CAP = 300
_GROUP_SEP = re.compile(r"[-_.~]")
# A date in a file name; not digits inside a longer number (".162079-00-00" is a time fraction and offset).
_NAME_DATE = re.compile(r"(?<!\d)20\d\d-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])(?!\d)")

# File texts and front-matter facts, shared by every view and thread-safe.
_texts: dict[Path, str] = {}
_front: dict[Path, dict | None] = {}
_cache_lock = threading.Lock()


def file_text(path: Path) -> str:
    t = _texts.get(path)
    if t is None:
        t = path.read_text(encoding="utf-8", errors="replace")
        with _cache_lock:
            _texts[path] = t
    return t


def _count_sources(block: str) -> int:
    """Number of entries in a front-matter `sources:` field (YAML list, inline or block style)."""
    try:
        data = yaml.safe_load(block)
        if isinstance(data, dict):
            s = data.get("sources")
            if isinstance(s, (list, tuple)):
                return len(s)
            return 1 if s else 0
    except yaml.YAMLError:
        pass
    n, inside = 0, False
    for line in block.splitlines():
        if re.match(r"^sources\s*:", line):
            rest = line.split(":", 1)[1].strip()
            if rest.startswith("["):
                return len([x for x in rest.strip("[]").split(",") if x.strip()])
            inside = True
            continue
        if inside:
            if re.match(r"^\s*-\s", line):
                n += 1
            elif line.strip():
                inside = False
    return n


def front_matter(path: Path) -> dict | None:
    """YAML front matter at the very top of a file: {'end': last line (1-based), 'sources': count} or None.
    Only a file whose first line is '---' has one."""
    if path in _front:
        return _front[path]
    lines = file_text(path).splitlines()
    res = None
    if lines and lines[0].strip() == "---":
        for i in range(1, min(len(lines), 5_000)):
            if lines[i].strip() in ("---", "..."):
                res = {"end": i + 1, "sources": _count_sources("\n".join(lines[1:i]))}
                break
    with _cache_lock:
        _front[path] = res
    return res


def front_matter_note(fm: dict) -> str:
    n = fm["sources"]
    return (
        f"[front matter: {n} source{'' if n == 1 else 's'} listed, omitted (lines 1-{fm['end']}); "
        "include_front_matter=true shows it]"
    )


class FolderView:
    """Read-only view: relative path -> real file, from an arm's include globs, exclusions and overlays."""

    def __init__(self, arm: str):
        cfg = common.ARMS[arm]
        self.arm = arm
        self.root: Path = cfg["root"]
        exclude = set(cfg.get("exclude") or [])
        also_in: Path | None = cfg.get("also_in")
        self.files: dict[str, Path] = {}
        self.dropped_not_also_in: list[str] = []
        for pattern in cfg["include"]:
            for p in sorted(self.root.glob(pattern)):
                rel = p.relative_to(self.root).as_posix()
                if (
                    not p.is_file()
                    or any(part.startswith(".") for part in rel.split("/"))
                    or rel in exclude
                ):
                    continue
                if also_in is not None and not (also_in / rel).is_file():
                    self.dropped_not_also_in.append(rel)
                    continue
                self.files[rel] = p
        for rel, src in (cfg.get("overlay") or {}).items():
            if rel in self.files:
                self.files[rel] = Path(src)
        self.overlays = {
            r: str(s) for r, s in (cfg.get("overlay") or {}).items() if r in self.files
        }
        base: dict[str, list[str]] = {}
        for rel in self.files:
            base.setdefault(rel.split("/")[-1], []).append(rel)
        self.by_base = base
        self.known = set(self.files) | set(base)
        self.dirs = {""}
        for rel in self.files:
            parts = rel.split("/")[:-1]
            for i in range(1, len(parts) + 1):
                self.dirs.add("/".join(parts[:i]))

    # ------------------------------------------------------------ basics
    def text(self, rel: str) -> str:
        return file_text(self.files[rel])

    def front_matter(self, rel: str) -> dict | None:
        return front_matter(self.files[rel])

    def resolve(self, name: str) -> str | None:
        n = (name or "").strip().strip("[]`'\"").lstrip("./").strip()
        if n in self.files:
            return n
        if n.split("/")[-1] in self.by_base and len(self.by_base[n.split("/")[-1]]) == 1:
            return self.by_base[n.split("/")[-1]][0]
        low = {r.lower(): r for r in self.files}
        return low.get(n.lower())

    def exists(self, name: str) -> bool:
        return self.resolve(name) is not None

    def summary(self) -> dict:
        tops: dict[str, int] = {}
        for rel in self.files:
            top = rel.split("/")[0] + "/" if "/" in rel else "(root)"
            tops[top] = tops.get(top, 0) + 1
        return {
            "root": str(self.root),
            "files": len(self.files),
            "by_folder": dict(sorted(tops.items())),
            "overlays": self.overlays,
            "excluded": sorted(common.ARMS[self.arm].get("exclude") or []),
            "dropped_not_also_in": self.dropped_not_also_in,
        }

    # ------------------------------------------------------------ tools
    def list(self, dir: str = "", pattern: str | None = None) -> str:
        d = (dir or "").strip().strip("/")
        if d in (".", "/"):
            d = ""
        if d not in self.dirs:
            return f"No folder '{dir}'. Folders: " + ", ".join(
                sorted(x or "(root)" for x in self.dirs)
            )
        prefix = f"{d}/" if d else ""
        subdirs: dict[str, int] = {}
        files: list[str] = []
        for rel in self.files:
            if not rel.startswith(prefix):
                continue
            rest = rel[len(prefix) :]
            if "/" in rest:
                sub = rest.split("/")[0]
                subdirs[sub] = subdirs.get(sub, 0) + 1
            else:
                files.append(rest)
        files.sort()
        if pattern:
            files = [f for f in files if fnmatch.fnmatch(f, pattern)]
        lines = [f"{s}/  ({n} files)" for s, n in sorted(subdirs.items())]
        groups: dict[str, list[str]] = {}
        if not pattern:
            for f in files:
                groups.setdefault(_GROUP_SEP.split(f, maxsplit=1)[0], []).append(f)
        big = {g for g, members in groups.items() if len(members) > GROUP_MIN}
        # Large groups first (one line each), so a cut listing still shows them; then single files.
        lines += [self._group_line(g, groups[g]) for g in sorted(big)]
        shown = 0
        for f in files:
            if _GROUP_SEP.split(f, maxsplit=1)[0] in big:
                continue
            if shown >= LIST_CAP:
                break
            size = self.files[prefix + f].stat().st_size
            lines.append(f"{f}  ({size:,} bytes)")
            shown += 1
        more = len(files) - shown - sum(len(groups[g]) for g in big)
        if more > 0:
            lines.append(f"... {more} more files not shown; narrow with pattern.")
        head = f"{d or '(root)'}: {len(subdirs)} folders, {len(files)} files" + (
            f" matching '{pattern}'" if pattern else ""
        )
        return head + "\n" + "\n".join(lines)

    @staticmethod
    def _group_line(g: str, members: list[str]) -> str:
        sep = members[0][len(g)] if len(members[0]) > len(g) else "-"
        glob = f"{g}{sep}*"
        dates = sorted(d for f in members for d in _NAME_DATE.findall(f))
        if dates:
            when = f"dates in names {dates[0]} to {dates[-1]}; "
            narrow = f", or narrow it, e.g. pattern='{glob}{dates[-1][:7]}*'"
        else:
            when, narrow = "", ""
        return (
            f"{glob}  ({len(members)} files; {when}e.g. {members[0]}; "
            f"list with pattern='{glob}' to see them{narrow})"
        )

    @staticmethod
    def _in_scope(rel: str, path: str | None) -> bool:
        return not path or fnmatch.fnmatch(rel, path) or fnmatch.fnmatch(rel.split("/")[-1], path)

    def scope(self, path: str | None) -> list[str]:
        """The files a search with this `path` glob looks at."""
        return [rel for rel in self.files if self._in_scope(rel, path)]

    def search(self, regex: str, path: str | None = None) -> str:
        note = ""
        try:
            rx = re.compile(regex, re.IGNORECASE)
        except re.error as exc:
            rx = re.compile(re.escape(regex), re.IGNORECASE)
            note = f"(invalid regex: {exc}; searched it as plain text) "
        per_file: list[tuple[str, list[tuple[int, str]]]] = []
        total = 0
        for rel in self.files:
            if not self._in_scope(rel, path):
                continue
            t = self.text(rel)
            if not rx.search(t):
                continue
            hits = []
            for i, line in enumerate(t.splitlines(), 1):
                m = rx.search(line)
                if m:
                    if len(line) > LINE_WINDOW:
                        a = max(0, m.start() - 90)
                        line = ("..." if a else "") + line[a : a + LINE_WINDOW] + "..."
                    hits.append((i, line.strip()))
            if hits:
                per_file.append((rel, hits))
                total += len(hits)
        if not per_file:
            return note + f"No matches for {regex!r}" + (f" in {path!r}" if path else "") + "."
        per_file.sort(key=lambda x: (-len(x[1]), x[0]))
        out = [
            note
            + f"{total} matching lines in {len(per_file)} files. Showing up to {MAX_SEARCH_LINES} lines, "
            f"at most {MAX_PER_FILE} per file, files with the most matches first."
        ]
        shown = 0
        listed = 0
        for rel, hits in per_file:
            if shown >= MAX_SEARCH_LINES:
                break
            for i, line in hits[:MAX_PER_FILE]:
                if shown >= MAX_SEARCH_LINES:
                    break
                out.append(f"{rel}:{i}: {line}")
                shown += 1
            if len(hits) > MAX_PER_FILE:
                out.append(f"{rel}: ... {len(hits) - MAX_PER_FILE} more matching lines")
            listed += 1
        rest = per_file[listed:]
        if rest:
            out.append(
                "More files with matches: "
                + ", ".join(f"{r} ({len(h)})" for r, h in rest[:30])
                + (f", and {len(rest) - 30} more files" if len(rest) > 30 else "")
            )
        return "\n".join(out)

    def read(
        self,
        file: str,
        offset: int = 1,
        limit: int = 200,
        max_chars: int = 20_000,
        include_front_matter: bool = False,
    ) -> tuple[str, str | None]:
        rel = self.resolve(file)
        if rel is None:
            close = difflib.get_close_matches(
                PurePosixPath(file or "").name, list(self.by_base), n=5, cutoff=0.5
            )
            return f"No such file: {file!r}." + (
                f" Close names: {', '.join(close)}" if close else ""
            ), None
        lines = self.text(rel).splitlines(keepends=True)
        n = len(lines)
        start = max(1, int(offset or 1))
        fm_note = ""
        fm = None if include_front_matter else self.front_matter(rel)
        if fm and start <= fm["end"]:
            start = fm["end"] + 1
            fm_note = front_matter_note(fm) + "\n"
        if start > n:
            if fm_note:
                return f"[{rel} · {n} lines]\n{fm_note}[end of file]", rel
            return f"[{rel} has {n} lines; offset {start} is past the end]", rel
        end = min(n, start + max(1, int(limit or 200)) - 1)
        chunk = "".join(lines[start - 1 : end])
        budget = max(200, max_chars - len(fm_note))
        cut_note = ""
        if len(chunk) > budget:
            cut = chunk.rfind("\n", 0, budget)
            if cut > 0:
                chunk = chunk[: cut + 1]
                end = start + chunk.count("\n") - 1
            else:
                chunk = chunk[:budget]
                end = start
                cut_note = f" (line {start} cut at {budget:,} characters)"
        header = f"[{rel} · lines {start}-{end} of {n}{cut_note}]\n"
        footer = f"\n[more: read(file='{rel}', offset={end + 1})]" if end < n else "\n[end of file]"
        return header + fm_note + chunk + footer, rel

    def front_door(
        self, names: list[str], file_chars: int, line_chars: int
    ) -> tuple[str, list[dict]]:
        """The files (or listings) read for the reader before its first turn. Each one is cut at `file_chars`
        characters, with a note saying where to continue; front matter is left out as in read(); lines over
        `line_chars` are shortened."""
        parts: list[str] = []
        info: list[dict] = []
        for name in names:
            if name.startswith("list:"):
                d = name[len("list:") :]
                out = self.list(d)
                body = out
                cut = len(out) > file_chars
                if cut:
                    body = out[: out.rfind("\n", 0, file_chars)]
                head = f"=== list(dir='{d}')" + (
                    f" (cut at {file_chars:,} characters; list(dir='{d}', pattern=...) shows more) ==="
                    if cut
                    else " ==="
                )
                parts.append(head + "\n" + body)
                info.append({"file": f"list:{d}", "chars": len(body), "cut": cut})
                continue
            rel = self.resolve(name)
            if rel is None or rel != name:
                continue
            lines = self.text(rel).splitlines()
            fm = self.front_matter(rel)
            first = fm["end"] + 1 if fm else 1
            buf: list[str] = []
            used = 0
            clipped = False
            last = first - 1
            for i in range(first, len(lines) + 1):
                line = lines[i - 1]
                if len(line) > line_chars:
                    line = line[:line_chars] + " [...]"
                    clipped = True
                if used + len(line) + 1 > file_chars:
                    break
                buf.append(line)
                used += len(line) + 1
                last = i
            notes = []
            if fm:
                n = fm["sources"]
                notes.append(
                    f"front matter (lines 1-{fm['end']}, {n} source{'' if n == 1 else 's'} listed) omitted"
                )
            if clipped:
                notes.append(f"long lines shortened to {line_chars} characters")
            if last < len(lines):
                notes.append(f"continues at line {last + 1}: read(file='{rel}', offset={last + 1})")
            parts.append(
                f"=== {rel} (lines {first}-{last} of {len(lines)}"
                + ("; " + "; ".join(notes) if notes else "")
                + ") ===\n"
                + "\n".join(buf)
            )
            info.append(
                {
                    "file": rel,
                    "first_line": first,
                    "last_line": last,
                    "lines": len(lines),
                    "chars": used,
                }
            )
        return "\n\n".join(parts), info


_views: dict[str, FolderView] = {}
_views_lock = threading.Lock()


def get_view(arm: str) -> FolderView:
    with _views_lock:
        if arm not in _views:
            _views[arm] = FolderView(arm)
        return _views[arm]


def build_front_door(arm: str) -> tuple[str, list[dict]]:
    lim = common.FILE_LIMITS
    return get_view(arm).front_door(
        common.ARMS[arm].get("front_door") or [],
        lim["front_door_file_chars"],
        lim["front_door_line_chars"],
    )


def _flag(v) -> bool:
    return v if isinstance(v, bool) else str(v).strip().lower() in ("true", "1", "yes")


def _run_tool(view: FolderView, name: str, args: dict, remaining: int) -> tuple[str, str | None]:
    if remaining <= 0:
        return "Character budget used up. Write your final answer now.", None
    try:
        if name == "list":
            out, rel = view.list(args.get("dir", ""), args.get("pattern")), None
        elif name == "search":
            out, rel = view.search(str(args.get("regex", "")), args.get("path")), None
        elif name == "read":
            out, rel = view.read(
                str(args.get("file", "")),
                int(args.get("offset") or 1),
                int(args.get("limit") or 200),
                max_chars=min(common.FILE_LIMITS["read_call_chars"], remaining),
                include_front_matter=_flag(args.get("include_front_matter", False)),
            )
        else:
            out, rel = f"Unknown tool {name!r}.", None
    except Exception as exc:  # noqa: BLE001 - a tool error is reported to the model, never fatal
        out, rel = f"Tool error: {type(exc).__name__}: {exc}", None
    if len(out) > remaining:
        out = out[:remaining] + "\n[cut: character budget used up]"
    return out, rel


class _Effort:
    """What the reader did: calls per tool, files opened with read() (distinct, in the order first opened),
    and sources touched: files under _sources/ that were read, or searched with a `path` naming that one
    file (how readers often follow a citation into its source)."""

    def __init__(self, view: FolderView):
        self.view = view
        self.counts = {"list": 0, "search": 0, "read": 0, "front_matter_asked": 0}
        self.opened: list[str] = []
        self.touched: list[str] = []

    def record(self, name: str, args: dict, rel: str | None) -> None:
        if name in self.counts:
            self.counts[name] += 1
        files: list[str] = []
        if name == "read":
            self.counts["front_matter_asked"] += _flag(args.get("include_front_matter", False))
            if rel:
                files = [rel]
                if rel not in self.opened:
                    self.opened.append(rel)
        elif name == "search" and args.get("path"):
            scope = self.view.scope(str(args["path"]))
            files = scope if len(scope) == 1 else []
        for f in files:
            if f.startswith("_sources/") and f not in self.touched:
                self.touched.append(f)

    def metrics(self) -> dict:
        src = [f for f in self.opened if f.startswith("_sources/")]
        return {
            "reads": self.counts["read"],
            "searches": self.counts["search"],
            "lists": self.counts["list"],
            "front_matter_asked": self.counts["front_matter_asked"],
            "files_opened": self.opened,
            "n_files_opened": len(self.opened),
            "n_sources_opened": len(src),
            "n_pages_opened": len(self.opened) - len(src),
            "sources_touched": self.touched,
            "n_sources_touched": len(self.touched),
            "files_read": sorted(self.opened),
        }


def answer(qid: str, question: str, arm: str, run: int) -> dict:
    t0 = time.time()
    view = get_view(arm)
    lim = common.FILE_LIMITS
    front, front_info = build_front_door(arm)
    used = len(front)
    first = f"Question: {question}"
    if front:
        first += (
            "\n\nThe folder's front door, read for you (it counts toward your character budget):\n\n"
            + front
        )
    messages: list[dict] = [{"role": "user", "content": first}]
    usage: dict = {}
    log: list[dict] = []
    calls = 0
    effort = _Effort(view)
    thinking_chars = 0
    forced = False
    final = ""
    stop = None
    turns = 0
    for _ in range(40):
        turns += 1
        resp, u = claude(
            messages,
            system=system_prompt(),
            tools=TOOLS,
            tool_choice={"type": "none"} if forced else None,
            max_tokens=8_000,
        )
        add_usage(usage, u)
        thinking_chars += sum(
            len(getattr(b, "thinking", "") or "") for b in resp.content if b.type == "thinking"
        )
        uses = [b for b in resp.content if b.type == "tool_use"]
        messages.append(
            {
                "role": "assistant",
                "content": [b.model_dump(exclude_none=True) for b in resp.content],
            }
        )
        if not uses:
            final = text_of(resp)
            stop = resp.stop_reason
            break
        results: list[dict] = []
        for b in uses:
            args = dict(b.input) if isinstance(b.input, dict) else {}
            if calls >= lim["tool_calls"] or used >= lim["chars"]:
                out, rel, ran = (
                    "Not run: tool limit reached. Write your final answer now.",
                    None,
                    False,
                )
            else:
                calls += 1
                out, rel = _run_tool(view, b.name, args, lim["chars"] - used)
                used += len(out)
                ran = True
                effort.record(b.name, args, rel)
            results.append({"type": "tool_result", "tool_use_id": b.id, "content": out})
            log.append(
                {
                    "turn": turns,
                    "tool": b.name,
                    "input": args,
                    "ran": ran,
                    "chars": len(out),
                    "output": out,
                }
            )
        if calls >= lim["tool_calls"] or used >= lim["chars"]:
            forced = True
            results.append(
                {
                    "type": "text",
                    "text": f"You have used your tool budget ({calls} calls, {used:,} characters). "
                    "Write your final answer now.",
                }
            )
        messages.append({"role": "user", "content": results})
    else:
        stop = "turn_cap"
    final, first_answer, rewrites = fit_length(
        messages, final, usage, system=system_prompt(), tools=TOOLS
    )
    return {
        "question_id": qid,
        "arm": arm,
        "run": run,
        "reader": "file",
        "label": common.ARMS[arm]["label"],
        "model": common.ANSWER_MODEL,
        "question": question,
        "answer": final,
        "stop": stop,
        "seconds": round(time.time() - t0, 1),
        "metrics": {
            "tool_calls": calls,
            **effort.metrics(),
            "chars_read": used,
            "front_door_chars": len(front),
            "turns": turns,
            "thinking_chars": thinking_chars,
            "answer_chars": len(final),
            "answer_content_chars": content_len(final),
            "first_answer_chars": content_len(first_answer),
            "rewrites": rewrites,
        },
        "usage": usage,
        "limits": {
            "tool_calls": lim["tool_calls"],
            "chars": lim["chars"],
            "answer_chars": common.ANSWER_CHARS,
        },
        "view": view.summary(),
        "front_door_files": front_info,
        "front_door": front,
        "first_answer": first_answer if rewrites else None,
        "tool_log": log,
    }

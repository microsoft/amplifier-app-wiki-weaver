"""The steps of pipeline/dream.dot: `python -m wiki_weaver.steps dr_<step>`, with the corpus as
the working directory. Each prints its routing token (wiki_weaver.steps.main).

    dr_begin -> [dr_notes_next -> notes (MODEL) -> dr_notes_take]*
      -> [dr_page_next -> story (MODEL) -> dr_story_take -> now (MODEL) -> dr_now_take
            -> compare (MODEL) -> dr_compare_take -> dr_page_commit | dr_page_hold]*
      -> [dr_across_next -> across (MODEL) -> dr_across_take]* -> dr_across_commit -> dr_record

The work itself is wiki_weaver.dream's; these steps journal it, commit it and route. One run of
the graph is one pass, because the engine bounds the steps of a run: the CLI runs it again on
the same run dir while work is left. What the run has done is in the run dir (progress.json,
changes.jsonl); what the wiki has done is in .wiki/dream/state.json, a page at a time, so a run
that was stopped is taken up by the next one at the next due page.
"""

from __future__ import annotations

import sys
import time
from collections import Counter
from pathlib import Path

from . import derived
from . import dream as dr
from . import ledger as lg
from . import steps as st
from .lib import atomic_write_text, wiki_work
from .reweave import _names, _short, append_log, jread, jwrite, lens_text, now_iso, today
from .reweave_steps import model_failure
from .rollover import page_types
from .sources import normalize_ws, read_text, split_frontmatter

W = Path(".")
OPTIONS, PROGRESS = "options.json", "progress.json"  # in the run dir


# ---------------------------------------------------------------- the run, and what is in flight


def _opts(run_dir: str) -> dict:
    return jread(Path(run_dir) / OPTIONS, {}) or {}


def _progress(run_dir: str) -> dict:
    return jread(Path(run_dir) / PROGRESS, {}) or {}


def _save(run_dir: str, progress: dict) -> None:
    jwrite(Path(run_dir) / PROGRESS, progress)


def _cur() -> dict:
    return jread(wiki_work(W) / dr.CURRENT, {}) or {}


def _save_cur(cur: dict) -> None:
    jwrite(wiki_work(W) / dr.CURRENT, cur)


def _open(op: str, paths: list[str]) -> None:
    """Start an operation: the journal first, because scratch no journal names would stop the
    next run's recovery."""
    st.clear_work()
    st.journal_open(op, None, None, paths)


def _close(paths: list[str], message: str) -> None:
    st.commit_paths(paths, message)
    st.journal_committed()
    st.clear_work()


def _answer(name: str) -> tuple[str, list[str]]:
    """What the model step wrote to .wiki/work/``name``, and that it did not, as a finding.
    Whatever it changed in the wiki itself is put back: a model writes only .wiki/work/."""
    stray = st.changed_paths()
    if stray:
        st.journal_update(paths=stray)
        st._revert_writes(set(stray))
        print(f"dream: a model step changed files itself (reverted): {stray}", file=sys.stderr)
    p = wiki_work(W) / name
    text = read_text(p) if p.is_file() else ""
    if text.strip():
        return text, []
    also = f"; you changed {_names(stray)} instead, which was undone" if stray else ""
    return "", [f"nothing was written to .wiki/work/{name}{also}"]


def _model_failed(run_dir: str, node: str) -> str | None:
    """Why the model step ``node`` just failed, when the engine recorded that it did; None when
    it did not, or left no record."""
    found = sorted(
        (Path(run_dir) / "engine").rglob(f"{node}/status.json"), key=lambda p: p.stat().st_mtime
    )
    status = jread(found[-1], {}) if found else {}
    if not isinstance(status, dict) or status.get("status") != "fail":
        return None
    return st.model_failure_from(found[-1], node)[1]


def _log(run_dir: str, progress: dict, line: str) -> None:
    """Append ``line`` to log.md, under a heading for this run the first time."""
    head = "" if progress.get("logged") else (
        f"## {today()} \u00b7 {Path(run_dir).name}\n\n**Dream**: what the wiki can say with "
        f"hindsight. What each page said before is in {dr.PREVIOUS_DIR}/.\n\n"
    )  # fmt: skip
    progress["logged"] = True
    append_log(W, head + line)


def step_begin(
    run_dir: str,
    pages: str = "",
    every: str = "",
    max_pages: str = "",
    no_across: str = "",
    no_now: str = "",
) -> str:
    """Open a pass. The run's first one picks its pages (dream.due_pages, at most ``max_pages``);
    a later one goes on with them. `go`, or `nothing` when no page is due and the step across
    the pages is not owed."""
    progress = _progress(run_dir)
    if not progress:
        named = [n for n in pages.split(",") if n.strip() and n != "-"]
        due, _ = dr.due_pages(W, named, every == "1")
        cap = int(max_pages) if max_pages.isdigit() else len(due)
        opts = {"no_across": no_across == "1", "no_now": no_now == "1"}
        jwrite(Path(run_dir) / OPTIONS, opts)
        progress = {
            "pages": [d["page"] for d in due[:cap]],
            "tried": [],  # pages opened, over the run
            "noted": [],  # history files, or parts, handed to the notes step
            "parts": {},  # {history file: {part: its notes}}, until all its parts are read
            "notes": {"files": 0, "kept": 0, "dropped": 0, "failed": {}},
            "failures": 0,  # model steps that failed in a row
            "across": {},
        }
    progress.update(batches=0, opened=0, done=0)  # this pass's
    _save(run_dir, progress)
    owed = dr.read_state(W).get("across_due") and not _opts(run_dir).get("no_across")
    return "go" if progress["pages"] or owed else "nothing"


# ---------------------------------------------------------------- notes on history files


def step_notes_next(run_dir: str) -> str:
    """Hand the notes step the next history files that have none, as many whole ones as a batch
    holds: `notes`. `done` when every file has notes or was tried in this run (or no page is to
    be dreamed); `pause` when this pass has read its share."""
    progress = _progress(run_dir)
    todo = [p for p in dr.parts_to_note(W) if p.id not in progress["noted"]]
    if not todo or not progress["pages"]:
        return "done"
    if progress["batches"] >= dr.BATCHES_PER_PASS or progress["failures"] >= dr.GIVE_UP:
        return "pause"
    batch = dr.next_batch(todo)
    progress["batches"] += 1
    progress["noted"] += [p.id for p in batch]
    _save(run_dir, progress)
    _open("dream-notes", [dr.notes_rel(p.file) for p in batch])
    cur = {"parts": [[p.file, p.n, p.of] for p in batch], "tries": 1, "stand": {}}
    _ask_notes(cur, "".join(p.shown() for p in batch))
    print(f"dream: notes on {_names([p.id for p in batch])}", file=sys.stderr)
    return "notes"


def _ask_notes(cur: dict, batch: str, tail: str = "") -> None:
    given = [
        dr.listed(dr.BATCH, batch, f"{len(cur['parts'])} history file(s), each between marks.")
    ]
    (wiki_work(W) / dr.OUT_MD).unlink(missing_ok=True)  # never a stale answer
    text = dr.render_input(W, "notes", given, tail)
    dr.write_inputs(W, {dr.INPUT: text, dr.BATCH: batch})
    _save_cur(cur)


def step_notes_take(run_dir: str) -> str:
    """After the notes step, failed or not: keep each note whose citation is in its history
    file as it stands there. `retry`, once, when a file got no usable notes or more than
    NOTES_BAD_MAX of them do not stand; else save what stands, commit it, and `next`. Notes are
    written once, so an answer the step did not finish is never used: of a file, only an
    earlier whole answer with nothing wrong in it is kept, and the rest wait for the next run."""
    cur, progress = _cur(), _progress(run_dir)
    failed = _model_failed(run_dir, "notes")
    text, findings = _answer(dr.OUT_MD)
    if failed:
        cur["stand"] = {v: s for v, s in cur["stand"].items() if not s["dropped"]}
    elif _keep_notes(cur, text, findings) and cur["tries"] < dr.ATTEMPTS:
        cur["tries"] += 1
        _ask_notes(cur, read_text(wiki_work(W) / dr.BATCH), dr.again(text, findings, 26_000))
        return "retry"
    written = _save_notes(cur, progress, failed or "the notes step gave none that stand, twice")
    progress["failures"] = progress["failures"] + 1 if failed else 0
    progress["done"] += len(written)
    if written:
        _close(written, f"dream: notes on {len(written)} history file(s)")
    st.clear_work()
    _save(run_dir, progress)
    return "next"


def _keep_notes(cur: dict, text: str, findings: list[str]) -> bool:
    """Keep the notes of answer ``text`` that stand, a file's from the attempt that gave more of
    them, and add to ``findings`` what does not. True when it is to be asked for again."""
    got = dr.parse_notes(text)
    again, bad, total = bool(findings), 0, 0
    for vol, _, _ in cur["parts"]:
        notes = got.get(vol)
        if notes is None:
            again = True
            findings.append(f"{vol}: no notes: start them with `### {vol}`")
            continue
        good, wrong = dr.check_notes(read_text(W / vol), notes)
        bad, total = bad + len(wrong), total + len(notes.lines)
        why = "ends with no citation copied whole and exactly from the file"
        findings += [f"{vol}: this note {why}, nor [no citation]: {ln}" for ln in wrong]
        if not notes.summary:
            findings.append(f"{vol}: no `Summary:` line")
        if (wrong and not good) or not notes.summary:
            again = True
        best = cur["stand"].get(vol)
        if (good or not wrong) and (best is None or len(good) >= len(best["lines"])):
            cur["stand"][vol] = {"summary": notes.summary, "lines": good, "dropped": len(wrong)}
    return again or bad > dr.NOTES_BAD_MAX * total


def _save_notes(cur: dict, progress: dict, why: str) -> list[str]:
    """Write the notes that stand, a file's once all its parts are read. Returns the paths."""
    counts, written = progress["notes"], []
    for vol, n, of in cur["parts"]:
        stands = cur["stand"].get(vol)
        if stands is None:
            counts["failed"][vol] = why
            print(f"dream: no notes on {vol}: {why}", file=sys.stderr)
            continue
        parts = progress["parts"].setdefault(vol, {})
        parts[str(n)] = stands
        if len(parts) < of:
            continue
        got = [parts[str(k)] for k in range(1, of + 1)]
        notes = dr.merge_parts([dr.Notes(p["summary"], p["lines"]) for p in got])
        atomic_write_text(W / dr.notes_rel(vol), dr.render_notes(vol, notes), 0o644)
        written.append(dr.notes_rel(vol))
        counts["files"] += 1
        counts["kept"] += len(notes.lines)
        counts["dropped"] += sum(p["dropped"] for p in got)
    return written


# ---------------------------------------------------------------- a page


def step_page_next(run_dir: str, cap: str = "") -> str:
    """Open the run's next page: journal it, gather its record and its recent sources, and hand
    the story step its input: `story`. A page whose history files have no notes, or whose input
    would not fit, is held with no model call. `done` when none is left; `pause` when this pass
    has opened ``cap`` of them (PAGES_PER_PASS), or model steps keep failing."""
    share = int(cap) if cap.isdigit() else dr.PAGES_PER_PASS
    while True:
        progress = _progress(run_dir)
        todo = [p for p in progress["pages"] if p not in progress["tried"]]
        if not todo:
            return "done"
        if progress["opened"] >= share or progress["failures"] >= dr.GIVE_UP:
            return "pause"
        name = todo[0]
        progress["tried"].append(name)
        progress["opened"] += 1
        _save(run_dir, progress)
        _open("dream", [name, dr.STATE_REL, dr.previous_rel(name), "log.md"])
        cur = {"page": name, "tries": 1, "round": 1, "calls": 0, "t0": time.time()}
        try:
            _gather(cur, progress["notes"]["failed"])
            _ask(cur, "story")
        except dr.StepStop as e:
            _held(run_dir, cur, str(e), lg.KIND_CHECKS)
            continue
        print(f"dream: {name}", file=sys.stderr)
        return "story"


def _gather(cur: dict, failed: dict[str, str]) -> None:
    """The page's record and recent sources, to .wiki/work/, and what its steps are told."""
    name = cur["page"]
    if got := dr.unfit(W, name, page_types(W)):
        raise dr.Refused(got[0])
    page = dr.page_text(W, name)
    missing = [v for v in dr.own_volumes(W, name, page) if dr.read_notes(W, v) is None]
    if missing:
        why = failed.get(missing[0], "it is not in this wiki")
        raise dr.Refused(f"no notes on its history file(s) {_names(missing, 3)}: {why}")
    fm = split_frontmatter(page)[0] or {}
    old = dr.without_related(derived.current_state(page))
    room = dr.page_room(W, old)
    record = dr.gather_record(
        W, name, page, dr._type_of(page_types(W), page), min(dr.FILE_MAX, room)
    )
    recent = dr.recent_sources(W, page, min(dr.SOURCES_MAX, room - dr.size(record.text)))
    files = {dr.RECORD: record.text, **({dr.RECENT: recent} if recent else {})}
    dr.write_inputs(W, files)
    kind = str(fm.get("type") or "")
    title = str(fm.get("title") or name[:-3])
    cur.update(old=old, cut=record.cut, recent=bool(recent))
    cur["given"] = dr.page_given(name, title, kind, lens_text(W), record.text, recent)


def _ask(cur: dict, step: str, tail: str = "") -> None:
    """The input of model step ``step`` for the page in flight: its instructions, and ``tail``,
    beside the record and the recent sources, which stay as they are for all its steps. Only
    the comparison is given the old Current state."""
    work = wiki_work(W)
    files = {n: read_text(work / n) for n in (dr.RECORD, dr.RECENT) if (work / n).is_file()}
    for name in (dr.OUT_MD, dr.OUT_JSON, dr.PAIR):
        (work / name).unlink(missing_ok=True)  # never a stale answer, nor what is withheld
    given = cur["given"]
    if step == "compare":
        old = cur["old"].strip() or "(The page has none yet: `old_claims` is empty.)"
        files[dr.PAIR] = (
            f"# The old section\n\n{old}\n\n# The new section\n\n{cur['new'].strip()}\n"
        )
        given = [*given, dr.listed(dr.PAIR, files[dr.PAIR], "the old section, then the new one.")]
    dr.write_inputs(W, {**files, dr.INPUT: dr.render_input(W, step, given, tail)})
    cur.update(stage=step, calls=cur["calls"] + 1)
    _save_cur(cur)


def _go(cur: dict, step: str, token: str, tail: str = "") -> str:
    """``token``, once model step ``step`` has its input; `hold` when that would not fit."""
    try:
        _ask(cur, step, tail)
    except dr.TooBig as e:
        cur["why"] = str(e)
        _save_cur(cur)
        return "hold"
    return token


def _record() -> str:
    return read_text(wiki_work(W) / dr.RECORD)


def step_story_take(run_dir: str) -> str:
    """Check the Turning points: `retry` once with what is wrong, then go on without them (the
    page keeps those it has). `now`, or `commit` when the run writes the story only."""
    cur = _cur()
    page = dr.page_text(W, cur["page"])
    text, problems = _answer(dr.OUT_MD)
    section = ""
    if not problems:
        section, problems = dr.check_story(W, cur["page"], page, text, _record())
    if problems and cur["tries"] < dr.ATTEMPTS:
        cur["tries"] += 1
        return _go(cur, "story", "retry", dr.again(text, problems))
    if problems:
        why = f"checks failed twice: {'; '.join(problems[:3])}"
        cur["story"] = {"outcome": dr.HELD, "why": why}
    else:
        n = section.count("\n- ")
        why = f"{n} turning point(s)" if n else "the subject has none"
        cur["story"] = {"outcome": dr.WRITTEN if section else dr.NONE, "why": why, "text": section}
    cur["tries"] = 1
    if _opts(run_dir).get("no_now"):
        cur["now"] = {"outcome": dr.KEPT_OLD, "why": "--no-now: the story only"}
        _save_cur(cur)
        return "commit"
    return _go(cur, "now", "now")


def step_now_take(run_dir: str) -> str:
    """Check the new Current state as the engine checks a write: `retry` once with what is
    wrong, then `commit` the page with the one it has. `compare` when it stands."""
    cur = _cur()
    page = dr.page_text(W, cur["page"])
    text, problems = _answer(dr.OUT_MD)
    section = ""
    if not problems:
        section, problems = dr.check_now(W, cur["page"], page, text, _record())
    if problems and cur["tries"] < dr.ATTEMPTS:
        cur["tries"] += 1
        return _go(cur, "now", "retry", dr.again(text, problems))
    if problems:
        after = " after the comparison" if cur["round"] > 1 else ""
        why = f"checks failed twice{after}: {'; '.join(problems[:3])}"
        cur["now"] = {"outcome": dr.HELD, "why": why}
        _save_cur(cur)
        return "commit"
    if normalize_ws(section) == normalize_ws(cur["old"]):
        cur["now"] = {"outcome": dr.KEPT_OLD, "why": "nothing gained: it says the same words"}
        _save_cur(cur)
        return "commit"
    cur.update(new=section, tries=1)
    return _go(cur, "compare", "compare", _recheck(cur))


def _recheck(cur: dict) -> str:
    """What a comparison after the first is given besides the two sections (dream.recheck)."""
    prior = cur.get("prior")
    return dr.recheck(prior["cmp"], prior["new"]) + "\n" if prior else ""


def step_compare_take(run_dir: str) -> str:
    """Decide between the old Current state and the new (dream.verdict): `again` sends the new
    one back, until its ROUNDS are up, with what it lost or cannot support; `commit` otherwise. An answer that is
    not in its form is asked for once more (`retry`), and after that the old one stays."""
    cur = _cur()
    had_old = bool(cur["old"].strip())
    text, problems = _answer(dr.OUT_JSON)
    cmp: dict = {}
    if not problems:
        cmp, problems = dr.read_compare(text, had_old)
    if problems and cur["tries"] < dr.ATTEMPTS:
        cur["tries"] += 1
        return _go(cur, "compare", "retry", _recheck(cur) + dr.again(text, problems))
    if problems:
        why = f"the comparison gave no usable answer twice: {'; '.join(problems[:3])}"
        cur["now"] = {"outcome": dr.HELD, "why": why}
        _save_cur(cur)
        return "commit"
    saved = Path(run_dir) / "compare" / f"{cur['page'][:-3]}-{cur['round']}.json"
    jwrite(saved, {**cmp, "old_section": cur["old"], "new_section": cur["new"]})
    cur["claims"] = dict(Counter(c["status"] for c in cmp["old_claims"]))
    cur["unsupported_new"] = len(cmp["unsupported_new_claims"])
    cur["not_found"] = [c["claim"] for c in cmp["old_claims"] if c["status"] == dr.NOT_FOUND]
    outcome, why = dr.verdict(cmp, had_old, last=cur["round"] >= dr.ROUNDS)
    findings = dr.compare_findings(cmp)
    if cur["round"] == 1:  # once: what the record lacks and cannot be restored blocks nothing
        findings += dr.still_quoted(W, cmp["old_claims"])
    if outcome == dr.AGAIN or (cur["round"] == 1 and findings and outcome != dr.KEPT_OLD):
        cur.update(round=cur["round"] + 1, tries=1, prior={"cmp": cmp, "new": cur["new"]})
        return _go(cur, "now", "again", dr.again(cur["new"], findings))
    cur["now"] = {"outcome": outcome, "why": why}
    _save_cur(cur)
    return "commit"


def step_page_commit(run_dir: str) -> str:
    """Write the page, what it said before (.wiki/dream/previous/), its state and a log entry,
    in one commit - once nothing outside the two sections and the History list's summaries
    changed, and lint finds nothing new on it. Else the page is held as it was."""
    cur, progress = _cur(), _progress(run_dir)
    name, story, now = cur["page"], cur["story"], cur["now"]
    before = dr.page_text(W, name)
    after = dr.compose(
        W,
        name,
        before,
        state=cur["new"] if now["outcome"] == dr.REPLACED else None,
        story=None if story["outcome"] == dr.HELD else story["text"],
    )
    problems = dr.changed_outside(name, before, after) + dr.new_lint(W, name, before, after)
    if problems:
        _held(run_dir, cur, f"the page as dreamed fails its checks: {problems[0]}", lg.KIND_CHECKS)
        return "next"
    run = Path(run_dir).name
    path = W / name
    state, stands = dr.read_state(W), dr.copy_stands(W, name, before, after)
    if not stands:
        atomic_write_text(W / dr.previous_rel(name), dr.render_previous(name, run, before), 0o644)
    if after != before:
        atomic_write_text(path, after, path.stat().st_mode & 0o777)
    earlier = state["pages"].get(name) if stands else None
    state["pages"][name] = dr.page_entry(W, name, before, after, run, earlier)
    state["across_due"] = True
    dr.write_state(W, state)
    said = {dr.WRITTEN: "Turning points written", dr.NONE: "no Turning points", dr.HELD: "Turning points left as they were"}  # fmt: skip
    did = {dr.REPLACED: "Current state replaced", dr.KEPT_OLD: "Current state kept", dr.HELD: "Current state left as it was"}  # fmt: skip
    line = (
        f"- **{name}**: {said[story['outcome']]} ({_short(story['why'], 200)}); "
        f"{did[now['outcome']]} ({_short(now['why'], 300)})."
    )
    if note := dr.cut_note(cur.get("cut") or {}).strip():
        line += f" {_short(note, 400)}"
    _log(run_dir, progress, line)
    _close(
        [name, dr.STATE_REL, dr.previous_rel(name), "log.md"],
        f"dream: {name}: story {story['outcome']}, now {now['outcome']}",
    )
    progress["done"] += 1
    progress["failures"] = 0
    _save(run_dir, progress)
    _row(run_dir, cur, "converged", "", "", [name] if after != before else [])
    print(f"dream: {name}: story {story['outcome']}, now {now['outcome']}", file=sys.stderr)
    return "next"


def step_page_hold(run_dir: str) -> str:
    """A model step failed, or its input would not fit: the page stays as it was and stays due.
    The other pages go on."""
    cur, progress = _cur(), _progress(run_dir)
    kind, why = lg.KIND_CHECKS, cur.get("why")
    if not why:
        kind, why = model_failure(Path(run_dir), cur["stage"])
        progress["failures"] += 1
        _save(run_dir, progress)
    _held(run_dir, cur, why, kind)
    return "next"


def _held(run_dir: str, cur: dict, why: str, kind: str) -> None:
    """Put back whatever the page's steps wrote, and record why it is held. Its state stands as
    it was, so the page is still due."""
    left = set(st.changed_paths()) | {cur["page"]}
    st.journal_update(paths=left)
    st._revert_writes(left)
    st.clear_work()
    held = {"outcome": dr.HELD, "why": why}
    _row(run_dir, {**cur, "story": held, "now": held}, "failed", why, kind, [])
    print(f"dream: {cur['page']}: held: {why}", file=sys.stderr)


def _row(run_dir: str, cur: dict, status: str, why: str, kind: str, pages: list[str]) -> None:
    row = {
        "source": cur["page"],
        "status": status,
        "reason": why,
        "failure_kind": kind,
        "errors": [why] if why else [],
        "pages_touched": pages,
        "story": cur["story"]["outcome"],
        "story_why": cur["story"]["why"],
        "now": cur["now"]["outcome"],
        "now_why": cur["now"]["why"],
        "claims": cur.get("claims") or {},
        "unsupported_new_claims": cur.get("unsupported_new") or 0,
        "claims_not_found": cur.get("not_found") or [],
        "record_cut": cur.get("cut") or {},
        "recent_sources": bool(cur.get("recent")),
        "model_calls": cur["calls"],
        "wall_seconds": round(time.time() - cur["t0"], 1),
    }
    st.jappend(Path(run_dir) / "changes.jsonl", row)


# ---------------------------------------------------------------- across the pages


def step_across_next(run_dir: str) -> str:
    """Hand the across step the next group of pages: `across`. `commit` when every group is
    read; `done` when it is not to run: --no-across, or no page dreamed since it last did."""
    progress, state = _progress(run_dir), dr.read_state(W)
    if _opts(run_dir).get("no_across") or not state.get("across_due"):
        return "done"
    across = progress["across"]
    if "groups" not in across:
        hubs = dr.hubs_with_sections(W)
        groups = dr.across_groups(hubs, dr.across_room(W)) if len(hubs) > 1 else []
        across.update(groups=groups[: dr.GROUPS_MAX], next=0, failed=[])
        if len(groups) > dr.GROUPS_MAX:
            across["failed"].append(f"{len(groups) - dr.GROUPS_MAX} group(s) past the first {dr.GROUPS_MAX}")  # fmt: skip
    k = across["next"]
    if k < len(across["groups"]) and progress["failures"] >= dr.GIVE_UP:
        across["failed"].append(f"groups {k + 1} to {len(across['groups'])}: not tried")
        k = across["next"] = len(across["groups"])
    if k >= len(across["groups"]):
        _save(run_dir, progress)
        return "commit"
    across["next"] = k + 1
    _save(run_dir, progress)
    _open("dream-across", [dr.PROPOSALS_REL, dr.PROPOSALS_MD_REL])
    _ask_across({"group": k, "tries": 1}, across["groups"][k])
    print(f"dream: across {len(across['groups'][k])} pages", file=sys.stderr)
    return "across"


def _ask_across(cur: dict, pages: list[str], tail: str = "") -> None:
    (wiki_work(W) / dr.OUT_JSON).unlink(missing_ok=True)  # never a stale answer
    dr.write_inputs(W, dr.across_inputs(W, pages, tail))
    _save_cur(cur)


def step_across_take(run_dir: str) -> str:
    """After the across step, failed or not: keep its proposals for dr_across_commit, asking
    once more (`retry`) when they are not in their form; a group that still has none is
    recorded. Then `next`."""
    cur, progress = _cur(), _progress(run_dir)
    across, k = progress["across"], cur["group"]
    failed = _model_failed(run_dir, "across")
    text, problems = _answer(dr.OUT_JSON)
    got: dict = {}
    if not problems:
        got, problems = dr.read_across(text)
    if problems and not failed and cur["tries"] < dr.ATTEMPTS:
        cur["tries"] += 1
        _ask_across(cur, across["groups"][k], dr.again(text, problems))
        return "retry"
    if failed or problems:
        across["failed"].append(f"group {k + 1} ({len(across['groups'][k])} pages): {failed or problems[0]}")  # fmt: skip
    else:
        jwrite(Path(run_dir) / f"across-{k:02d}.json", got)
    progress["failures"] = progress["failures"] + 1 if failed else 0
    _save(run_dir, progress)
    st.clear_work()
    return "next"


def step_across_commit(run_dir: str) -> str:
    """Write every proposal whose quotes are on the pages it names (.wiki/dream/proposals.md and
    .json) and carry out the links, in one commit. The step stays owed while a group of pages is
    unread; with none read, the last proposals stand."""
    run, progress = Path(run_dir), _progress(run_dir)
    across = progress["across"]
    answers = [jread(p, {}) for p in sorted(run.glob("across-*.json"))]
    if across["groups"] and not answers:
        across["ran"] = False
        _save(run_dir, progress)
        return "done"
    found, dropped = dr.check_proposals(W, answers)
    pages = dr.add_links(W, found["links"])
    paths = [dr.PROPOSALS_REL, dr.PROPOSALS_MD_REL, dr.STATE_REL, "log.md", *pages]
    _open("dream-across", paths)
    for name, text in pages.items():
        atomic_write_text(W / name, text, (W / name).stat().st_mode & 0o777)
    made = {"run_id": run.name, "made": now_iso(), "not_read": across["failed"]}
    jwrite(W / dr.PROPOSALS_REL, {**made, **found, "dropped": dropped})
    text = dr.render_proposals(run.name, found, dropped, across["failed"])
    atomic_write_text(W / dr.PROPOSALS_MD_REL, text, 0o644)
    state = dr.read_state(W)
    state.update(across_due=bool(across["failed"]), across={"at": now_iso(), "run_id": run.name})
    dr.write_state(W, state)
    counts = {k: len(v) for k, v in found.items()}
    counts["links_added"] = sum(ln["status"] == "added" for ln in found["links"])
    across.update(ran=True, dropped=len(dropped), pages_linked=sorted(pages), **counts)
    _log(
        run_dir,
        progress,
        f"- **Across the pages**: {counts['links_added']} link(s) added on {len(pages)} page(s); "
        f"proposed: {counts['contradictions']} contradiction(s), {counts['links']} link(s), "
        f"{counts['missing_pages']} missing page(s) ({dr.PROPOSALS_MD_REL}).",
    )
    _close(paths, f"dream: across the pages: {counts['links_added']} link(s) added")
    progress["done"] += 1
    _save(run_dir, progress)
    return "done"


def step_record(run_dir: str) -> str:
    """The end of a pass, in record.json: whether the run goes on to another (`more`), and when
    it does not though work is left, why. A pass that got nothing done ends the run: whatever
    stopped it would most likely stop the next one."""
    progress = _progress(run_dir)
    pages = [p for p in progress["pages"] if p not in progress["tried"]]
    files = {p.file for p in dr.parts_to_note(W) if p.id not in progress["noted"]}
    left = bool(pages or (files and progress["pages"]))
    why = ""
    if left and progress["failures"] >= dr.GIVE_UP:
        why = f"{dr.GIVE_UP} model steps failed in a row"
    elif left and not progress["done"]:
        why = "the last pass got nothing done"
    record = {"more": left and not why, "stopped": why, "pages_left": pages}
    jwrite(Path(run_dir) / "record.json", record)
    st.clear_work()
    return "done"


STEPS = {
    "dr_begin": step_begin,
    "dr_notes_next": step_notes_next,
    "dr_notes_take": step_notes_take,
    "dr_page_next": step_page_next,
    "dr_story_take": step_story_take,
    "dr_now_take": step_now_take,
    "dr_compare_take": step_compare_take,
    "dr_page_commit": step_page_commit,
    "dr_page_hold": step_page_hold,
    "dr_across_next": step_across_next,
    "dr_across_take": step_across_take,
    "dr_across_commit": step_across_commit,
    "dr_record": step_record,
}

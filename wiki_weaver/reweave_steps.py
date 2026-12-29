"""The steps of pipeline/reweave.dot: `python -m wiki_weaver.steps rw_<step>`, with the
corpus as the working directory. Each prints its routing token (wiki_weaver.steps.main).

    rw_begin -> [rw_plan_next -> plan (MODEL) -> rw_plan_take]* -> rw_plan_check
      -> [rw_item_next -> build | edit (MODEL) -> rw_check -> rw_commit | rw_hold]* -> rw_record

The work itself is wiki_weaver.reweave's; these steps journal it, commit it and route. A step
that stops the run (StepStop, a PlanError, or any other error) says why in the run dir's
stop.json (note_stop), which the CLI copies into result.json: the engine's logs do not leave
Resolve.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import sys
import time
from collections import Counter
from pathlib import Path

from . import checks as ck
from . import ledger as lg
from . import steps as st
from .lens import page_type_for
from .lib import atomic_write_text, wiki_work
from .reweave import (
    APPLIED,
    APPLIED_REL,
    ATTEMPTS,
    CURRENT,
    FAILED,
    LENS_APPLIED_REL,
    MAX_ITEMS_PER_RUN,
    NO_REVIEWED_PLAN,
    PENDING,
    PLAN_MD_REL,
    PLAN_REL,
    PLAN_VERSION,
    PLANNERS,
    RUNNABLE,
    UNDATED,
    Ctx,
    SourceDates,
    StepStop,
    _short,
    append_log,
    applied_lens,
    apply_create,
    apply_edits,
    breadth_finding,
    check_create,
    check_items,
    compile_patterns,
    coverage,
    current_corrections,
    detect_all,
    edit_hits,
    free_note_name,
    gate_lint,
    gather_material,
    index_entry,
    insert_index_line,
    items_left,
    jread,
    jwrite,
    load_plan,
    log_entry,
    months_not_cited,
    no_source_text,
    now_iso,
    plan_complete,
    plan_counts,
    plan_note_name,
    planner_named,
    read_edits,
    read_state,
    record_plan,
    render_create_item,
    render_edit_item,
    render_plan_input,
    render_plan_md,
    save_plan,
    sha256_text,
    skipped_line,
    source_text_counts,
    split_keeps,
    stale_message,
    stale_reasons,
    take_items,
    take_stray,
    today,
    unaddressed_findings,
    unaddressed_lines,
    verify,
    write_state,
)
from .sources import read_text, split_frontmatter

W = Path(".")
STOP = "stop.json"  # in the run dir: the step that stopped the run, and why


def note_stop(args: tuple, step: str, reason: str) -> None:
    """Record in the run dir why ``step`` stopped the run, for result.json's errored[]. A
    step's first argument is the run dir (else RUN_DIR)."""
    run_dir = args[0] if args and args[0] else os.environ.get("RUN_DIR", "")
    if run_dir and Path(run_dir).is_dir():
        with contextlib.suppress(OSError):
            jwrite(Path(run_dir) / STOP, {"step": step, "reason": reason[:2000]})


def _opts(run_dir: str) -> dict:
    return jread(Path(run_dir) / "options.json", {}) or {}


def _cur() -> dict:
    return jread(wiki_work(W) / CURRENT, {}) or {}


def _save_cur(cur: dict) -> None:
    jwrite(wiki_work(W) / CURRENT, cur)


def _find(plan: dict, item_id: str) -> dict:
    return next(i for i in plan["items"] if i["id"] == item_id)


def _plan() -> dict:
    """The pending plan, which the step needs (a PlanError stops the run)."""
    plan = load_plan(W)
    if plan is None:
        raise StepStop(f"{PLAN_REL} is missing")
    return plan


def _row(run_dir: str, row: dict) -> None:
    st.jappend(Path(run_dir) / "changes.jsonl", row)


def step_begin(run_dir: str, dry_run: str, sources: str, previous_lens: str, yes: str = "0") -> str:
    """Decide what this run does: `apply` (the pending plan, as reviewed), `planned` (a dry
    run with a plan pending: plan.md is refreshed), `plan` (no plan pending: a dry run, or a
    run told with --yes to plan and apply in one go), or `nothing`. A plan.json that does not
    load or is stale, or a run that would apply a plan nobody reviewed, stops the run (the
    CLI refuses these before the engine starts; this holds when the graph runs without it).
    It opens every pass of a run (cli._reweave_locked): one after the first finds the plan
    pending, so it applies, and `tried_before` counts the items earlier passes tried."""
    run = Path(run_dir)
    prev = None
    if previous_lens and previous_lens != "-":
        prev = read_text(Path(previous_lens))
    opts = {
        "dry_run": dry_run == "1",
        "sources": sources == "1",
        "previous_lens": prev,
        "yes": yes == "1",
        "tried_before": len((jread(run / "items.json", {}) or {}).get("attempted") or []),
    }
    jwrite(run / "options.json", opts)
    opts["mode"] = _begin(run, opts)
    jwrite(run / "options.json", opts)
    return opts["mode"]


def _begin(run: Path, opts: dict) -> str:
    plan = load_plan(W)  # a PlanError stops the run
    if plan is not None:
        stale = stale_reasons(W, plan)
        if stale:
            raise StepStop(stale_message(plan, stale))
        if opts["dry_run"]:
            note = "Pending: made for the lens and corrections as they are now."
            st.journal_open("reweave-plan", None, None, [PLAN_MD_REL])
            atomic_write_text(W / PLAN_MD_REL, render_plan_md(plan, note), 0o644)
            st.commit_paths([PLAN_MD_REL], "reweave: plan status")
            st.journal_committed()
            st.clear_work()
            return "planned"
        _revive_duplicates(plan)
        return "apply"
    if not detect_all(W, opts["previous_lens"]):
        return "nothing"
    if not opts["dry_run"] and not opts["yes"]:
        raise StepStop(NO_REVIEWED_PLAN)
    # planning leaves scratch in .wiki/work/; a journal lets a dead run's be cleared
    st.journal_open("reweave-plan", None, None, [PLAN_REL, PLAN_MD_REL])
    jwrite(run / "planning.json", {"done": [], "items": [], "no_change": [], "retries": {}})
    return "plan"


def _revive_duplicates(plan: dict) -> None:
    """Dropped near-duplicates the owner marked `duplicate_ok` go back into the plan."""
    back = [d for d in plan.get("dropped", []) if (d.get("item") or {}).get("duplicate_ok")]
    if not back:
        return
    ctx = Ctx.load(W)
    n = sum(1 for i in plan["items"] if i["kind"] == "create")
    for d in back:
        item = dict(d["item"])
        if check_create(item, ctx) is None:
            n += 1
            item.update(id=f"c{n}", status=PENDING, attempts=0)
            plan["items"].insert(n - 1, item)
            plan["dropped"].remove(d)
    st.journal_open("reweave-plan", None, None, [PLAN_REL])
    save_plan(W, plan)
    st.commit_paths([PLAN_REL], "reweave: keep items marked duplicate_ok")
    st.journal_committed()
    st.clear_work()


def step_plan_next(run_dir: str) -> str:
    """Hand the next planner with triggers to the plan model (.wiki/work/plan_input.md), or
    `done` when every planner has planned."""
    run = Path(run_dir)
    planning = jread(run / "planning.json", {})
    trig = detect_all(W, _opts(run_dir).get("previous_lens"))
    for p in PLANNERS:
        mine = [t for t in trig if t.planner == p.name]
        if p.name in planning["done"] or not any(not t.removed for t in mine):
            continue
        work = wiki_work(W)
        work.mkdir(parents=True, exist_ok=True)
        (work / "plan_items.json").unlink(missing_ok=True)
        (work / "plan_input.md").write_text(
            render_plan_input(p, mine, Ctx.load(W)), encoding="utf-8"
        )
        planning["current"] = p.name
        jwrite(run / "planning.json", planning)
        print(
            f"reweave: planning with the {p.name} planner ({len(mine)} trigger(s))", file=sys.stderr
        )
        return "plan"
    return "done"


def step_plan_take(run_dir: str) -> str:
    """Take the plan model's plan_items.json for the planner in flight: `next`, or `retry`
    (once, with what was wrong) when it is missing or not the plan's form; a second unusable
    answer stops the run."""
    run = Path(run_dir)
    planning = jread(run / "planning.json", {})
    p = planner_named(planning["current"])
    raw = jread(wiki_work(W) / "plan_items.json", None)
    items, no_change, problem = take_items(raw, p) if raw is not None else ([], [], None)
    if raw is None:
        problem = ".wiki/work/plan_items.json is missing or not valid JSON"
    stray = st.changed_paths()
    if stray:
        st.journal_update(paths=stray)
        st._revert_writes(set(stray))
        print(f"reweave: the plan step changed files itself (reverted): {stray}", file=sys.stderr)
    if problem:
        tries = planning["retries"].get(p.name, 0)
        if tries >= 1:
            raise StepStop(f"the {p.name} planner gave no usable plan twice: {problem}")
        planning["retries"][p.name] = tries + 1
        jwrite(run / "planning.json", planning)
        with (wiki_work(W) / "plan_input.md").open("a", encoding="utf-8") as f:
            f.write(f"\n\n# Your previous answer was not usable\n\n{problem}. Write it again.\n")
        return "retry"
    planning["items"] += items
    planning["no_change"] += no_change
    planning["done"].append(p.name)
    planning.pop("current", None)
    jwrite(run / "planning.json", planning)
    return "next"


def step_plan_check(run_dir: str) -> str:
    """Check every proposed item, write .wiki/reweave/plan.json and plan.md and commit them.
    The plan keeps the lint findings the wiki has now (`lint_baseline`): the run that
    completes it is held to those, however many runs that takes. `planned` on a dry run;
    else `apply`, or `record` when there is nothing to run."""
    run = Path(run_dir)
    opts = _opts(run_dir)
    planning = jread(run / "planning.json", {})
    ctx = Ctx.load(W)
    trig = detect_all(W, opts.get("previous_lens"))
    items, dropped = check_items(planning["items"], trig, ctx)
    no_change = planning["no_change"] + [
        {
            "planner": d["item"].get("planner"),
            "trigger": d["item"].get("trigger"),
            "what": _short(str(d["item"].get("instruction") or ""), 160),
            "why": d["reason"],
        }
        for d in dropped
        if d.get("no_change")
    ]
    dropped = [d for d in dropped if not d.get("no_change")]
    ran = set(planning["done"])
    old = opts.get("previous_lens")
    if old is None:
        old = applied_lens(W)
    plan = {
        "version": PLAN_VERSION,
        "plan_id": run.name,
        "made": now_iso(),
        "lens_sha256": sha256_text(ctx.lens),
        "lens_text": ctx.lens,
        "baseline_lens_sha256": sha256_text(old) if old is not None else None,
        "corrections": current_corrections(W),
        "triggers": [
            {**c, "body": t.body}
            for c, t in zip(coverage(trig, items, no_change, ran), trig, strict=True)
        ],
        "items": items,
        "dropped": dropped,
        "no_change": no_change,
        "generated": {},
        "notes": [],
        "lint_baseline": gate_lint(W),
    }
    note = "Planned; nothing applied yet."
    creates = [i["id"] for i in items if i["kind"] == "create"]
    have, known = source_text_counts(W)
    if creates and not have:
        note += (
            f" This job carries no source text ({no_source_text(have, known)}): the create "
            f"items ({', '.join(creates)}) are refused when the plan is applied."
        )
    st.journal_open("reweave-plan", None, None, [PLAN_REL, PLAN_MD_REL])
    save_plan(W, plan)
    atomic_write_text(W / PLAN_MD_REL, render_plan_md(plan, note), 0o644)
    st.commit_paths([PLAN_REL, PLAN_MD_REL], f"reweave: plan {plan['plan_id']}")
    st.journal_committed()
    st.clear_work()
    shutil.copy2(W / PLAN_MD_REL, run / "plan.md")
    c = plan_counts(plan)
    print(f"reweave: plan: {c['items']} items, {c['dropped']} dropped", file=sys.stderr)
    if opts.get("dry_run"):
        return "planned"
    return "apply" if any(i["status"] in RUNNABLE for i in items) else "record"


def step_item_next(run_dir: str, cap: str = "") -> str:
    """Open the next item this run has not tried (creates first): journal its paths, copy its
    pages to .wiki/work/before/, gather its material and write .wiki/work/item.md. `create`
    or `edit` for the model, `direct` when no model call is needed (a history note only, or
    nothing left to change), `done` when none is left or this pass has tried ``cap`` of them
    (MAX_ITEMS_PER_RUN when the graph runs without the CLI). A create in a job without
    source text is refused (failed) on the spot: its quotes could not be checked."""
    run = Path(run_dir)
    plan = _plan()
    log = jread(run / "items.json", {"attempted": []})
    stop_at = _opts(run_dir).get("tried_before", 0) + int(cap or MAX_ITEMS_PER_RUN)
    while True:
        todo = items_left(plan, log["attempted"])
        if not todo or len(log["attempted"]) >= stop_at:
            return "done"
        item = todo[0]
        log["attempted"].append(item["id"])
        jwrite(run / "items.json", log)
        if item["kind"] == "create":
            have, known = source_text_counts(W)
            if not have:
                _refuse(run_dir, plan, item, no_source_text(have, known))
                continue
        return _open_item(run_dir, plan, item)


def _refuse(run_dir: str, plan: dict, item: dict, reason: str) -> None:
    """Mark ``item`` failed for ``reason`` before any model call; the other items go on."""
    item.update(status=FAILED, reason=reason, findings=[reason], failed_run=Path(run_dir).name)
    st.clear_work()
    st.journal_open("reweave", None, None, [PLAN_REL])
    save_plan(W, plan)
    st.commit_paths([PLAN_REL], f"reweave: {item['id']} refused: no source text")
    st.journal_committed()
    st.clear_work()
    _row(
        run_dir,
        {
            "source": item["id"],
            "status": "failed",
            "reason": reason,
            "failure_kind": lg.KIND_CHECKS,
            "errors": [reason],
            "kind": item["kind"],
            "trigger": item["trigger"],
            "pages_touched": [],
            "model_calls": 0,
            "attempts": 0,
            "wall_seconds": 0.0,
        },
    )
    print(f"reweave: {item['id']}: refused: {reason}", file=sys.stderr)


def _open_item(run_dir: str, plan: dict, item: dict) -> str:
    st.clear_work()
    work = wiki_work(W)
    ctx = Ctx.load(W)
    opts = _opts(run_dir)
    cur = {
        "id": item["id"],
        "kind": item["kind"],
        "attempts": 0,
        "model_calls": 0,
        "t0": time.time(),
        "stage": "model",
    }
    if item["kind"] == "create":
        paths = [f"{item['slug']}.md", "index.md", "log.md", PLAN_REL]
        # the journal first: scratch no journal names would stop the next run's recovery
        st.journal_open("reweave", None, None, paths)
        (work / "before").mkdir(parents=True, exist_ok=True)
        rxs = compile_patterns(item["patterns"])
        mat = gather_material(W, rxs, bool(opts.get("sources")))
        (work / "material.txt").write_text(mat.text, encoding="utf-8")
        (work / "sid-map.tsv").write_text(
            "".join(f"s{k}\t{v}\n" for k, v in sorted(lg.known_sources(W).items())),
            encoding="utf-8",
        )
        (work / "item.md").write_text(
            render_create_item(W, plan, item, ctx, mat, opts), encoding="utf-8"
        )
        # the breadth check weighs the page's citations against these
        cur.update(paths=paths, model_calls=1, material_cited=mat.cited)
        _save_cur(cur)
        span = [m for m in mat.months if m != UNDATED]
        print(
            f"reweave: {item['id']}: create {item['slug']}.md ({mat.lines} material lines"
            + (f", {span[0]} to {span[-1]}" if span else "")
            + (", cut" if mat.cut else "")
            + ")",
            file=sys.stderr,
        )
        return "create"
    pages = list(item.get("part_pages") or [])
    note = free_note_name(W, plan_note_name(plan, item))  # never a correction already there
    paths = [*pages, "log.md", PLAN_REL, APPLIED_REL, f"lens/corrections/{note}"]
    st.journal_open("reweave", None, None, paths)
    (work / "before").mkdir(parents=True, exist_ok=True)
    for p in pages:
        if (W / p).is_file() and not (W / p).is_symlink():
            shutil.copy2(W / p, work / "before" / p)
    hits = edit_hits(W, compile_patterns(item["patterns"]), ctx, pages) if pages else {}
    cur.update(paths=paths, note=note)
    if not hits:
        cur.update(stage="direct", result={"pages": [], "applied": 0, "rejected": 0})
        _save_cur(cur)
        return "direct"
    (work / "item.md").write_text(render_edit_item(plan, item, hits), encoding="utf-8")
    cur.update(model_calls=1)
    _save_cur(cur)
    print(f"reweave: {item['id']}: edit {len(hits)} pages", file=sys.stderr)
    return "edit"


def step_check(run_dir: str) -> str:
    """Apply the model's output and verify the item: `pass`, or the findings and `rebuild` /
    `reedit` for one more attempt, or `hold` after the second. A failed attempt's writes go
    back to HEAD before anything else happens. Some findings go back once and after that are
    only reported (log.md, plan.md): a replacement the guards skip, a matching line the
    editor neither replaced nor kept, and a new page that cites nothing from months holding a
    large share of its material."""
    cur = _cur()
    plan = _plan()
    item = _find(plan, cur["id"])
    cur["attempts"] += 1
    cur["stage"] = "checks"
    first = cur["attempts"] < ATTEMPTS
    owned = set(cur["paths"])
    findings = take_stray(W, item)
    ctx = Ctx.load(W)
    known = lg.known_sources(W)
    written: list[str] = []
    result: dict = {}
    soft: list[str] = []  # back once, then reported
    if item["kind"] == "create":
        problems, written = apply_create(W, item, known)
        findings += problems
        if written:
            text = read_text(W / written[0])
            cites = ck.CITE_RE.findall(text)
            fm = split_frontmatter(text)[0] or {}
            result = {
                "pages": written,
                "citations": len(cites),
                "sources": len(fm.get("sources") or []),
                "chars": len(text),
            }
            weights = cur.get("material_cited") or {}
            gaps = months_not_cited(text, weights, SourceDates(W, known))
            if gaps:
                result["months_not_cited"] = gaps
                soft.append(breadth_finding(written[0], gaps, weights))
    else:
        entries, problem = read_edits(W)
        if problem:
            findings.append(problem)
        else:
            edits, keeps = split_keeps(entries or [])
            applied, rejected, written = apply_edits(W, item, edits, known)
            left, kept = unaddressed_lines(W, item, keeps)
            result = {
                "pages": written,
                "applied": len(applied),
                "rejected": len(rejected),
                "rejected_edits": rejected[:50],
                "kept": kept,
                "unaddressed": len(left),
                "unaddressed_lines": [f"{p} L{i}" for p, i, _ in left[:20]],
            }
            real = [r for r in rejected if r["reason"] != "no change"]
            if real and not applied:
                why = "; ".join(f"{r['page']}: {r['reason']}" for r in real[:5])
                findings.append(
                    "edit: no replacement could be applied" + ("" if first else f": {why}")
                )
            soft += [
                f"edit: skipped by the guards; fix it or leave it out: {skipped_line(r)}"
                for r in real
            ]
            soft += unaddressed_findings(left)
    if written and not findings:
        findings += verify(W, item, written, ctx)
    if first:
        findings += soft
    if not findings:
        cur["result"] = result
        _save_cur(cur)
        return "pass"
    st._revert_writes(owned)
    with (wiki_work(W) / "findings.md").open("a", encoding="utf-8") as f:
        f.write(
            f"\n## Findings after attempt {cur['attempts']}\n"
            + "".join(f"- {x}\n" for x in findings)
        )
    cur["findings"] = findings
    if cur["attempts"] < ATTEMPTS:
        cur["model_calls"] += 1
        _save_cur(cur)
        return "rebuild" if item["kind"] == "create" else "reedit"
    _save_cur(cur)
    return "hold"


def step_commit(run_dir: str) -> str:
    """The item passed: its page(s), the index line of a new page, the history note of a
    lens edit that matched history/, the log entry and the plan, in one commit."""
    run = Path(run_dir)
    cur = _cur()
    plan = _plan()
    item = _find(plan, cur["id"])
    res = dict(cur.get("result") or {})
    pages = list(res.get("pages") or [])
    paths = [*pages, "log.md", PLAN_REL]
    ctx = Ctx.load(W)
    if item["kind"] == "create":
        paths.append("index.md")
    note = None
    base = item.get("base") or item["id"]
    if (
        item["kind"] == "edit"
        and item.get("history_note")
        and item.get("history_hits")
        and item.get("planner") == "lens"
        and not any(i.get("note_for") == base for i in plan.get("notes", []))
    ):
        note = cur.get("note") or free_note_name(W, plan_note_name(plan, item))
        if (W / "lens" / "corrections" / note).exists():
            raise StepStop(f"lens/corrections/{note} exists: a history note never replaces it")
        paths += [f"lens/corrections/{note}", APPLIED_REL]
    st.journal_update(paths=paths)
    if item["kind"] == "create":
        name = pages[0]
        line = wiki_work(W) / "index_line.txt"
        summary = line.read_text(encoding="utf-8") if line.is_file() else ""
        idx = W / "index.md"
        entry = index_entry(W, name, read_text(W / name), summary)
        group = page_type_for(ctx.types, item["type"]).name.capitalize()
        text = insert_index_line(
            read_text(idx) if idx.exists() else "", entry, item["type_key"], ctx, group
        )
        atomic_write_text(idx, text if text.endswith("\n") else text + "\n", 0o644)
    if note:
        body = item["history_note"].strip()
        body += (
            f"\n\nWritten by `wiki-weaver reweave` ({plan['plan_id']}, item {base}) on {today()}. "
            "History volumes are never edited; this note stands for them.\n"
        )
        path = W / "lens" / "corrections" / note
        atomic_write_text(path, body, 0o644)
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        plan.setdefault("generated", {})[note] = sha
        plan.setdefault("notes", []).append({"note_for": base, "file": note})
        state = read_state(W)
        state.setdefault("corrections", {})[note] = sha
        write_state(W, state)
        res["note"] = note
    items_log = jread(run / "items.json", {"attempted": []})
    entry_text = log_entry(plan, item, res)
    if not items_log.get("logged"):
        entry_text = (
            f"## {today()} \u00b7 {run.name}\n\n**Reweave**: bringing the wiki in line with its "
            f"lens and standing corrections (plan {plan['plan_id']}, {PLAN_MD_REL}).\n\n"
            + entry_text
        )
        items_log["logged"] = True
        jwrite(run / "items.json", items_log)
    append_log(W, entry_text)
    summary = (
        f"created {pages[0]} ({res.get('citations', 0)} citations, {res.get('sources', 0)} sources)"
        if item["kind"] == "create"
        else f"{res.get('applied', 0)} replacement(s) on {len(pages)} page(s)"
        + (f", {res['kept']} line(s) kept" if res.get("kept") else "")
        + (f", {res['rejected']} skipped by the guards" if res.get("rejected") else "")
        + (f", {res['unaddressed']} left with no decision" if res.get("unaddressed") else "")
        + (f"; history note {note}" if note else "")
    )
    item.update(status=APPLIED, attempts=item.get("attempts", 0) + cur["attempts"], run_id=run.name)
    item["result"] = {**{k: v for k, v in res.items() if k != "rejected_edits"}, "summary": summary}
    if res.get("rejected_edits"):
        item["result"]["skipped"] = res["rejected_edits"][:20]
    item.pop("findings", None)
    save_plan(W, plan)
    st.commit_paths(paths, f"reweave: {item['id']} {summary}"[:200])
    st.journal_committed()
    _row(
        run_dir,
        {
            "source": item["id"],
            "status": "converged",
            "reason": "",
            "failure_kind": "",
            "kind": item["kind"],
            "trigger": item["trigger"],
            "pages_touched": pages,
            "model_calls": cur.get("model_calls", 0),
            "attempts": cur["attempts"],
            "edits_applied": res.get("applied"),
            "edits_rejected": res.get("rejected"),
            "lines_kept": res.get("kept"),
            "lines_undecided": res.get("unaddressed"),
            "months_not_cited": res.get("months_not_cited"),
            "history_note": note,
            "wall_seconds": round(time.time() - cur.get("t0", time.time()), 1),
        },
    )
    st.clear_work()
    print(f"reweave: {item['id']}: {summary}", file=sys.stderr)
    return "next"


def step_hold(run_dir: str) -> str:
    """The item failed twice, or its model step failed: its writes go back to HEAD, and
    plan.json marks it `failed` with the findings. The other items go on."""
    cur = _cur()
    plan = _plan()
    item = _find(plan, cur["id"])
    if cur.get("stage") == "checks" and cur.get("findings"):
        f = cur["findings"]
        kind = lg.KIND_CHECKS
        reason = f"checks failed twice: {'; '.join(f[:3])}" + (
            f" (+{len(f) - 3} more)" if len(f) > 3 else ""
        )
    else:
        node = "build" if item["kind"] == "create" else "edit"
        kind, reason = model_failure(Path(run_dir), node)
        f = [reason]
    left = set(st.changed_paths()) | set(cur.get("paths") or [])
    st.journal_update(paths=[*left, PLAN_REL])
    reverted, _ = st._revert_writes(left - {PLAN_REL})
    item.update(status=FAILED, reason=reason, findings=f[:50], failed_run=Path(run_dir).name)
    item["attempts"] = item.get("attempts", 0) + cur.get("attempts", 0)
    save_plan(W, plan)
    st.commit_paths([PLAN_REL], f"reweave: {item['id']} held ({kind})")
    st.journal_committed()
    _row(
        run_dir,
        {
            "source": item["id"],
            "status": "failed",
            "reason": reason,
            "failure_kind": kind,
            "errors": f[:50],
            "kind": item["kind"],
            "trigger": item["trigger"],
            "pages_touched": [],
            "model_calls": cur.get("model_calls", 0),
            "attempts": cur.get("attempts", 0),
            "wall_seconds": round(time.time() - cur.get("t0", time.time()), 1),
        },
    )
    st.clear_work()
    print(f"reweave: {item['id']}: held: {reason} (reverted {reverted})", file=sys.stderr)
    return "next"


def model_failure(run_dir: Path, node: str) -> tuple[str, str]:
    """(failure_kind, reason) from the newest status.json the engine wrote for ``node``
    (a loop restart puts later ones under iteration_<n>/)."""
    found = sorted(
        (Path(run_dir) / "engine").rglob(f"{node}/status.json"), key=lambda p: p.stat().st_mtime
    )
    if not found:
        return lg.KIND_MODEL_STEP, f"{node}: model step failed"
    return st.model_failure_from(found[-1], node)


def step_record(run_dir: str) -> str:
    """After a pass's items: lint against the plan's baseline (plan.json `lint_baseline`, taken
    when the plan was made, never this run's start, so a re-run cannot launder what an
    earlier run of the plan left). With no new lint error and every item applied or skipped,
    the plan's lens and corrections are recorded as applied and plan.json goes; otherwise
    plan.md shows what is left, and the baseline holds."""
    run = Path(run_dir)
    plan = load_plan(W)
    if plan is None:
        rec = {"lint_before": 0, "lint_after": 0, "lint_new": [], "baseline_advanced": False}
        jwrite(run / "record.json", rec)
        return "done"
    before = plan["lint_baseline"]
    after = gate_lint(W)
    new = sorted((Counter(after) - Counter(before)).elements())
    complete = plan_complete(plan)
    rec = {
        "lint_before": len(before),
        "lint_after": len(after),
        "lint_new": new[:50],
        "lint_new_count": len(new),
        "baseline_advanced": False,
        "plan_id": plan["plan_id"],
        "complete": complete,
        "counts": plan_counts(plan),
    }
    items_log = jread(run / "items.json", {})
    if complete and not new:
        paths = [APPLIED_REL, PLAN_REL, PLAN_MD_REL, LENS_APPLIED_REL]
        if items_log.get("logged"):
            paths.append("log.md")
        st.journal_open("reweave-record", None, None, paths)
        record_plan(W, plan, run.name)
        if items_log.get("logged"):
            append_log(
                W,
                f"- **Baseline:** the wiki is in line with lens.md (sha256 "
                f"{plan['lens_sha256'][:12]}) and its standing corrections.",
            )
        st.commit_paths(paths, f"reweave: applied plan {plan['plan_id']}")
        st.journal_committed()
        st.clear_work()
        rec["baseline_advanced"] = True
    else:
        why = (
            f"{len(new)} new lint error(s) since the plan was made ({_short(new[0], 200)}): the "
            "baseline holds until they are fixed; a re-run compares against the same findings."
            if new
            else "Items are left: once this run has ended, run again for the failed and pending ones."
        )
        st.journal_open("reweave-record", None, None, [PLAN_MD_REL])
        atomic_write_text(W / PLAN_MD_REL, render_plan_md(plan, why), 0o644)
        st.commit_paths([PLAN_MD_REL], "reweave: plan status")
        st.journal_committed()
        st.clear_work()
    jwrite(run / "record.json", rec)
    shutil.copy2(W / PLAN_MD_REL, run / "plan.md")
    return "done"


STEPS = {
    "rw_begin": step_begin,
    "rw_plan_next": step_plan_next,
    "rw_plan_take": step_plan_take,
    "rw_plan_check": step_plan_check,
    "rw_item_next": step_item_next,
    "rw_check": step_check,
    "rw_commit": step_commit,
    "rw_hold": step_hold,
    "rw_record": step_record,
}

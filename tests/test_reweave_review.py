"""The code review of `wiki-weaver reweave` (assessment/reweave-acceptance/CODE-REVIEW.md, 2026-12-10):
one test or more per Critical and Important finding. Run-level findings go end to end through the
CLI, with the fake engine (tests/graphwalk.py) and fake models (tests/fake_models.py) over the
tests/rwfix.py wiki; the rest call the function that holds the rule."""

from __future__ import annotations

import ast
import json
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from rwfix import (
    KETTLE,
    LENS,
    LENS_NEW,
    ORCHARD,
    Q_SURVEY,
    TEAM_NEW,
    fake_engine,
    git,
    make_wiki,
    ww,
)

from wiki_weaver import cli
from wiki_weaver import result as rs
from wiki_weaver import reweave as rw

ORCHARD_PAGE = "source-2031-03-02-orchard-sync.md"
KETTLE_PAGE = "source-2031-03-04-kettle-planning.md"


@pytest.fixture
def w(tmp_path: Path) -> Path:
    return make_wiki(tmp_path)


def run(w: Path, *args: str, mode: str = "", env: dict | None = None) -> tuple[int, dict, str]:
    r = ww("reweave", "--wiki", str(w), *args, env={**fake_engine(w.parent, mode), **(env or {})})
    last = w / rw.LAST_REL
    data = json.loads(last.read_text()) if last.exists() else {}
    return r.returncode, data, r.stdout + r.stderr


def planned(w: Path) -> None:
    """The baseline, the new lens, and a plan made by a dry run for review."""
    assert run(w, "--mark-applied")[0] == 0
    (w / "lens.md").write_text(LENS_NEW)
    code, data, out = run(w, "--dry-run")
    assert code == 0 and data["verdict"] == "planned", out


def plan_of(w: Path) -> dict:
    """The pending plan; a test that reads it expects one."""
    plan = rw.load_plan(w)
    assert plan is not None
    return plan


def clean(w: Path) -> bool:
    return not git(w, "status", "--porcelain").strip() and not (w / ".wiki" / "work").exists()


def commit(w: Path, message: str) -> None:
    git(w, "add", "-A")
    git(w, "commit", "-qm", message)


def drop_sources(w: Path, *names: str) -> None:
    """Take source text out of the job (all of it when no name is given) and commit that."""
    for n in names or [p.name for p in (w / "_sources").iterdir()]:
        (w / "_sources" / n).unlink()
    commit(w, "a job without that source text")


# ---------------------------------------------------------------- C1: the review gate


def test_c1_a_broken_plan_json_stops_the_run_and_keeps_the_review(w: Path):
    """The owner skipped c1, then left a trailing comma in plan.json: the run planned afresh
    and created the skipped page. Now it stops and names the file; nothing is replaced."""
    planned(w)
    plan = json.loads((w / rw.PLAN_REL).read_text())
    plan["items"][0].update(status="skipped", reason="not now")
    broken = json.dumps(plan, indent=2)[:-2] + ",\n}\n"
    (w / rw.PLAN_REL).write_text(broken)
    code, data, out = run(w)
    assert code == 2, out
    (e,) = data["errored"]
    assert e["kind"] == "usage" and rw.PLAN_REL in e["reason"] and "--replan" in e["reason"]
    assert data["outcome"] == "errored" and data["reason"] == e["reason"]
    assert data["model_calls"] == 0 and not (w / "pia-lund.md").exists()
    assert (w / rw.PLAN_REL).read_text() == broken


def test_c1_a_stale_plan_stops_a_run_that_would_apply_it(w: Path):
    """A correction added between the dry run and the apply used to make the run plan again
    and apply the new plan unreviewed."""
    planned(w)
    first = plan_of(w)["plan_id"]
    (w / "lens" / "corrections" / "silence.md").write_text(
        "What's wrong: someone did not reply.\nFix: remove it.\nWhy: silence says nothing.\n"
    )
    code, data, out = run(w)
    assert code == 2 and "--replan" in data["errored"][0]["reason"], out
    assert plan_of(w)["plan_id"] == first and data["model_calls"] == 0
    assert not (w / "pia-lund.md").exists()
    code, data, out = run(w, "--dry-run", "--replan")  # plan again, for review
    assert code == 0 and plan_of(w)["plan_id"] != first, out


def test_c1_a_run_applies_only_a_reviewed_plan(w: Path):
    """Plan and apply in one run was the default: a model-written plan applied unread."""
    assert run(w, "--mark-applied")[0] == 0
    (w / "lens.md").write_text(LENS_NEW)
    code, data, out = run(w)
    assert code == 2 and "--dry-run" in data["errored"][0]["reason"], out
    assert data["model_calls"] == 0 and not (w / rw.PLAN_REL).exists()
    assert run(w, "--replan")[0] == 2  # --replan needs --dry-run (or --yes)
    code, data, out = run(w, "--yes")  # plan and apply in one run, on purpose
    assert code == 0 and data["outcome"] == "applied", out
    assert data["model_calls_by_node"]["plan"] == 1


def test_c1_skipped_stays_skipped_and_an_unknown_status_stops(w: Path):
    planned(w)
    plan = plan_of(w)
    plan["items"][0].update(status="skip", reason="a typo for skipped")
    rw.save_plan(w, plan)
    code, data, out = run(w)
    assert code == 2 and "status 'skip'" in data["errored"][0]["reason"], out
    plan["items"][0]["status"] = "skipped"
    rw.save_plan(w, plan)
    code, data, out = run(w)
    assert code == 0 and data["outcome"] == "applied" and data["baseline_advanced"] is True, out
    assert not (w / "pia-lund.md").exists()
    assert "| c1 | create | skipped |" in (w / rw.PLAN_MD_REL).read_text()


# ---------------------------------------------------------------- I6: plan paths


@pytest.mark.parametrize(
    "field,how",
    [("slug", "up"), ("slug", "absolute"), ("part_pages", "up"), ("part_pages", "absolute")],
)
def test_i6_a_plan_path_outside_the_wiki_is_refused(w: Path, field: str, how: str):
    """A hand-edited slug of ../escaped wrote outside the wiki and bricked recovery. An
    absolute path is refused the same way."""
    planned(w)
    target = "../escaped" if how == "up" else str(w.parent / "escaped")
    plan = plan_of(w)
    item = next(i for i in plan["items"] if (field == "slug") == (i["kind"] == "create"))
    item[field] = target if field == "slug" else [f"{target}.md"]
    rw.save_plan(w, plan)
    code, data, out = run(w)
    assert code == 2 and field in data["errored"][0]["reason"], out
    assert not (w.parent / "escaped.md").exists() and not (w / ".wiki" / "work").exists()
    # the run left nothing of its own; the hand edit stays uncommitted, as a refused run
    # commits nothing (M9)
    assert git(w, "status", "--porcelain") == f" M {rw.PLAN_REL}\n"
    assert run(w, "--dry-run", "--replan")[0] == 0  # nothing is bricked
    code, data, out = run(w)
    assert code == 0 and data["outcome"] == "applied", out


@pytest.mark.parametrize("field", ["slug", "part_pages"])
def test_i6_a_plan_page_that_is_a_symbolic_link_is_refused(w: Path, field: str):
    """A page name at the wiki root that links to a file outside the wiki."""
    planned(w)
    outside = w.parent / "outside.md"
    outside.write_text("not the wiki's\n")
    (w / "linked.md").symlink_to(outside)
    plan = plan_of(w)
    item = next(i for i in plan["items"] if (field == "slug") == (i["kind"] == "create"))
    item[field] = "linked" if field == "slug" else [*item["part_pages"], "linked.md"]
    rw.save_plan(w, plan)
    code, data, out = run(w)
    assert code == 2 and "symbolic link" in data["errored"][0]["reason"], out
    assert field in data["errored"][0]["reason"], out
    assert outside.read_text() == "not the wiki's\n"
    assert data["model_calls"] == 0 and not (w / ".wiki" / "work").exists()


def test_i6_plan_check_on_load_names_each_problem(w: Path, monkeypatch):
    monkeypatch.chdir(w)
    (w / rw.PLAN_REL).parent.mkdir(parents=True, exist_ok=True)
    (w / rw.PLAN_REL).write_text('{"items": [],}')
    with pytest.raises(rw.PlanError, match="does not parse"):
        rw.load_plan(w)
    plan = {
        "version": 1,
        "plan_id": "reweave-x",
        "made": "2031-03-06 00:00",
        "lens_sha256": rw.sha256_text(LENS_NEW),
        "lens_text": LENS_NEW,
        "corrections": {},
        "items": [
            {"id": "c1", "kind": "create", "status": "pending", "planner": "lens",
             "trigger": "lens.md", "slug": "pia-lund", "title": "Pia [Lund]", "type": "people",
             "type_key": "person", "fm_type": "person", "because": TEAM_NEW,
             "patterns": ["Lund"]},
            {"id": "e1", "base": "../e1", "kind": "edit", "status": "pending",
             "planner": "corrections", "trigger": "../../etc/passwd", "instruction": "x",
             "patterns": ["("], "part_pages": ["history/x.md"]},
        ],
    }  # fmt: skip
    rw.save_plan(w, plan)
    with pytest.raises(rw.PlanError) as e:
        rw.load_plan(w)
    msg = str(e.value)
    for want in (
        "made",
        "title",
        "base",
        "trigger",
        "does not compile",
        "part_pages",
        "lint baseline",
    ):
        assert want in msg, (want, msg)


# ---------------------------------------------------------------- C2: no source text


def test_c2_without_sources_a_new_page_is_refused_and_edits_go_on(w: Path):
    """Without _sources/ any quote standing on the wiki passed as verified on a new page."""
    shutil.rmtree(w / "_sources")
    git(w, "add", "-A")
    git(w, "commit", "-qm", "a job without _sources/")
    planned(w)
    code, data, out = run(w)
    assert code == rs.EXIT_PARTIAL and data["outcome"] == "partial", out
    (failed,) = data["failed"]
    assert failed["source"] == "c1" and "_sources/" in failed["reason"]
    assert not (w / "pia-lund.md").exists() and data["model_calls_by_node"]["build"] == 0
    assert data["pages_edited"] == [ORCHARD_PAGE, KETTLE_PAGE]
    assert data["baseline_advanced"] is False and rw.applied_lens(w) == LENS


def test_c2_a_new_page_quote_must_be_in_source_text(w: Path, monkeypatch):
    """The relaxed rule is gone: a quote copied from the wiki is checked like any other."""
    monkeypatch.chdir(w)
    from wiki_weaver import checks as ck

    text = '---\ntitle: T\ntype: person\nsources:\n  - a.md\nlast_updated: 2031-01-01\n---\n- x [s1: "five words copied from wiki"]\n'
    assert "not verifiable" in ck.check_citations("p.md", text, {}, None, {1: "a.md"})[0]
    assert not hasattr(rw, "verified_quotes")


def test_c2_the_lint_gate_holds_until_the_errors_are_fixed(w: Path):
    """The lint baseline was taken at each run's start, so a plain re-run recorded the
    baseline over the errors the first run was held for. The hold also exited 1, an
    infrastructure error's code (I4): it is `blocked`, exit 4."""
    planned(w)
    p = w / "wren-talbot.md"
    p.write_text(p.read_text() + "\nSee [[nowhere-at-all]].\n")
    git(w, "commit", "-qam", "a hand edit after the review")
    code, data, out = run(w)
    assert (code, data["verdict"], data["outcome"]) == (rs.EXIT_BLOCKED, "blocked", "blocked"), out
    assert data["blocked"][0]["kind"] == "lint" and data["counts"]["blocked"] == 1, out
    assert data["errored"] == [] and data["baseline_advanced"] is False
    code, data, out = run(w)  # a plain re-run does not launder it
    assert (code, data["outcome"], data["blocked"][0]["kind"]) == (4, "blocked", "lint"), out
    assert data["baseline_advanced"] is False and rw.applied_lens(w) == LENS
    p.write_text(p.read_text().replace("\nSee [[nowhere-at-all]].\n", ""))
    git(w, "commit", "-qam", "fixed by hand")
    code, data, out = run(w)
    assert code == 0 and data["outcome"] == "applied" and data["baseline_advanced"] is True, out


def test_c2_a_new_page_cannot_carry_a_wiki_quote_its_source_does_not_have(w: Path):
    """The review's reproduction, end to end: a quote that is not in s1 stood on ivo.md; with
    s1's text absent the builder copied it onto pia-lund.md and the item was committed. With
    some source text in the job a create runs, and a quote whose source text is not here is
    refused however often the wiki carries it."""
    ivo = w / "ivo.md"
    ivo.write_text(
        ivo.read_text() + '- **2031-03-03:** [s1: "Ivo promised the firmware by Monday morning"]\n'
    )
    commit(w, "a quote s1 does not have")
    drop_sources(w, ORCHARD)  # s1's text absent, s2's present
    planned(w)
    code, data, out = run(w, mode="copy-bad-quote")
    assert code == rs.EXIT_PARTIAL and data["outcome"] == "partial", out
    (failed,) = data["failed"]
    assert failed["source"] == "c1" and data["model_calls_by_node"]["build"] == 2
    assert any("not verifiable" in e and "s1" in e for e in failed["errors"]), failed
    assert not (w / "pia-lund.md").exists() and data["baseline_advanced"] is False


# ---------------------------------------------------------------- I1: edit scope


def test_i1_a_replacement_stays_on_the_lines_its_patterns_match(w: Path, monkeypatch):
    """The editor rewrote a line no pattern matched (its citation kept, the claim new) and
    added an uncited line; both were committed."""
    monkeypatch.chdir(w)
    item = {"patterns": ["(?i)not on the team list"], "part_pages": [ORCHARD_PAGE]}
    survey = f"soil survey {Q_SURVEY}."
    edits = [
        {"page": ORCHARD_PAGE, "old": " (not on the team list)", "new": ""},
        {"page": ORCHARD_PAGE, "old": "Wren Talbot set the rollout", "new": "Wren Talbot cancelled the rollout"},
        {"page": ORCHARD_PAGE, "old": survey, "new": survey + "\nThe orchard project was cancelled in March."},
    ]  # fmt: skip
    applied, rejected, written = rw.apply_edits(w, item, edits, {1: ORCHARD, 2: KETTLE})
    assert [a["old"] for a in applied] == [" (not on the team list)"]
    assert [r["reason"] for r in rejected] == [rw.OFF_MATCHED_LINES, rw.ADDS_UNCITED]
    text = (w / ORCHARD_PAGE).read_text()
    assert written == [ORCHARD_PAGE] and "cancelled" not in text
    assert "not on the team list" not in text and "Wren Talbot set the rollout" in text


def test_i1_a_replacement_that_adds_words_leaves_its_lines_cited(w: Path, monkeypatch):
    monkeypatch.chdir(w)
    p = w / KETTLE_PAGE
    p.write_text(p.read_text() + "Pia Lund is not on the team list, the chat says.\n")
    item = {"patterns": ["(?i)not on the team list"], "part_pages": [KETTLE_PAGE]}
    line = "Pia Lund is not on the team list, the chat says."
    edits = [
        {
            "page": KETTLE_PAGE,
            "old": line,
            "new": "Pia Lund joined the team in March, the chat says.",
        },
        {"page": KETTLE_PAGE, "old": " Pia Lund is not on the team list.", "new": ""},
        {"page": KETTLE_PAGE, "old": " is not on the team list,", "new": ","},
        {
            "page": KETTLE_PAGE,
            "old": "the chat says.",
            "new": "the chat says. See [[wren-talbot]].",
        },
    ]
    applied, rejected, _ = rw.apply_edits(w, item, edits, {1: ORCHARD, 2: KETTLE})
    assert [r["reason"] for r in rejected] == [rw.ADDS_UNCITED]
    assert len(applied) == 3  # a removal, or a link, adds no claim
    assert "Pia Lund, the chat says. See [[wren-talbot]]." in p.read_text()


def test_i1_a_corrections_pages_bound_its_items(w: Path, monkeypatch):
    """A correction with `Pages: ivo.md` kept an item over every page its pattern matched."""
    monkeypatch.chdir(w)
    (w / "lens" / "corrections" / "c.md").write_text(
        "What's wrong: x\nFix: y\nWhy: z\nPages: ivo.md\n"
    )
    trig = rw.detect_all(w)
    edit = {
        "kind": "edit",
        "planner": "corrections",
        "trigger": "c.md",
        "instruction": "x",
        "patterns": ["Ivo"],
    }
    raw = [
        edit,
        {**edit, "pages": ["wren-talbot.md"]},
        {**edit, "pages": ["ivo.md", "wren-talbot.md"]},
    ]
    items, dropped = rw.check_items(raw, trig, rw.Ctx.load(w))
    assert [i["part_pages"] for i in items] == [["ivo.md"], ["ivo.md"]]
    assert len(dropped) == 1 and "Pages:" in dropped[0]["reason"]


def test_i1_the_editor_cannot_rewrite_other_lines_or_add_uncited_ones(w: Path):
    planned(w)
    code, data, out = run(w, mode="rewrite-other")
    assert code == 0 and data["outcome"] == "applied", out
    text = (w / ORCHARD_PAGE).read_text()
    assert "cancelled" not in text and "Wren Talbot set the rollout for Friday" in text
    assert "not on the team list" not in text
    assert "2 skipped by the guards" in (w / "log.md").read_text()


# ---------------------------------------------------------------- I2: history notes


def test_i2_a_second_history_note_never_overwrites_the_first(w: Path):
    planned(w)
    code, data, out = run(w)
    assert code == 0, out
    (first,) = data["history_notes"]
    kept = (w / "lens" / "corrections" / first).read_bytes()
    # a second lens change the same day: history/ still has the remark, so a second note
    (w / "lens.md").write_text(LENS_NEW.replace("Gurkaran", "Gurkaran Singh"))
    assert run(w, "--dry-run")[0] == 0
    code, data, out = run(w)
    assert code == 0, out
    (second,) = data["history_notes"]
    assert second != first and (w / "lens" / "corrections" / first).read_bytes() == kept
    assert {first, second} <= set(rw.read_state(w)["corrections"])


def test_i2_a_note_takes_a_free_name(w: Path):
    d = w / "lens" / "corrections"
    (d / "n.md").write_text("the owner's own correction")
    (d / "n 2.md").write_text("another")
    assert rw.free_note_name(w, "n.md") == "n 3.md"
    assert rw.free_note_name(w, "m.md") == "m.md"


# ---------------------------------------------------------------- I3: recover before exit


def test_i3_a_run_killed_mid_item_recovers_before_exit_even_without_git(w: Path, tmp_path: Path):
    """Killed after a page passed its checks and before its commit, a run left the page; with
    no .git on the round trip the next job committed it as a snapshot."""
    planned(w)
    shutil.rmtree(w / ".git")  # as Resolve ships the corpus
    mark = tmp_path / "paused"
    env = {
        **fake_engine(w.parent),
        "WW_FAKE_PAUSE_AT": "rw_commit",
        "WW_FAKE_PAUSE_MARK": str(mark),
    }
    cmd = [sys.executable, "-m", "wiki_weaver.cli", "reweave", "--wiki", str(w)]
    proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        for _ in range(600):
            if mark.exists():
                break
            time.sleep(0.1)
        assert mark.exists() and (w / "pia-lund.md").exists()  # placed, not committed
        proc.send_signal(signal.SIGTERM)
        out, err = proc.communicate(timeout=120)
    finally:
        if proc.poll() is None:
            proc.kill()
    assert proc.returncode == 1, err
    data = json.loads((w / rw.LAST_REL).read_text())
    assert data["status"] == "final" and data["errored"][0]["kind"] == "interrupted"
    assert not (w / "pia-lund.md").exists() and clean(w)
    shutil.rmtree(w / ".git")  # the round trip drops it again
    code, data, out = run(w)
    assert code == 0 and data["outcome"] == "applied", out
    assert data["pages_created"] == ["pia-lund.md"]


def test_i3_i5_an_engine_that_stops_mid_item_is_recovered_and_says_why(w: Path):
    planned(w)
    code, data, out = run(w, env={"WW_FAKE_FAIL_AT": "rw_commit"})
    assert code == 1, out
    (e,) = data["errored"]
    assert e["kind"] == "engine" and "rw_commit" in e["reason"]
    assert not (w / "pia-lund.md").exists() and clean(w)


def test_i3_a_run_in_flight_says_so_in_last_reweave_json(w: Path, tmp_path: Path):
    """last-reweave.json travels with the corpus. It was written only when a run ended, so a
    run killed outright (SIGKILL: nothing can recover or record) left the last finished run's
    record, `final`, beside whatever the dead run had half written. While the engine runs it
    is now this run's record at `in_progress`, so the package says it never finished."""
    planned(w)
    dry = json.loads((w / rw.LAST_REL).read_text())
    assert dry["status"] == "final" and dry["outcome"] == "planned"
    mark = tmp_path / "paused"
    env = {**fake_engine(w.parent), "WW_FAKE_PAUSE_AT": "rw_begin", "WW_FAKE_PAUSE_MARK": str(mark)}
    cmd = [sys.executable, "-m", "wiki_weaver.cli", "reweave", "--wiki", str(w)]
    proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        for _ in range(600):
            if mark.exists():
                break
            time.sleep(0.1)
        assert mark.exists()
        mid = json.loads((w / rw.LAST_REL).read_text())
        proc.send_signal(signal.SIGTERM)
        _, err = proc.communicate(timeout=120)
    finally:
        if proc.poll() is None:
            proc.kill()
    assert mid["status"] == "in_progress" and mid["run_id"] != dry["run_id"]
    assert mid["verdict"] is None and mid["outcome"] == "in progress"
    end = json.loads((w / rw.LAST_REL).read_text())
    assert proc.returncode == 1 and end["run_id"] == mid["run_id"], err
    assert end["status"] == "final" and end["outcome"] == "errored"


def test_i3_a_run_that_never_finished_is_named_by_the_next(w: Path):
    """The next run says when the last one left its record at `in_progress`: without .git and
    .wiki/work/ from that run, what it was writing cannot be told apart from the owner's
    edits."""
    planned(w)
    dead = {**json.loads((w / rw.LAST_REL).read_text()), "status": "in_progress"}
    dead["run_id"] = "reweave-20311205T000000.000000Z"
    (w / rw.LAST_REL).write_text(json.dumps(dead))
    code, data, out = run(w)
    assert code == 0 and data["outcome"] == "applied", out
    assert any(dead["run_id"] in x and "did not finish" in x for x in data["warnings"]), data


# ---------------------------------------------------------------- I4 and I5: the result


def test_i4_exit_codes_say_applied_partial_failed_or_nothing(w: Path):
    planned(w)
    code, data, out = run(w, mode="bad-build")
    assert (code, data["verdict"], data["outcome"]) == (rs.EXIT_PARTIAL, "partial", "partial"), out
    assert data["baseline_advanced"] is False and [f["source"] for f in data["failed"]] == ["c1"]
    assert "c1" in data["reason"] and '"outcome": "partial"' in out
    code, data, out = run(w, mode="bad-build")  # the retry fails again: none applied
    assert (code, data["outcome"]) == (rs.EXIT_FAILED, "failed"), out
    code, data, out = run(w)
    assert (code, data["outcome"], data["baseline_advanced"]) == (0, "applied", True), out
    code, data, out = run(w)
    assert (code, data["verdict"], data["outcome"]) == (3, "empty", "nothing to do"), out


def test_i4_items_left_pending_make_a_partial_run():
    """A run that leaves items pending (then, all past the 25th) was `converged` and exit 0."""
    rows = [{"source": "c1", "status": "converged"}]
    left = {"baseline_advanced": False, "complete": False}
    assert cli.reweave_verdict(rows, [], left, "apply", False) == "partial"
    done = {"baseline_advanced": True, "complete": True}
    assert cli.reweave_verdict(rows, [], done, "apply", False) == "converged"
    assert cli.reweave_verdict([], [], done, "apply", False) == "recorded"
    assert (
        cli.reweave_verdict([{"source": "c1", "status": "failed"}], [], left, "apply", False)
        == "failed"
    )
    assert cli.REWEAVE_EXIT["partial"] == rs.EXIT_PARTIAL != 0


def test_i4_each_outcome_has_its_own_exit_code():
    """Exit 1 meant an infrastructure error and also the lint gate's hold."""
    verdicts = ("converged", "empty", "partial", "failed", "blocked", "errored")
    codes = [cli.REWEAVE_EXIT[v] for v in verdicts]
    assert codes[:2] == [0, 3] and len({*codes, rs.EXIT_USAGE}) == len(codes) + 1
    assert cli.REWEAVE_EXIT["blocked"] == rs.EXIT_BLOCKED == 4
    held = {"lint_new": ["p.md: x"], "lint_new_count": 1, "baseline_advanced": False}
    rows = [{"source": "c1", "status": "converged"}]
    assert cli.reweave_verdict(rows, [], held, "apply", False) == "blocked"
    assert cli._lint_blocked(held)[0]["kind"] in rs.BLOCKED_KINDS


def test_i5_a_planner_that_gives_no_plan_says_so(w: Path):
    assert run(w, "--mark-applied")[0] == 0
    (w / "lens.md").write_text(LENS_NEW)
    code, data, out = run(w, "--dry-run", mode="planner-junk")
    assert code == 1, out
    reason = data["errored"][0]["reason"]
    assert "rw_plan_take" in reason and "no usable plan" in reason and "plan_items.json" in reason
    assert data["outcome"] == "errored" and data["reason"] == reason


# ---------------------------------------------------------------- minor


def test_m2_a_title_with_brackets_cannot_break_the_index(w: Path, monkeypatch):
    monkeypatch.chdir(w)
    (w / "lens.md").write_text(LENS_NEW)
    item = {
        "kind": "create",
        "planner": "lens",
        "trigger": "lens.md",
        "slug": "pia-lund",
        "type": "people",
        "title": "Pia Lund [soil]",
        "because": TEAM_NEW,
        "patterns": ["Lund"],
    }
    trig = [rw.Trigger("lens", "lens.md", "x", "lens.md changed")]
    (kept,), _ = rw.check_items([item], trig, rw.Ctx.load(w))
    assert kept["title"] == "Pia Lund (soil)"


def test_m6_an_interrupted_run_stops_what_its_steps_started(w: Path):
    """SIGTERM stopped dot-runner alone, so a process one of its steps had started (a model's
    tool call) could write into the wiki after the run had recovered and let go of the lock.
    The builder here starts one that writes orphan-late.md 5 s later; the engine runs in a
    process group of its own, and the whole group is stopped."""
    planned(w)
    code, data, out = run(w, mode="orphan-in-build")
    started = (w.parent / "orphan.pid").stat().st_mtime
    time.sleep(max(0.0, started + 7 - time.time()))
    assert not (w / "orphan-late.md").exists()
    assert code == 1 and data["errored"][0]["kind"] == "interrupted", out
    assert not (w / "pia-lund.md").exists() and clean(w)


def text_io_without_encoding(source: str) -> list[int]:
    """Lines of read_text, write_text and open calls that leave the encoding to the locale."""
    out = []
    for n in ast.walk(ast.parse(source)):
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        if isinstance(f, ast.Attribute) and f.attr in ("read_text", "write_text", "open"):
            if isinstance(f.value, ast.Name) and f.value.id in ("os", "io", "tarfile", "zipfile"):
                continue
            mode_at = 0 if f.attr == "open" else None
        elif isinstance(f, ast.Name) and f.id == "open":
            mode_at = 1
        else:
            continue
        kw = {k.arg: k.value for k in n.keywords}
        mode = kw.get("mode")
        if mode is None and mode_at is not None and len(n.args) > mode_at:
            mode = n.args[mode_at]
        binary = isinstance(mode, ast.Constant) and "b" in str(mode.value)
        if "encoding" not in kw and not binary:
            out.append(n.lineno)
    return out


def test_m8_reweave_names_the_encoding_of_every_text_file_it_reads_or_writes():
    """write_text, read_text and open() with no encoding= in reweave.py and reweave_steps.py
    left the encoding to the locale (the repo's rule is to name it)."""
    pkg = Path(rw.__file__).parent
    found = {
        name: text_io_without_encoding((pkg / name).read_text(encoding="utf-8"))
        for name in ("reweave.py", "reweave_steps.py")
    }
    assert found == {"reweave.py": [], "reweave_steps.py": []}


# ---------------------------------------------------------------- M9: a refused run


def head(w: Path) -> str:
    return git(w, "rev-parse", "HEAD").strip()


def broken_plan(w: Path) -> None:
    """A reviewed plan, then one trailing comma in plan.json (the acceptance check's)."""
    planned(w)
    p = w / rw.PLAN_REL
    p.write_text(p.read_text().rstrip("\n")[:-1].rstrip() + ",\n}\n")


def stale_plan(w: Path) -> None:
    planned(w)
    (w / "lens.md").write_text(LENS_NEW.replace("Gurkaran", "Gurkaran Singh"))


def no_reviewed_plan(w: Path) -> None:
    assert run(w, "--mark-applied")[0] == 0
    (w / "lens.md").write_text(LENS_NEW)


def no_baseline(w: Path) -> None:
    ivo = w / "ivo.md"
    ivo.write_text(ivo.read_text() + "An edit of the owner's, not committed yet.\n")


def partial_wiki(w: Path) -> None:
    assert run(w, "--mark-applied")[0] == 0
    (w / "ivo.md").unlink()  # a job that carries part of the wiki: index.md links ivo.md


@pytest.mark.parametrize(
    ("setup", "want", "kind"),
    [
        (broken_plan, rs.EXIT_USAGE, "usage"),
        (stale_plan, rs.EXIT_USAGE, "usage"),
        (no_reviewed_plan, rs.EXIT_USAGE, "usage"),
        (no_baseline, rs.EXIT_USAGE, "usage"),
        (partial_wiki, rs.EXIT_ERRORED, "preflight"),
    ],
)
def test_m9_a_refused_run_neither_scaffolds_nor_commits(w: Path, setup, want: int, kind: str):
    """Scaffold and the snapshot commit ran before the refusals, so a refused run changed the
    wiki anyway: the corrupt-plan acceptance check committed the broken plan.json (`chore:
    scaffold wiki`), and a partial job's missing pages would go in as deletions. A refused
    run now makes no commit, leaves the owner's uncommitted changes as they were, and does
    not scaffold (READING.md, which scaffold puts back, stays gone)."""
    setup(w)
    git(w, "rm", "-q", "READING.md")
    git(w, "commit", "-qm", "no READING.md")
    status, before = git(w, "status", "--porcelain"), head(w)
    assert status.strip()  # the owner's change, uncommitted
    code, data, out = run(w)
    assert code == want and data["errored"][0]["kind"] == kind, out
    assert head(w) == before, git(w, "log", "--format=%s", f"{before}..HEAD")
    assert git(w, "status", "--porcelain") == status
    assert not (w / "READING.md").exists() and data["model_calls"] == 0


def test_m9_a_run_that_goes_on_still_scaffolds_and_commits_the_owners_work_first(w: Path):
    """The other side: a run that goes on scaffolds and commits the owner's pending work
    before it writes anything, so recovery never takes the owner's edits back."""
    assert run(w, "--mark-applied")[0] == 0
    git(w, "rm", "-q", "READING.md")
    git(w, "commit", "-qm", "no READING.md")
    no_baseline(w)  # an uncommitted edit of ivo.md
    (w / "lens.md").write_text(LENS_NEW)
    code, data, out = run(w, "--dry-run")
    assert code == 0 and data["outcome"] == "planned", out
    assert (w / "READING.md").exists() and clean(w)
    assert git(w, "log", "-1", "--format=%s", "--", "ivo.md").startswith("chore: ")


# ---------------------------------------------------------------- around the findings


def test_flags_that_contradict_each_other_are_refused(w: Path):
    env = fake_engine(w.parent)  # never the real engine, whatever a regression lets through
    assert ww("reweave", "--wiki", str(w), "--dry-run", "--yes", env=env).returncode == 2
    assert ww("reweave", "--wiki", str(w), "--mark-applied", "--yes", env=env).returncode == 2
    r = ww("reweave", "--wiki", str(w), "--replan", env=env)
    assert r.returncode == 2 and "--dry-run" in r.stderr


def test_i6_a_reweave_journal_naming_a_path_outside_the_wiki_still_recovers(w: Path):
    """A journal an earlier wiki-weaver wrote from an unchecked plan bricked every later run
    ("touching nothing") until someone deleted .wiki/work/ by hand."""
    outside = w.parent / "escaped.md"
    outside.write_text("not the wiki's")
    (w / "pia-lund.md").write_text("half a page\n")
    work = w / ".wiki" / "work"
    work.mkdir(parents=True)
    (work / "draft.md").write_text("scratch")
    journal = {"op": "reweave", "source": None, "dest": None, "committed": False}
    journal["paths"] = ["../escaped.md", "pia-lund.md"]
    (work / "journal.json").write_text(json.dumps(journal))
    r = subprocess.run(
        [sys.executable, "-m", "wiki_weaver.steps", "recover"],
        cwd=w,
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 0 and "outside the corpus, left alone" in r.stderr, r.stderr
    assert not (w / "pia-lund.md").exists() and not work.exists()
    assert outside.read_text() == "not the wiki's"


def test_i6_a_kill_while_clearing_scratch_leaves_the_journal_last(w: Path, monkeypatch):
    """Clearing .wiki/work/ removes the directory only once the journal is all that is left,
    so a run killed while clearing leaves scratch its journal still names, never scratch with
    no journal (which recovery refuses to touch). The check looks at what is left when the
    directory itself goes, not at the order one rmtree would remove its entries in."""
    from wiki_weaver import steps as st

    monkeypatch.chdir(w)
    work = w / ".wiki" / "work"
    (work / "before").mkdir(parents=True)
    (work / "before" / "page.md").write_text("y")
    (work / "item.md").write_text("x")
    (work / "journal.json").write_text("{}")
    left_when_the_directory_goes = []
    real = shutil.rmtree

    def rmtree(path, *a, **k):
        if Path(path).resolve() == work.resolve():
            left_when_the_directory_goes.append(sorted(p.name for p in work.iterdir()))
        return real(path, *a, **k)

    monkeypatch.setattr(shutil, "rmtree", rmtree)
    st.clear_work()
    assert not work.exists()
    assert left_when_the_directory_goes == [["journal.json"]]


def test_i7_an_ingest_between_dry_run_and_apply_leaves_the_reviewed_plan_as_it_was(w: Path):
    """A source ingested after the dry run: the reviewed plan applies to the pages it was
    reviewed with, and the new page is left as ingest wrote it."""
    planned(w)
    late = w / "source-2031-03-06-late.md"
    late.write_text(
        "---\ntitle: Late\ntype: source\nsources:\n  - x.md\nlast_updated: 2031-03-06\n---\n\n"
        "# Late\n\nA later source page.\n"
    )
    commit(w, "ingest: a later source")
    code, data, out = run(w)
    assert code == 0 and data["outcome"] == "applied", out
    assert data["pages_edited"] == [ORCHARD_PAGE, KETTLE_PAGE]  # the reviewed pages only
    assert late.read_text().endswith("A later source page.\n")


def test_i1_a_hand_edit_cannot_widen_a_corrections_pages(w: Path):
    assert run(w, "--mark-applied")[0] == 0
    (w / "lens" / "corrections" / "silence.md").write_text(
        "What's wrong: someone did not reply.\nFix: remove it.\nWhy: silence says nothing.\n"
        "Pages: wren-talbot.md\n"
    )
    code, data, out = run(w, "--dry-run")
    assert code == 0, out
    plan = plan_of(w)
    (item,) = plan["items"]
    assert item["part_pages"] == ["wren-talbot.md"]
    item["part_pages"] = ["wren-talbot.md", "ivo.md"]
    rw.save_plan(w, plan)
    code, data, out = run(w)
    assert code == 2 and "Pages:" in data["reason"] and "ivo.md" in data["reason"], out


def test_i1_an_edit_may_not_grow_a_page_past_its_cap(w: Path, monkeypatch):
    monkeypatch.chdir(w)
    page = ORCHARD_PAGE
    before = w / ".wiki" / "work" / "before"
    before.mkdir(parents=True)
    (before / page).write_text((w / page).read_text())
    item = {"kind": "edit", "patterns": ["(?i)not on the team list"], "part_pages": [page]}
    long = " and " + " ".join(["the survey"] * 200)  # function words and one claim, repeated
    edits = [
        {"page": page, "old": " (not on the team list)", "new": f' [s1: "{Q_SURVEY[6:-2]}"]{long}'}
    ]
    _, rejected, written = rw.apply_edits(w, item, edits, {1: ORCHARD, 2: KETTLE})
    assert written == [page], rejected
    findings = rw.verify(w, item, written, rw.Ctx.load(w))
    assert any("the edits add" in f for f in findings), findings


def test_c2_a_dry_run_without_sources_says_its_creates_will_be_refused(w: Path):
    shutil.rmtree(w / "_sources")
    git(w, "add", "-A")
    git(w, "commit", "-qm", "a job without _sources/")
    planned(w)
    md = (w / rw.PLAN_MD_REL).read_text()
    assert "no source text" in md and "(c1) are refused" in md


def test_i1_a_matching_line_may_go_with_the_blank_line_after_it(w: Path, monkeypatch):
    monkeypatch.chdir(w)
    p = w / KETTLE_PAGE
    p.write_text(p.read_text() + "\nNot on the team list: Pia Lund.\n\nThe kettle comes later.\n")
    item = {"patterns": ["(?i)not on the team list"], "part_pages": [KETTLE_PAGE]}
    edits = [
        {"page": KETTLE_PAGE, "old": "\n\nThe kettle comes later.", "new": " The kettle."},
        {"page": KETTLE_PAGE, "old": "Not on the team list: Pia Lund.\n\n", "new": ""},
    ]
    applied, rejected, _ = rw.apply_edits(w, item, edits, {1: ORCHARD, 2: KETTLE})
    assert [r["reason"] for r in rejected] == [rw.OFF_MATCHED_LINES]  # it joins another line
    assert len(applied) == 1 and p.read_text().endswith(".\n\nThe kettle comes later.\n")

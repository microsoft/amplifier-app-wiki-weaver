"""`wiki-weaver reweave` end to end through the CLI, on the tests/rwfix.py wiki, with a fake
engine (tests/graphwalk.py walking pipeline/reweave.dot) and fake models (tests/fake_models.py):
exit codes, dry run, apply, idempotence, the history note, per-item failure and retry, the
lock, a partial wiki, and recovery of an item killed mid-way."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import fake_models
import pytest
from rwfix import (
    LENS,
    LENS_NEW,
    add_rollout_hub,
    add_soil_walk,
    fake_engine,
    git,
    make_wiki,
    snapshot,
    ww,
)

from wiki_weaver import checks as ck
from wiki_weaver import reweave as rw


@pytest.fixture
def w(tmp_path: Path) -> Path:
    return make_wiki(tmp_path)


def run(w: Path, *args: str, mode: str = "") -> tuple[int, dict]:
    r = ww("reweave", "--wiki", str(w), *args, env=fake_engine(w.parent, mode))
    last = w / rw.LAST_REL
    data = json.loads(last.read_text()) if last.exists() else {}
    assert r.returncode in (0, 1, 2, 3, 5, 75), r.stderr
    return r.returncode, data


def baseline_then_new_lens(w: Path) -> None:
    assert run(w, "--mark-applied")[0] == 0
    (w / "lens.md").write_text(LENS_NEW)


def commits(w: Path) -> list[str]:
    return git(w, "log", "--format=%s").splitlines()


# ---------------------------------------------------------------- exit codes, baseline


def test_exit_codes_and_the_baseline(w: Path, tmp_path: Path):
    assert ww("reweave", "--wiki", str(tmp_path / "missing")).returncode == 1
    assert ww("reweave", "--wiki", str(w), "--mark-applied", "--dry-run").returncode == 2
    assert ww("reweave", "--wiki", str(w), "--previous-lens", str(tmp_path / "x")).returncode == 2
    code, data = run(w)
    assert code == 2 and data["errored"][0]["kind"] == "usage"
    assert "--mark-applied" in data["errored"][0]["reason"]
    code, data = run(w, "--mark-applied")
    assert code == 0 and data["verdict"] == "marked" and data["kind"] == "reweave"
    assert rw.applied_lens(w) == LENS and commits(w)[0].startswith("reweave: mark")
    code, data = run(w)
    assert code == 3 and data["verdict"] == "empty"


def test_an_empty_wiki_starts_in_line_with_its_lens(tmp_path: Path):
    e = tmp_path / "empty"
    e.mkdir()
    (e / "lens.md").write_text(LENS)
    code, data = run(e)
    assert code == 3 and rw.has_baseline(e) and data["notes"]


def test_previous_lens_needs_no_baseline(w: Path, tmp_path: Path):
    old = tmp_path / "old-lens.md"
    old.write_text(LENS)
    (w / "lens.md").write_text(LENS_NEW)
    code, data = run(w, "--previous-lens", str(old), "--dry-run")
    assert code == 0 and data["verdict"] == "planned"
    assert rw.load_plan(w)["baseline_lens_sha256"] == rw.sha256_text(LENS)


# ---------------------------------------------------------------- the lens change


def test_dry_run_plans_and_changes_no_page(w: Path):
    baseline_then_new_lens(w)
    pages = {k: v for k, v in snapshot(w).items() if "/" not in k and k != "lens.md"}
    code, data = run(w, "--dry-run")
    assert code == 0 and data["verdict"] == "planned" and data["model_calls"] == 1
    assert data["trigger"][0]["key"] == "lens.md"
    after = {k: v for k, v in snapshot(w).items() if "/" not in k and k != "lens.md"}
    assert after == pages
    plan = rw.load_plan(w)
    assert [(i["id"], i["kind"], i["status"]) for i in plan["items"]] == [
        ("c1", "create", "pending"),
        ("e1", "edit", "pending"),
    ]
    assert "likely duplicate of ivo.md" in plan["dropped"][0]["reason"]
    md = (w / rw.PLAN_MD_REL).read_text()
    assert "+The team: Wren Talbot, Ivo Marsh, Pia Lund." in md and "pia-lund.md" in md
    assert commits(w)[0].startswith("reweave: plan ")
    assert not git(w, "status", "--porcelain").strip()


def test_the_lens_change_end_to_end(w: Path):
    baseline_then_new_lens(w)
    keep = {
        **snapshot(w, "history"),
        **snapshot(w, "_sources"),
        **snapshot(w, ".wiki/.processed.jsonl"),
    }
    assert run(w, "--dry-run")[0] == 0
    code, data = run(w)
    assert code == 0 and data["verdict"] == "converged", data
    assert data["pages_created"] == ["pia-lund.md"]
    assert data["pages_edited"] == [
        "source-2031-03-02-orchard-sync.md",
        "source-2031-03-04-kettle-planning.md",
    ]
    assert data["baseline_advanced"] is True and data["model_calls_by_node"] == {
        "plan": 0,
        "build": 1,
        "edit": 1,
    }
    # the new page: frontmatter by code, quotes verified, in the index under People
    page = (w / "pia-lund.md").read_text()
    fm = ck.split_frontmatter(page)[0]
    assert fm["title"] == "Pia Lund" and fm["type"] == "person" and len(fm["sources"]) == 2
    assert "## Current state (as of 2031-03-04)" in page
    idx = (w / "index.md").read_text().splitlines()
    i = idx.index(next(x for x in idx if x.startswith("- [Pia Lund](pia-lund.md)")))
    assert idx[i - 1].startswith("- [Ivo]") and idx[i + 1].startswith("- [Wren Talbot]")
    # the remarks: gone from live pages; history as it was, with a standing correction
    assert not any(
        "not on the team list" in p.read_text() for p in w.glob("*.md") if p.name != "log.md"
    )
    assert {
        **snapshot(w, "history"),
        **snapshot(w, "_sources"),
        **snapshot(w, ".wiki/.processed.jsonl"),
    } == keep
    (note,) = data["history_notes"]
    assert (w / "lens" / "corrections" / note).is_file()
    assert note in rw.read_state(w)["corrections"]
    # the log, the record, the baseline
    log = (w / "log.md").read_text()
    assert "**Created pia-lund.md** (c1; lens.md changed)" in log and "**Edited 2 page(s)**" in log
    assert "**Baseline:**" in log
    assert rw.applied_lens(w) == LENS_NEW and not (w / rw.PLAN_REL).exists()
    assert "Complete" in (w / rw.PLAN_MD_REL).read_text()
    assert data == json.loads(
        next((w / ".wiki/runs").glob(f"{data['run_id']}/result.json")).read_text()
    )
    lint = subprocess.run(
        [sys.executable, "-m", "wiki_weaver.cli", "lint", "--wiki", str(w)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert lint.returncode == 0, lint.stdout
    # idempotent: nothing to do, no commit
    head = commits(w)
    code, data = run(w)
    assert code == 3 and data["verdict"] == "empty" and commits(w) == head


def test_one_run_plans_and_applies(w: Path):
    baseline_then_new_lens(w)
    code, data = run(w)
    assert code == 0 and data["verdict"] == "converged"
    assert data["model_calls_by_node"] == {"plan": 1, "build": 1, "edit": 1}


# ---------------------------------------------------------------- corrections


def test_a_correction_is_applied_to_the_pages_it_affects(w: Path):
    assert run(w, "--mark-applied")[0] == 0
    start = git(w, "rev-parse", "HEAD").strip()
    c = w / "lens" / "corrections" / "silence.md"
    c.write_text(
        "What's wrong: person pages say someone did not reply.\n"
        "Fix: remove those remarks; keep the facts around them.\n"
        "Why: silence is not information about a person.\nScope: person pages\n"
    )
    code, data = run(w)
    assert code == 0 and data["pages_edited"] == ["wren-talbot.md"] and data["history_notes"] == []
    assert "no reply" not in (w / "wren-talbot.md").read_text()
    changed = git(w, "diff", "--name-only", start, "HEAD").split()
    assert set(changed) == {
        "wren-talbot.md",
        "log.md",
        ".wiki/reweave/applied.json",
        ".wiki/reweave/plan.md",
        "lens/corrections/silence.md",
    }
    assert run(w)[0] == 3
    # editing the correction applies it again, and finds nothing left to change
    c.write_text(c.read_text() + "Decided 2026-12-07.\n")
    code, data = run(w)
    assert code == 0 and data["verdict"] == "recorded" and data["pages_edited"] == []
    assert run(w)[0] == 3


# ---------------------------------------------------------------- per-item failure


def test_a_failed_item_is_held_the_others_apply_and_a_rerun_retries_it(w: Path):
    baseline_then_new_lens(w)
    code, data = run(w, mode="bad-build")
    assert code == 0 and data["verdict"] == "partial" and data["baseline_advanced"] is False
    (failed,) = data["failed"]
    assert failed["source"] == "c1" and failed["failure_kind"] == "checks_failed"
    assert any("not found verbatim" in e for e in failed["errors"])
    assert not (w / "pia-lund.md").exists() and data["pages_edited"]
    assert data["model_calls_by_node"]["build"] == 2  # once more with the findings
    plan = rw.load_plan(w)
    assert [(i["id"], i["status"]) for i in plan["items"]] == [("c1", "failed"), ("e1", "applied")]
    assert rw.applied_lens(w) == LENS  # the baseline holds
    code, data = run(w)  # only the failure runs again
    assert code == 0 and [s["name"] for s in data["sources"]] == ["c1"]
    assert data["baseline_advanced"] is True and rw.applied_lens(w) == LENS_NEW


def test_a_failed_draft_gets_one_more_attempt(w: Path):
    baseline_then_new_lens(w)
    code, data = run(w, mode="bad-build-once")
    assert code == 0 and data["verdict"] == "converged"
    assert data["model_calls_by_node"]["build"] == 2 and (w / "pia-lund.md").exists()


def test_a_new_page_with_an_uncited_bullet_goes_back_to_the_builder(w: Path):
    baseline_then_new_lens(w)
    code, data = run(w, mode="uncited-once")
    assert code == 0 and data["verdict"] == "converged"
    assert data["model_calls_by_node"]["build"] == 2  # the first draft was refused
    page = (w / "pia-lund.md").read_text()
    assert "see Current work" not in page and ck.check_uncited_lines("pia-lund.md", page) == []


def test_a_skipped_replacement_goes_back_to_the_editor_once(w: Path):
    baseline_then_new_lens(w)
    code, data = run(w, mode="guard-once")
    assert code == 0 and data["verdict"] == "converged"
    assert data["model_calls_by_node"]["edit"] == 2  # once more, with the guard's reason
    assert "skipped by the guards" not in (w / "log.md").read_text()
    assert "not on the team list" not in (w / "source-2031-03-04-kettle-planning.md").read_text()


def test_a_replacement_skipped_twice_is_listed_in_the_log_and_the_plan(w: Path):
    baseline_then_new_lens(w)
    code, data = run(w, mode="guard-always")
    assert code == 0 and data["verdict"] == "converged" and data["baseline_advanced"] is True
    assert data["model_calls_by_node"]["edit"] == 2
    log = (w / "log.md").read_text()
    assert "1 skipped by the guards: " in log and "old occurs" in log
    plan_md = (w / rw.PLAN_MD_REL).read_text()
    assert "Skipped by the guards" in plan_md and "old occurs" in plan_md
    assert "not on the team list" not in (w / "source-2031-03-04-kettle-planning.md").read_text()
    assert run(w)[0] == 3  # a listed skip is not a failure: nothing left to do


def test_a_matching_line_with_no_decision_goes_back_to_the_editor_once(w: Path):
    baseline_then_new_lens(w)
    code, data = run(w, mode="miss-once")
    assert code == 0 and data["verdict"] == "converged"
    assert data["model_calls_by_node"]["edit"] == 2  # once more, with the line named
    assert "left with no decision" not in (w / "log.md").read_text()
    assert not any("not on the team list" in (w / p).read_text() for p in data["pages_edited"])
    assert "not on the team list" not in (w / "source-2031-03-04-kettle-planning.md").read_text()


def test_a_line_left_undecided_twice_is_listed_not_held(w: Path):
    baseline_then_new_lens(w)
    code, data = run(w, mode="miss-always")
    assert code == 0 and data["verdict"] == "converged" and data["baseline_advanced"] is True
    assert data["model_calls_by_node"]["edit"] == 2
    kettle = "source-2031-03-04-kettle-planning.md"
    assert "Pia Lund is not on the team list." in (w / kettle).read_text()
    assert "1 matching line(s) left with no decision: " + kettle in (w / "log.md").read_text()
    assert "Matching lines left with no decision (1)" in (w / rw.PLAN_MD_REL).read_text()
    assert run(w)[0] == 3


def test_a_kept_line_is_a_decision(w: Path):
    baseline_then_new_lens(w)
    code, data = run(w, mode="keep-kettle")
    assert code == 0 and data["verdict"] == "converged"
    assert data["model_calls_by_node"]["edit"] == 1
    assert data["pages_edited"] == ["source-2031-03-02-orchard-sync.md"]
    assert "1 matching line(s) kept as they were" in (w / "log.md").read_text()


def test_a_new_page_that_leaves_out_a_month_of_its_material_goes_back_once(w: Path):
    """The page cites March only; most of Pia's material cites a February source."""
    add_soil_walk(w)
    baseline_then_new_lens(w)
    code, data = run(w)
    assert code == 0 and data["verdict"] == "converged"
    assert data["model_calls_by_node"]["build"] == 2  # sent back once, then reported
    assert (
        "Months of the material the page cites nothing from: 2031-02 (5 citations)"
        in (w / rw.PLAN_MD_REL).read_text()
    )
    assert (
        "Months of the material it cites nothing from: 2031-02 (5)." in (w / "log.md").read_text()
    )


def test_a_page_sent_back_for_a_month_can_cover_it(w: Path):
    add_soil_walk(w)
    baseline_then_new_lens(w)
    code, data = run(w, mode="wide-on-retry")
    assert code == 0 and data["verdict"] == "converged"
    assert data["model_calls_by_node"]["build"] == 2
    page = (w / "pia-lund.md").read_text()
    assert "I look after the soil records" in page
    assert "2031-02-20 Soil Walk.md" in ck.split_frontmatter(page)[0]["sources"]
    assert "cites nothing from" not in (w / "log.md").read_text()


def test_a_new_page_that_leaves_out_a_large_topic_hub_goes_back_once_then_is_kept(w: Path):
    """The page cites Pia's survey and the kettle review; 22 of her 25 material lines are on
    rollout.md and its history volume, which it neither cites from nor links."""
    add_rollout_hub(w)
    baseline_then_new_lens(w)
    code, data = run(w)
    assert code == 0 and data["verdict"] == "converged" and data["baseline_advanced"] is True
    assert data["model_calls_by_node"]["build"] == 2  # sent back once, then kept and reported
    assert (w / "pia-lund.md").exists()
    warning = "pia-lund.md: neither cites from nor links the topic hub(s) rollout.md (22 lines)"
    assert data["warnings"] == [f"c1: {warning}"]
    run_dir = w / ".wiki" / "runs" / data["run_id"]
    (row,) = [r for r in map(json.loads, (run_dir / "changes.jsonl").open()) if r["source"] == "c1"]
    assert row["hubs_not_covered"] == [["rollout.md", 22]] and row["warnings"] == [warning]
    assert "nor links: rollout.md (22 lines)." in (w / "log.md").read_text()
    assert (
        "Topic hubs of the material the page neither cites from nor links: rollout.md (22 lines)"
        in (w / rw.PLAN_MD_REL).read_text()
    )
    assert run(w)[0] == 3  # a reported gap is not a failure: nothing left to do


def test_a_page_sent_back_for_a_topic_hub_can_cover_it(w: Path):
    add_rollout_hub(w)
    baseline_then_new_lens(w)
    code, data = run(w, mode="hub-on-retry")
    assert code == 0 and data["verdict"] == "converged" and data["warnings"] == []
    assert data["model_calls_by_node"]["build"] == 2
    assert "rollout ships on Friday the seventh" in (w / "pia-lund.md").read_text()
    assert "neither cites from nor links" not in (w / "log.md").read_text()


def test_an_editor_that_edits_pages_itself_is_reverted_and_held(w: Path):
    baseline_then_new_lens(w)
    code, data = run(w, mode="edit-pages")
    assert code == 0 and data["verdict"] == "partial"
    assert data["failed"][0]["source"] == "e1"
    assert "wrote outside .wiki/work/" in data["failed"][0]["errors"][0]
    assert "not on the team list" in (w / "source-2031-03-04-kettle-planning.md").read_text()
    assert not git(w, "status", "--porcelain").strip()


def test_a_planner_that_gives_no_plan_stops_the_run(w: Path):
    baseline_then_new_lens(w)
    before = snapshot(w)
    code, data = run(w, mode="planner-junk")
    assert code == 1 and data["errored"][0]["kind"] == "engine"
    assert rw.load_plan(w) is None
    assert {k for k in snapshot(w).keys() - before.keys() if not k.startswith(".wiki/work/")} <= {
        rw.LAST_REL
    }
    code, data = run(w)  # the next run clears the dead run's scratch and plans
    assert code == 0 and data["verdict"] == "converged"


# ---------------------------------------------------------------- plan review


def test_a_reviewed_plan_runs_as_reviewed(w: Path):
    baseline_then_new_lens(w)
    run(w, "--dry-run")
    plan = rw.load_plan(w)
    plan["items"][0].update(status="skipped", reason="not now")
    plan["dropped"][0]["item"]["duplicate_ok"] = True  # keep ivo-marsh after all
    rw.save_plan(w, plan)
    code, data = run(w)
    assert code == 0 and not (w / "pia-lund.md").exists() and (w / "ivo-marsh.md").exists()
    assert data["baseline_advanced"] is True  # skipped counts as done


def test_replan_and_a_stale_plan(w: Path):
    baseline_then_new_lens(w)
    run(w, "--dry-run")
    first = rw.load_plan(w)["plan_id"]
    run(w, "--dry-run", "--replan")
    second = rw.load_plan(w)["plan_id"]
    assert second != first
    (w / "lens.md").write_text(LENS_NEW.replace("Gurkaran", "Gurkaran Singh"))
    code, _ = run(w, "--dry-run")  # nothing of it applied: planned again for the new lens
    assert code == 0 and rw.load_plan(w)["plan_id"] not in (first, second)
    assert "Gurkaran Singh" in rw.load_plan(w)["lens_text"]


# ---------------------------------------------------------------- lock, partial wiki


def test_exit_75_while_another_run_holds_the_wiki(w: Path):
    from wiki_weaver import pidlock

    hold = (
        "import sys, time; from pathlib import Path; from wiki_weaver import pidlock;"
        "print(pidlock.acquire(Path(sys.argv[1])), flush=True); time.sleep(30)"
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", hold, str(pidlock.lock_path(w))], stdout=subprocess.PIPE, text=True
    )
    try:
        assert holder.stdout and holder.stdout.readline().strip() == "True"
        r = ww("reweave", "--wiki", str(w), "--mark-applied", env=fake_engine(w.parent))
        assert r.returncode == 75
    finally:
        holder.kill()
        holder.wait()
    assert not pidlock.lock_path(w).exists() or not pidlock.is_held(pidlock.lock_path(w))


def test_a_partial_wiki_is_refused(w: Path):
    assert run(w, "--mark-applied")[0] == 0
    (w / "ivo.md").unlink()
    git(w, "commit", "-qam", "a job that carries part of the wiki")
    (w / "lens.md").write_text(LENS_NEW)
    code, data = run(w)
    assert code == 1 and data["errored"][0]["kind"] == "preflight"
    assert "ivo.md" in data["errored"][0]["reason"]


# ---------------------------------------------------------------- recovery


def step(w: Path, name: str, run_dir: Path, *args: str) -> str:
    env = {**os.environ, "RUN_DIR": str(run_dir)}
    r = subprocess.run(
        [sys.executable, "-m", "wiki_weaver.steps", name, *args],
        cwd=w,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert r.returncode == 0, r.stderr
    return r.stdout.strip().splitlines()[-1]


def test_an_item_killed_mid_way_is_recovered_and_finished(w: Path, tmp_path: Path):
    baseline_then_new_lens(w)
    git(w, "commit", "-qam", "new lens")
    rd = tmp_path / "killed-run"
    rd.mkdir()
    assert step(w, "rw_begin", rd, str(rd), "0", "0", "-") == "plan"
    assert step(w, "rw_plan_next", rd) == "plan"
    fake_models.plan(w)
    assert step(w, "rw_plan_take", rd) == "next"
    assert step(w, "rw_plan_next", rd) == "done"
    assert step(w, "rw_plan_check", rd) == "apply"
    assert step(w, "rw_item_next", rd) == "create"
    fake_models.build(w)
    assert step(w, "rw_check", rd) == "pass"
    # killed here: the page is written, not committed; the journal names it
    assert (w / "pia-lund.md").exists() and (w / ".wiki/work/journal.json").exists()
    r = ww("reweave", "--wiki", str(w), env=fake_engine(w.parent))
    assert r.returncode == 0, r.stderr
    assert "recovered interrupted reweave" in r.stderr
    data = json.loads((w / rw.LAST_REL).read_text())
    assert data["pages_created"] == ["pia-lund.md"] and data["baseline_advanced"] is True
    assert "pia-lund.md" in git(w, "ls-files")

"""`wiki-weaver reweave` on a plan larger than one pass. A pass is one engine run, which tries at
most MAX_ITEMS_PER_RUN items; one invocation starts another on the same plan while items are left
and the last pass applied one. End to end through the CLI, in this process so that the cap can be
lowered, with the fake engine (tests/graphwalk.py) and models (tests/fake_models.py). The last
test drives the real engine, with no model call."""

from __future__ import annotations

import json
import os
import signal
from collections.abc import Callable
from pathlib import Path

import pytest
from engine import ENGINE, needs_engine_and_key
from rwfix import LENS_NEW, ORCHARD, Q_ROLL, _page, fake_engine, git, make_wiki

from wiki_weaver import cli, pidlock
from wiki_weaver import result as rs
from wiki_weaver import reweave as rw

PEOPLE = ("asa", "bea", "cal", "dee", "eli")
REMARK = "; no reply recorded"


def commit(w: Path, message: str) -> None:
    git(w, "add", "-A")
    git(w, "commit", "-qm", message)


def subjects(w: Path) -> list[str]:
    return git(w, "log", "--format=%s").splitlines()


def clean(w: Path) -> bool:
    return not git(w, "status", "--porcelain").strip() and not (w / ".wiki" / "work").exists()


def cap(monkeypatch: pytest.MonkeyPatch, items: int, passes: int | None = None) -> None:
    """At most ``items`` items a pass, and ``passes`` passes a run."""
    monkeypatch.setattr(rw, "MAX_ITEMS_PER_RUN", items)
    if passes is not None:
        monkeypatch.setattr(rw, "MAX_PASSES", passes)


def record(w: Path) -> dict:
    return json.loads((w / rw.LAST_REL).read_text())


def call(w: Path, *args: str) -> tuple[int, dict]:
    """`wiki-weaver reweave` in this process: (exit code, the run's record), which is the same
    in its result.json and in .wiki/last-reweave.json."""
    a = cli.build_parser().parse_args(["reweave", "--wiki", str(w), *args])
    code = a.func(a)
    data = record(w)
    assert data == json.loads((w / ".wiki/runs" / data["run_id"] / "result.json").read_text())
    assert data["exit_code"] == code
    return code, data


def reweave(w: Path, mp: pytest.MonkeyPatch, *args: str, mode: str = "") -> tuple[int, dict]:
    """`call` with the fake engine and models."""
    for k, v in fake_engine(w.parent, mode).items():
        mp.setenv(k, v)
    return call(w, *args)


def wiki_with(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, n: int) -> Path:
    """A built wiki in line with its lens, then ``n`` corrections that each name one page: a
    plan of ``n`` edits, e1 to e<n>, each of one page and one model call."""
    w = make_wiki(tmp_path)
    lines = ""
    for name in PEOPLE[:n]:
        title = name.title()
        body = (
            f"# {title}\n\n## Current state (as of 2031-03-02)\n\n{title} counts the sensors "
            f"{Q_ROLL}.\n\n## Current work\n\n- **2031-03-02 (Orchard Sync):** the count is due "
            f"on Friday {Q_ROLL}{REMARK}.\n"
        )
        (w / f"{name}.md").write_text(_page(title, "person", [ORCHARD], body))
        lines += f"- [{title}]({name}.md) \u00b7 2031-03-02 \u00b7 {title} on the sensor count\n"
    idx = w / "index.md"
    idx.write_text(idx.read_text().replace("## People\n\n", "## People\n\n" + lines))
    commit(w, "more people")
    assert reweave(w, monkeypatch, "--mark-applied")[0] == 0
    for k, name in enumerate(PEOPLE[:n], 1):
        (w / "lens" / "corrections" / f"{k} {name}.md").write_text(
            "What's wrong: the page says someone did not reply.\nFix: remove that remark.\n"
            f"Why: silence says nothing about a person.\nPages: {name}.md\n"
        )
    return w


def between_passes(monkeypatch: pytest.MonkeyPatch, do: Callable[[], object]) -> None:
    """Call ``do`` once, when the first pass has ended and nothing after it has started."""
    real, called = cli.run_graph, []

    def run_graph(*args, **kwargs) -> int:
        rc = real(*args, **kwargs)
        if not called:
            called.append(True)
            do()
        return rc

    monkeypatch.setattr(cli, "run_graph", run_graph)


def edits_by_pass(w: Path, data: dict) -> list[int]:
    """The items each pass of a run handed to the editor, from its engine's own trace."""
    engine = w / ".wiki" / "runs" / data["run_id"] / "engine"
    return [
        sum(1 for line in t.read_text().splitlines() if json.loads(line)["node_id"] == "edit")
        for t in sorted(engine.rglob("trace.jsonl"))
    ]


def counts(data: dict) -> tuple[int, int, int]:
    return tuple(data["items"][k] for k in ("applied", "failed", "pending"))


# ---------------------------------------------------------------- one run finishes the plan


def test_one_run_finishes_a_plan_larger_than_a_pass(tmp_path: Path, monkeypatch):
    w = wiki_with(tmp_path, monkeypatch, 5)
    cap(monkeypatch, 2)
    code, data = reweave(w, monkeypatch, "--yes")
    assert (code, data["verdict"], data["outcome"]) == (0, "converged", "applied"), data
    assert data["passes"] == 3 and edits_by_pass(w, data) == [2, 2, 1]  # the cap is per pass
    # the record is the whole run's: every item once, and every model call
    assert counts(data) == (5, 0, 0) and data["counts"]["converged"] == data["total"] == 5
    assert [s["name"] for s in data["sources"]] == ["e1", "e2", "e3", "e4", "e5"]
    assert data["pages_edited"] == [f"{p}.md" for p in PEOPLE]
    assert data["model_calls_by_node"] == {"plan": 1, "build": 0, "edit": 5}
    assert data["warnings"] == [] and "again" not in data["reason"]
    assert not any(REMARK in (w / f"{p}.md").read_text() for p in PEOPLE)
    # one run, one plan: both carry its name, as the weaver resolver needs to tell whose plan it is
    assert data["plan_id"] == data["run_id"]
    assert len([s for s in subjects(w) if s.startswith("reweave: plan reweave-")]) == 1
    assert (w / "log.md").read_text().count(f"\u00b7 {data['run_id']}\n") == 1
    # the baseline moved once, at the end
    assert data["baseline_advanced"] is True and clean(w)
    history = rw.read_state(w)["history"]
    assert [h["how"] for h in history] == ["mark-applied", "plan"]
    assert (history[-1]["run_id"], history[-1]["items"]["applied"]) == (data["run_id"], 5)
    head = subjects(w)
    code, data = reweave(w, monkeypatch, "--yes")  # nothing is left, and nothing is committed
    assert (code, data["outcome"], data["passes"]) == (3, "nothing to do", 0)
    assert subjects(w) == head


def test_a_reviewed_plan_is_finished_with_no_planning(tmp_path: Path, monkeypatch):
    w = wiki_with(tmp_path, monkeypatch, 3)
    code, dry = reweave(w, monkeypatch, "--dry-run")
    assert (code, dry["outcome"], dry["passes"]) == (0, "planned", 1)
    cap(monkeypatch, 1)
    code, data = reweave(w, monkeypatch)
    assert (code, data["outcome"], data["passes"]) == (0, "applied", 3), data
    assert data["model_calls_by_node"] == {"plan": 0, "build": 0, "edit": 3}
    assert data["plan_id"] == dry["run_id"] != data["run_id"]


def test_replan_discards_and_plans_once_however_many_passes(tmp_path: Path, monkeypatch):
    """`--yes --replan`, as Resolve runs it, over a pending plan with an item set to skipped."""
    w = wiki_with(tmp_path, monkeypatch, 4)
    assert reweave(w, monkeypatch, "--dry-run")[0] == 0
    plan = json.loads((w / rw.PLAN_REL).read_text())
    plan["items"][0].update(status="skipped", reason="not now")
    rw.save_plan(w, plan)
    cap(monkeypatch, 1)
    code, data = reweave(w, monkeypatch, "--yes", "--replan")
    assert (code, data["outcome"], data["passes"]) == (0, "applied", 4), data
    assert data["model_calls_by_node"]["plan"] == 1 and counts(data) == (4, 0, 0)
    assert data["plan_id"] == data["run_id"] and data["items"]["skipped"] == 0
    assert data["notes"] == ["--replan: the pending plan was discarded"]
    assert sum("discard the pending plan" in s for s in subjects(w)) == 1


def test_a_new_page_an_edit_and_a_history_note_each_in_a_pass_of_their_own(
    tmp_path: Path, monkeypatch
):
    """A lens change and corrections together. The history note one pass writes into
    lens/corrections/ is the plan's own: the next pass does not take the plan for out of date."""
    w = wiki_with(tmp_path, monkeypatch, 2)
    (w / "lens.md").write_text(LENS_NEW)
    cap(monkeypatch, 1)
    code, data = reweave(w, monkeypatch, "--yes")
    assert (code, data["outcome"], data["passes"]) == (0, "applied", 4), data
    assert [s["name"] for s in data["sources"]] == ["c1", "e1", "e2", "e3"]
    assert data["pages_created"] == ["pia-lund.md"] and len(data["history_notes"]) == 1
    assert data["model_calls_by_node"] == {"plan": 2, "build": 1, "edit": 3}
    assert rw.applied_lens(w) == LENS_NEW and clean(w)
    assert reweave(w, monkeypatch)[0] == 3


# ---------------------------------------------------------------- what stops a run short


def test_a_pass_that_applies_nothing_ends_the_run(tmp_path: Path, monkeypatch):
    """Every item fails, as with a model that is down: the run stops after one pass's worth."""
    w = wiki_with(tmp_path, monkeypatch, 4)
    cap(monkeypatch, 2)
    code, data = reweave(w, monkeypatch, "--yes", mode="edit-pages")
    assert (code, data["outcome"], data["passes"]) == (rs.EXIT_FAILED, "failed", 1), data
    assert counts(data) == (0, 2, 2) and data["model_calls_by_node"]["edit"] == 4
    assert data["baseline_advanced"] is False
    (left,) = data["warnings"]
    assert left.startswith("2 item(s) left pending") and "applied none" in left
    assert "fix what failed them, then run again" in left  # it would start with the same two


def test_a_later_pass_that_applies_nothing_ends_the_run(tmp_path: Path, monkeypatch):
    w = wiki_with(tmp_path, monkeypatch, 5)
    cap(monkeypatch, 2)
    code, data = reweave(w, monkeypatch, "--yes", mode="no-edits:cal.md,no-edits:dee.md")
    assert (code, data["outcome"], data["passes"]) == (rs.EXIT_PARTIAL, "partial", 2), data
    assert counts(data) == (2, 2, 1) and [f["source"] for f in data["failed"]] == ["e3", "e4"]
    assert any("1 item(s) left pending" in x and "run again" in x for x in data["warnings"])


def test_an_item_that_fails_is_tried_once_a_run_and_the_rest_go_on(tmp_path: Path, monkeypatch):
    """A failed item stays runnable, for the next run. A later pass of this one leaves it."""
    w = wiki_with(tmp_path, monkeypatch, 4)
    cap(monkeypatch, 2)
    code, data = reweave(w, monkeypatch, "--yes", mode="no-edits:asa.md")
    assert (code, data["outcome"], data["passes"]) == (rs.EXIT_PARTIAL, "partial", 2), data
    assert counts(data) == (3, 1, 0) and data["counts"]["failed"] == 1
    assert [f["source"] for f in data["failed"]] == ["e1"]
    assert data["model_calls_by_node"]["edit"] == 2 + 3  # e1 twice, as ever; the others once
    assert not any("pending" in x for x in data["warnings"])  # none is
    assert data["baseline_advanced"] is False and "e1" in data["reason"]
    code, data = reweave(w, monkeypatch)  # the next run retries it, and only it
    assert (code, data["outcome"], data["passes"]) == (0, "applied", 1), data
    assert [s["name"] for s in data["sources"]] == ["e1"]


def test_items_that_failed_in_an_earlier_run_are_all_retried_by_the_next(
    tmp_path: Path, monkeypatch
):
    """None is pending, yet they are as much work as pending ones, and as many passes."""
    w = wiki_with(tmp_path, monkeypatch, 3)
    code, data = reweave(w, monkeypatch, "--yes", mode="edit-pages")
    assert code == rs.EXIT_FAILED and counts(data) == (0, 3, 0)
    cap(monkeypatch, 1)
    code, data = reweave(w, monkeypatch)
    assert (code, data["outcome"], data["passes"]) == (0, "applied", 3), data


def test_the_ceiling_of_passes_ends_the_run_and_the_next_one_finishes(tmp_path: Path, monkeypatch):
    w = wiki_with(tmp_path, monkeypatch, 4)
    cap(monkeypatch, 1, passes=2)
    code, data = reweave(w, monkeypatch, "--yes")
    assert (code, data["outcome"], data["passes"]) == (rs.EXIT_PARTIAL, "partial", 2), data
    assert counts(data) == (2, 0, 2) and data["baseline_advanced"] is False
    (left,) = data["warnings"]
    assert left.startswith("2 item(s) left pending") and "2 passes" in left and "run again" in left
    code, data = reweave(w, monkeypatch)
    assert (code, data["outcome"], data["warnings"]) == (0, "applied", []), data


def test_the_lint_gate_holds_the_whole_plan_at_the_end(tmp_path: Path, monkeypatch):
    """New lint errors hold the baseline. They do not stop the items, now or before."""
    w = wiki_with(tmp_path, monkeypatch, 3)
    assert reweave(w, monkeypatch, "--dry-run")[0] == 0
    p = w / "wren-talbot.md"
    p.write_text(p.read_text() + "\nSee [[nowhere-at-all]].\n")
    commit(w, "a hand edit after the review")
    cap(monkeypatch, 1)
    code, data = reweave(w, monkeypatch)
    assert (code, data["outcome"], data["passes"]) == (rs.EXIT_BLOCKED, "blocked", 3), data
    assert counts(data) == (3, 0, 0) and data["baseline_advanced"] is False
    assert not any("pending" in x for x in data["warnings"])


# ---------------------------------------------------------------- stopped between or in passes


def test_sigterm_between_passes_is_like_sigterm_between_items(tmp_path: Path, monkeypatch):
    w = wiki_with(tmp_path, monkeypatch, 5)
    cap(monkeypatch, 2)
    between_passes(monkeypatch, lambda: os.kill(os.getpid(), signal.SIGTERM))
    with pytest.raises(SystemExit) as e:
        reweave(w, monkeypatch, "--yes")
    data = record(w)
    assert e.value.code == data["exit_code"] == rs.EXIT_ERRORED
    assert (data["status"], data["outcome"], data["passes"]) == ("final", "errored", 1)
    assert data["errored"][0]["kind"] == "interrupted" and "SIGTERM" in data["reason"]
    assert counts(data) == (2, 0, 3) and data["baseline_advanced"] is False
    assert clean(w) and not pidlock.is_held(pidlock.lock_path(w))
    code, data = reweave(w, monkeypatch)  # what is applied stays; the plan goes on from there
    assert (code, data["outcome"], data["passes"]) == (0, "applied", 2), data
    assert [s["name"] for s in data["sources"]] == ["e3", "e4", "e5"]


def test_an_engine_that_stops_in_a_later_pass_leaves_the_counts_as_they_are(
    tmp_path: Path, monkeypatch
):
    """The first pass's record.json says 2 applied; by the time the second stops, 4 are."""
    w = wiki_with(tmp_path, monkeypatch, 5)
    cap(monkeypatch, 2)
    between_passes(monkeypatch, lambda: monkeypatch.setenv("WW_FAKE_FAIL_AT", "rw_record"))
    code, data = reweave(w, monkeypatch, "--yes")
    assert (code, data["outcome"], data["passes"]) == (rs.EXIT_ERRORED, "errored", 2), data
    (e,) = data["errored"]
    assert e["kind"] == "engine" and "rw_record" in e["reason"]
    assert counts(data) == (4, 0, 1) and data["counts"]["converged"] == 4 and clean(w)
    log = w / ".wiki" / "runs" / data["run_id"] / "engine.log"
    assert log.is_file() and str(log.relative_to(w)) in e["reason"]


def test_the_record_in_flight_counts_the_passes_that_have_ended(tmp_path: Path, monkeypatch):
    """A long run killed outright leaves what it had done, not zeros."""
    w = wiki_with(tmp_path, monkeypatch, 3)
    cap(monkeypatch, 2)
    real, seen = cli.run_graph, []

    def run_graph(*args, **kwargs) -> int:
        seen.append(record(w))
        return real(*args, **kwargs)

    monkeypatch.setattr(cli, "run_graph", run_graph)
    assert reweave(w, monkeypatch, "--yes")[0] == 0
    assert [(d["status"], d["outcome"], d["verdict"]) for d in seen] == [
        ("in_progress", "in progress", None)
    ] * 2
    assert seen[0]["run_id"] == seen[1]["run_id"] and seen[0]["counts"]["converged"] == 0
    assert (seen[1]["passes"], seen[1]["counts"]["converged"], counts(seen[1])) == (1, 2, (2, 0, 1))


# ---------------------------------------------------------------- the real engine


@needs_engine_and_key
def test_passes_on_the_real_engine(tmp_path: Path, monkeypatch):
    """dot-runner itself, three times over one plan, with no model call: the remarks a reviewed
    plan would remove have since gone by hand, so each item is applied without one."""
    w = wiki_with(tmp_path, monkeypatch, 5)
    with monkeypatch.context() as fake:
        assert reweave(w, fake, "--dry-run")[0] == 0
    for name in PEOPLE:
        p = w / f"{name}.md"
        p.write_text(p.read_text().replace(REMARK, ""))
    commit(w, "fixed by hand")
    cap(monkeypatch, 2)
    monkeypatch.setenv("PATH", f"{Path(str(ENGINE)).parent}{os.pathsep}{os.environ['PATH']}")
    code, data = call(w)
    assert (code, data["outcome"], data["passes"]) == (0, "applied", 3), data
    assert counts(data) == (5, 0, 0) and data["model_calls"] == 0
    assert edits_by_pass(w, data) == [0, 0, 0]  # a trace of its own for each pass
    assert data["baseline_advanced"] is True and clean(w)

"""`wiki-weaver dream` end to end through the CLI, on the tests/drfix.py wiki, with a fake engine
(tests/graphwalk.py walking pipeline/dream.dot) and fake models (tests/fake_dreams.py): what is
due, notes, every outcome of the two sections, what is never touched, undo, the size caps, the
step across the pages, exit codes, and runs that are stopped, killed or need more than one pass.
The last test drives the real engine, with no model call."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from dotparse import nodes
from drfix import (
    IVO,
    KETTLE,
    ORCHARD,
    Q_FIRM,
    Q_KETTLE,
    Q_ROLL,
    ROLLOUT,
    V_IVO,
    V_WREN,
    WREN,
    called,
    calls,
    commit,
    dream,
    dream_wiki,
    fake_engine,
    outcomes,
)
from engine import ENGINE, needs_engine_and_key
from rwfix import _page, git, snapshot, ww
from rwfix import fake_engine as reweave_engine

from wiki_weaver import cli, derived, pidlock
from wiki_weaver import dream as dr
from wiki_weaver import result as rs
from wiki_weaver import reweave as rw
from wiki_weaver.rollover import listed_volumes

GRAPH = Path(__file__).resolve().parent.parent / "pipeline" / "dream.dot"
HUBS = (IVO, ROLLOUT, WREN)  # the pages a dream writes, in the order it takes them
PEOPLE = ("asa", "bea", "cal", "dee", "eli", "fay", "gus", "hal", "ida", "jan", "kim")


@pytest.fixture
def w(tmp_path: Path) -> Path:
    return dream_wiki(tmp_path)


def read(w: Path, name: str) -> str:
    return (w / name).read_bytes().decode("utf-8")


def clean(w: Path) -> bool:
    return not git(w, "status", "--porcelain").strip() and not (w / ".wiki" / "work").exists()


def subjects(w: Path, n: int) -> list[str]:
    return git(w, "log", f"-{n}", "--format=%s").splitlines()


def untouched(w: Path) -> dict[str, str]:
    """sha256 of every file a dream must leave as it is: all but the pages it writes, log.md and
    what it keeps for itself."""
    mine = (*HUBS, "log.md", dr.LAST_REL)
    return {
        k: v for k, v in snapshot(w).items() if k not in mine and not k.startswith(dr.STATE_DIR)
    }


def outside(text: str) -> str:
    """A page without what a dream may write on it, worked out here on its own: the two sections
    by their headings, the summaries in its History list, and `sources:`."""
    text = re.sub(
        r"^## (Current state|Turning points).*?(?=^## |\Z)",
        "",
        text,
        flags=re.MULTILINE | re.DOTALL,
    )
    text = re.sub(r"(\(history/\S+\.md\)) \u2014 .*", r"\1", text)
    return re.sub(r"^sources:\n(  - .*\n)*", "", text, flags=re.MULTILINE)


def due(w: Path) -> dict[str, str]:
    """{page: why} from a dry run."""
    data = dream(w, "--dry-run")[1]
    return {d["page"]: d["why"] for d in data["due"]}


def add_people(w: Path, n: int, dreamed: bool = False) -> None:
    """``n`` more pages with no history; with ``dreamed``, every page is as a dream left it and
    only the step across them is owed."""
    lines = ""
    for name in PEOPLE[:n]:
        title = name.title()
        body = (
            f"# {title}\n\n## Current state (as of 2031-03-02)\n\n{title} counts the sensors "
            f"{Q_ROLL}.\n\n## Current work\n\n- **2031-03-02:** {title} counts {Q_ROLL}.\n"
        )
        (w / f"{name}.md").write_text(_page(title, "person", [ORCHARD], body))
        lines += f"- [{title}]({name}.md) \u00b7 2031-03-02 \u00b7 {title} on the count\n"
    idx = w / "index.md"
    idx.write_text(idx.read_text().replace("## People\n\n", "## People\n\n" + lines))
    if dreamed:
        state = dr.read_state(w)
        for name in (*HUBS, *(f"{p}.md" for p in PEOPLE[:n])):
            text = read(w, name)
            state["pages"][name] = dr.page_entry(w, name, text, text, "dream-x")
        dr.write_state(w, {**state, "across_due": True})
    commit(w, "more people")


# ---------------------------------------------------------------- the whole of it


def test_a_dream_end_to_end(w: Path):
    fixed, old, log = untouched(w), {n: read(w, n) for n in HUBS}, read(w, "log.md")
    assert ww("lint", "--wiki", str(w)).returncode == 0
    code, data, out = dream(w)
    assert (code, data["verdict"], data["outcome"]) == (0, "converged", "dreamed"), out
    assert outcomes(data) == dict.fromkeys(HUBS, ("written", "replaced"))
    # one call for the notes on both history files, three a page, one across the pages
    per_page = [f"{step} {page}" for page in HUBS for step in ("story", "now", "compare")]
    assert called(w) == ["notes", *per_page, "across"]
    by_node = {"notes": 1, "story": 3, "now": 3, "compare": 3, "across": 1}
    assert (data["model_calls"], data["model_calls_by_node"]) == (11, by_node)
    assert data["claims"] == {"kept": 3} and data["unsupported_new_claims"] == 0

    # history/, _sources/, the ledger, the lens, corrections, index.md and every other page
    assert untouched(w) == fixed
    assert {"lens.md", "index.md", "decisions.md", V_IVO, f"_sources/{ORCHARD}"} <= set(fixed)
    assert ".wiki/.processed.jsonl" in fixed
    for name in HUBS:
        new, prev = read(w, name), read(w, dr.previous_rel(name))
        assert outside(new) == outside(old[name]) and outside(new) != new
        assert "Seen whole" in derived.current_state(new) and derived.turning_points(new)
        assert derived.current_state(prev) == derived.current_state(old[name])
        assert not derived.turning_points(prev)
    assert f"({V_WREN}) \u2014 What wren-talbot did early on" in read(w, WREN)
    order = [read(w, ROLLOUT).index(f"\n## {h}") for h in ("Current", "Decision", "Turning", "Upd")]
    assert order == sorted(order)  # after the section the lens keeps

    # a commit for the notes, one per page, one across them; log.md only grew
    assert subjects(w, 5) == [
        "dream: across the pages: 1 link(s) added",
        *(f"dream: {n}: story written, now replaced" for n in reversed(HUBS)),
        "dream: notes on 2 history file(s)",
    ]
    said = read(w, "log.md").removeprefix(log.rstrip("\n"))
    assert said != read(w, "log.md") and said.count(data["run_id"]) == 1
    assert all(f"- **{n}**: Turning points written" in said for n in HUBS)
    assert clean(w) and ww("lint", "--wiki", str(w)).returncode == 0
    run = w / ".wiki" / "runs" / data["run_id"]
    assert json.loads((run / "result.json").read_text()) == data and data["kind"] == "dream"
    assert sorted(p.name for p in (run / "compare").iterdir()) == [f"{n[:-3]}-1.json" for n in HUBS]

    code, data, _ = dream(w)  # nothing changed since: nothing is due, and no model is called
    assert (code, data["verdict"], len(calls(w))) == (rs.EXIT_EMPTY, "empty", 11)


# ---------------------------------------------------------------- what is due


def test_a_dry_run_says_what_is_due_and_why_and_calls_no_model(w: Path):
    before = snapshot(w)
    bare = {"ANTHROPIC_API_KEY": "", "PATH": "/usr/bin:/bin"}  # neither the engine nor its key
    code, data, out = dream(w, "--dry-run", env=bare)
    assert (code, data["verdict"]) == (0, "planned"), out
    assert data["due"] == [{"page": n, "why": "never dreamed"} for n in HUBS]
    assert f"{WREN}: never dreamed" in out and "source-" not in out and "decisions.md" not in out
    after = snapshot(w)
    assert after.pop(dr.LAST_REL) and after == before and not calls(w)
    assert data["reason"] == "3 page(s) due, then the step across the pages; nothing was changed"
    _, data, out = dream(w, "--dry-run", "--max-pages", "1", "--no-across", env=bare)
    assert [d["page"] for d in data["due"]] == [IVO] and "and 2 more, over --max-pages 1" in out
    assert data["reason"] == "1 page(s) due; nothing was changed"


def test_only_a_page_that_changed_is_due_again(w: Path):
    assert dream(w, "--no-across")[0] == 0
    assert due(w) == {}
    text = read(w, IVO)  # a hand edit of what the dream wrote is no change of the record
    (w / IVO).write_text(text.replace("Seen whole", "Seen in full"))
    assert due(w) == {}
    more = f"## Current work\n\n- **2031-03-04:** Ivo is at the review {Q_KETTLE}.\n\n"
    (w / IVO).write_text(text.replace("## Current work\n\n", more))
    assert list(due(w)) == [IVO] and due(w)[IVO].startswith("changed since its last dream")
    code, data, _ = dream(w, "--no-across")
    assert code == 0 and list(outcomes(data)) == [IVO] and due(w) == {}
    # named, or all of them, they are taken though nothing changed
    assert list(outcomes(dream(w, "--pages", "wren-talbot", "--no-across")[1])) == [WREN]
    assert "--all" in dream(w, "--all", "--dry-run")[1]["due"][0]["why"]


def test_max_pages_caps_a_run_and_the_next_one_goes_on(w: Path):
    assert list(outcomes(dream(w, "--max-pages", "1", "--no-across")[1])) == [IVO]
    code, data, _ = dream(w, "--max-pages", "9", "--no-across")
    assert code == 0 and list(outcomes(data)) == [ROLLOUT, WREN]


# ---------------------------------------------------------------- notes on history files


def test_notes_are_written_once_and_read_by_every_later_dream(w: Path):
    assert dream(w, "--pages", "ivo", "--no-across")[0] == 0
    notes = snapshot(w, dr.NOTES_DIR)
    assert set(notes) == {dr.notes_rel(V_IVO), dr.notes_rel(V_WREN)}
    assert dream(w, "--all", "--no-across")[0] == 0
    assert len(calls(w, "notes")) == 1 and snapshot(w, dr.NOTES_DIR) == notes
    given = {r["page"]: r["files"]["record.md"] for r in calls(w, "story")}
    assert f"### {V_IVO}\n\nSummary: What ivo did early on" in given[IVO]
    assert f"{V_IVO}: - 2031-01-20: Wren Talbot told Ivo" in given[WREN]


@pytest.mark.parametrize(("mode", "dropped"), [("bad-note-once", 0), ("bad-note", 2)])
def test_a_note_whose_citation_is_not_in_its_file_is_sent_back_once_then_dropped(
    w: Path, mode: str, dropped: int
):
    code, data, _ = dream(w, "--pages", IVO, "--no-across", mode=mode)
    assert code == 0 and data["notes_on_history"]["dropped"] == dropped
    _, again = calls(w, "notes")
    assert "this note ends with no citation" in again["files"]["dream_input.md"]
    text = read(w, dr.notes_rel(V_IVO))
    assert text.count("\n- ") == 2 and "nobody wrote down" not in text


def test_a_history_file_without_notes_holds_its_page_and_no_other(w: Path):
    code, data, _ = dream(w, "--no-across", mode="miss-file")
    assert (code, data["verdict"]) == (rs.EXIT_PARTIAL, "partial") and len(calls(w, "notes")) == 2
    assert outcomes(data)[WREN] == ("held", "held") and outcomes(data)[IVO][1] == "replaced"
    assert V_WREN in data["failed"][0]["reason"] and f"story {WREN}" not in called(w)
    code, data, _ = dream(w, "--no-across")
    assert code == 0 and list(outcomes(data)) == [WREN]
    batch = calls(w, "notes")[-1]["files"]["history_batch.md"]
    assert V_WREN in batch and V_IVO not in batch


def test_notes_from_a_step_that_failed_are_not_kept(w: Path):
    """They are written once: half an answer would stand for good."""
    code, data, _ = dream(w, "--no-across", mode="fail-notes")
    assert code == rs.EXIT_PARTIAL and list(outcomes(data)) == list(HUBS)
    assert outcomes(data)[ROLLOUT] == ("written", "replaced")  # it has no history file
    assert not (w / dr.NOTES_DIR).exists() and "HTTP 529" in data["failed"][0]["reason"]


# ---------------------------------------------------------------- the two sections


NC = "now compare"


@pytest.mark.parametrize(
    ("mode", "now", "why", "steps"),
    [
        ("", "replaced", "It says how it began", NC),
        ("now-bad-once", "replaced", "It says how it began", f"now {NC}"),
        ("now-bad", "held", "checks failed twice", "now now"),
        ("silent-now", "held", "nothing was written", "now now"),
        ("now-same", "kept_old", "it says the same words", "now"),
        ("no-gain", "kept_old", "nothing gained", NC),
        ("no-gain,overtaken", "replaced", "it corrects what no longer held", NC),
        ("lost-once", "replaced", "It says how it began", f"{NC} {NC}"),
        ("lost", "kept_old", "after 3 comparisons: 1 claim(s) lost", f"{NC} {NC} {NC}"),
        ("unsupported-once", "replaced", "It says how it began", f"{NC} {NC}"),
        ("unsupported", "kept_old", "0 claim(s) lost, 1 new claim(s)", f"{NC} {NC} {NC}"),
        ("lost-once,unsupported", "kept_old", "after 3 comparisons", f"{NC} {NC} {NC}"),
        ("missing-once", "replaced", "It says how it began", f"{NC} {NC}"),
        ("junk-compare-once", "replaced", "It says how it began", f"{NC} compare"),
        ("junk-compare", "held", "no usable answer twice", f"{NC} compare"),
    ],
)
def test_what_becomes_of_the_current_state(w: Path, mode: str, now: str, why: str, steps: str):
    old = read(w, WREN)
    code, data, out = dream(w, "--pages", WREN, "--no-across", mode=mode)
    (page,) = data["pages"]
    assert (code, page["status"], page["story"], page["now"]) == (0, "converged", "written", now), (
        out
    )
    assert why in page["now_why"] and " ".join(r["node"] for r in calls(w)[2:]) == steps
    new = read(w, WREN)
    assert (derived.current_state(new) == derived.current_state(old)) is (now != "replaced")
    assert derived.turning_points(new) and outside(new) == outside(old)
    assert clean(w) and WREN not in due(w)
    assert any("Current state left as it was" in x for x in data["warnings"]) is (now == "held")


def test_the_writers_never_see_the_old_sections_and_are_told_what_was_lost(w: Path):
    assert dream(w, "--pages", WREN, "--no-across")[0] == 0
    was = ("Seen whole", "It began there")
    assert all(x in read(w, WREN) for x in was)
    assert dream(w, "--pages", WREN, "--no-across", mode="lost-once")[0] == 0
    run = calls(w)[-1]["run"]
    mine = [r for r in calls(w) if r["run"] == run]
    assert [r["node"] for r in mine] == ["story", *f"{NC} {NC}".split()]
    for r in mine:
        text = "".join(r["files"].values())
        if r["node"] == "compare":  # it alone is shown the old Current state; nobody the story
            assert "# The old section\n\n## Current state (as of 2031-03-04)" in text
            assert was[1] not in text
        elif r is not mine[3]:
            assert not any(x in text for x in was)
    again = mine[3]["files"]["dream_input.md"]  # its own first attempt, and what it lost
    assert "say that the rollout is hers" in again and "sections.md" not in mine[3]["files"]
    first, second = (mine[k]["files"]["dream_input.md"] for k in (2, 4))
    assert "# This is a re-check" not in first and "# The attempt it judged" not in again
    assert "# This is a re-check" in second and "say that the rollout is hers" in second


def test_an_old_claim_whose_quote_stands_goes_back_once_and_then_blocks_nothing(w: Path):
    """The record is partly a digest: a claim it does not bear out may still be so."""
    old = read(w, WREN)
    _, data, _ = dream(w, "--pages", WREN, "--no-across", mode="missing")
    (page,) = data["pages"]
    run = [r for r in calls(w) if r["node"] == "now"]
    assert page["now"] == "replaced" and derived.current_state(read(w, WREN)) != old
    assert len(run) == 2 and "Its quote stands in its source" in run[1]["files"]["dream_input.md"]


def test_a_section_may_be_dated_by_a_record_entry_whose_source_has_no_date(w: Path):
    body = "It stands."
    entry = "- 2031-09-09: moved on"
    assert dr._as_of(w, "2031-09-09", body) != "2031-09-09"
    assert dr._as_of(w, "2031-09-09", body, entry) == "2031-09-09"


def test_the_steps_are_given_the_recent_sources_or_told_there_are_none(w: Path):
    steps = ("story", "now", "compare")
    assert dream(w, "--pages", WREN, "--no-across")[0] == 0
    assert [ORCHARD in r["files"]["recent_sources.md"] for r in calls(w, *steps)] == [True] * 3
    shutil.rmtree(w / "_sources")
    commit(w, "a job without its sources")
    code, data, _ = dream(w, "--pages", WREN, "--no-across")
    assert code == 0 and outcomes(data) == {WREN: ("written", "replaced")}
    assert data["pages"][0]["recent_sources"] is False
    without = calls(w, *steps)[3:]
    assert [r["node"] for r in without] == list(steps)
    for r in without:
        assert "recent_sources.md" not in r["files"]
        assert "Recent source text: none." in r["files"]["dream_input.md"]


@pytest.mark.parametrize(("mode", "now"), [("", "replaced"), ("unsupported", "kept_old")])
def test_a_page_with_no_current_state_gains_one_only_if_every_claim_stands(
    w: Path, mode: str, now: str
):
    (w / IVO).write_text(derived.put(read(w, IVO), state=""))
    commit(w, "no Current state")
    code, data, _ = dream(w, "--pages", IVO, "--no-across", mode=mode)
    assert code == 0 and data["pages"][0]["now"] == now and data["claims"] == {}
    assert bool(derived.current_state(read(w, IVO))) is (now == "replaced")
    assert "The page has none yet" in calls(w, "compare")[0]["files"]["sections.md"]


@pytest.mark.parametrize(
    ("mode", "story", "n"),
    [
        ("story-bad-once", "written", 2),
        ("story-bad", "held", 2),
        ("silent-story", "held", 2),
        ("story-none", "none", 1),
    ],
)
def test_what_becomes_of_the_turning_points(w: Path, mode: str, story: str, n: int):
    assert dream(w, "--pages", WREN, "--no-across")[0] == 0
    had = derived.turning_points(read(w, WREN))
    code, data, _ = dream(w, "--pages", WREN, "--no-across", mode=mode)
    (page,) = data["pages"]
    assert (code, page["story"], page["now"]) == (0, story, "replaced")
    assert len(calls(w, "story")) == 1 + n
    # held: the page keeps those it has; none: they come off
    assert derived.turning_points(read(w, WREN)) == ("" if story == "none" else had)
    assert any("Turning points left as they were" in x for x in data["warnings"]) is (
        story == "held"
    )


def test_no_now_writes_the_story_only(w: Path):
    old = read(w, WREN)
    code, data, _ = dream(w, "--no-now", "--no-across")
    assert code == 0 and set(outcomes(data).values()) == {("written", "kept_old")}
    assert not calls(w, "now", "compare")
    new = read(w, WREN)
    assert derived.current_state(new) == derived.current_state(old) and derived.turning_points(new)
    assert due(w) == {}  # dreamed all the same: --pages or --all does its Current state later


# ---------------------------------------------------------------- a step that fails, or strays


def test_a_page_whose_model_step_fails_stays_as_it_was_and_due(w: Path):
    old = read(w, IVO)
    code, data, _ = dream(w, mode=f"fail-now:{IVO}")
    assert (code, data["verdict"]) == (rs.EXIT_PARTIAL, "partial")
    assert outcomes(data) == {
        IVO: ("held", "held"),
        ROLLOUT: ("written", "replaced"),
        WREN: ("written", "replaced"),
    }
    (failed,) = data["failed"]
    assert failed["source"] == IVO and failed["failure_kind"] == "model_provider_error"
    assert read(w, IVO) == old and clean(w) and list(due(w)) == [IVO]
    code, data, _ = dream(w)
    assert code == 0 and list(outcomes(data)) == [IVO]


@pytest.mark.parametrize(
    ("mode", "why"),
    [("spoil-quote", "verbatim"), ("spoil-page", "would change outside its Current state")],
)
def test_a_page_that_fails_its_last_check_is_put_back_and_the_others_go_on(
    w: Path, mode: str, why: str
):
    """The whole page is checked again before it is committed. Here the comparison changed the
    new section, in the scratch file that carries it, after that section was checked."""
    old = read(w, IVO)
    code, data, _ = dream(w, "--no-across", mode=f"{mode}:{IVO}")
    assert (code, data["verdict"]) == (rs.EXIT_PARTIAL, "partial")
    assert outcomes(data) == {
        IVO: ("held", "held"),
        ROLLOUT: ("written", "replaced"),
        WREN: ("written", "replaced"),
    }
    (failed,) = data["failed"]
    assert failed["source"] == IVO and failed["failure_kind"] == "checks_failed"
    assert "fails its checks" in failed["reason"] and why in failed["reason"]
    assert read(w, IVO) == old and not (w / dr.previous_rel(IVO)).exists()
    assert clean(w) and list(due(w)) == [IVO]


def test_a_provider_that_is_down_ends_the_run_after_three_failures(w: Path):
    add_people(w, 3)
    code, data, _ = dream(w, mode="fail-story")
    assert (code, data["verdict"]) == (rs.EXIT_FAILED, "failed")
    assert len(calls(w, "story")) == 3 and len(data["pages_left"]) == 3
    assert "3 model steps failed in a row" in data["reason"] and "run again" in data["reason"]
    assert len(due(w)) == 6 and clean(w)


def test_what_a_model_step_changes_in_the_wiki_itself_is_put_back(w: Path):
    fixed, old = untouched(w), read(w, WREN)
    code, data, _ = dream(w, "--pages", WREN, "--no-across", mode="edit-pages")
    assert code == 0 and outcomes(data) == {WREN: ("written", "replaced")}
    assert untouched(w) == fixed and outside(read(w, WREN)) == outside(old) and clean(w)


# ---------------------------------------------------------------- undo


def test_undo_puts_a_page_back_and_refuses_once_a_section_changed(w: Path):
    old = read(w, WREN)
    assert dream(w, "--no-across")[0] == 0
    dreamed = read(w, WREN)
    (w / WREN).write_text(dreamed.replace("Seen whole", "Seen by hand"))
    commit(w, "the owner's edit")
    before = snapshot(w)
    code, data, out = dream(w, "--undo", "wren-talbot")
    assert (code, data["verdict"]) == (rs.EXIT_USAGE, "errored") and data["errored"][0][
        "kind"
    ] == "usage"
    assert "changed since the dream" in out and dr.previous_rel(WREN) in out
    assert {**snapshot(w), dr.LAST_REL: ""} == {**before, dr.LAST_REL: ""}  # nothing was written

    (w / WREN).write_text(dreamed)
    commit(w, "taken back")
    code, data, out = dream(w, "--undo", WREN)
    assert (code, data["verdict"], data["undone"]) == (0, "undone", WREN), out
    summary = " \u2014 What wren-talbot did early on"  # of a history file: true either way
    assert read(w, WREN) == old.replace(f"({V_WREN})", f"({V_WREN}){summary}")
    assert subjects(w, 1) == [f"dream: undo {WREN}"] and clean(w) and due(w) == {}
    assert data["model_calls"] == 0 and "Dream undone" in read(w, "log.md")
    code, _, out = dream(w, "--undo", WREN)
    assert code == rs.EXIT_USAGE and "no dream to undo" in out


# ---------------------------------------------------------------- size


def test_a_page_over_the_cap_is_cut_to_fit_and_says_so(w: Path):
    """150,000 characters of its own entries, over nine months."""
    entries = "".join(
        f"- **2030-{m:02d}-{d:02d}:** Wren Talbot walked row {d} {'and wrote it down ' * 28}{Q_ROLL}.\n\n"
        for m in range(4, 13)
        for d in range(1, 29)
    )
    old = read(w, WREN).replace("## Current work\n\n", "## Current work\n\n" + entries)
    (w / WREN).write_text(old)
    commit(w, "a long page")
    code, data, _ = dream(w, "--pages", WREN, "--no-across")
    assert code == 0 and outcomes(data) == {WREN: ("written", "replaced")}
    assert len(entries) > 140_000 and outside(read(w, WREN)) == outside(old)
    for r in calls(w):
        sizes = {n: len(t.encode()) for n, t in r["files"].items()}
        assert max(sizes.values()) <= 100_000 and sum(sizes.values()) <= 220_000, (r["node"], sizes)
        assert max(len(ln) for t in r["files"].values() for ln in t.splitlines()) <= 2_000
    record = calls(w, "story")[0]["files"]["record.md"]
    assert len(record) > 80_000 and all(f"**2030-{m:02d}-" in record for m in range(4, 13))
    (cut,) = [v for k, v in data["pages"][0]["record_cut"].items() if "own entries" in k]
    assert all(0 < kept < found for kept, found in cut.values())
    assert "Cut to fit" in record.split("\n\n")[0] and "Cut to fit" in read(w, "log.md")


def test_a_page_that_leaves_no_room_for_its_record_is_held_with_no_model_call(w: Path):
    long = "".join(f"Wren Talbot walks row {n} {Q_ROLL}.\n\n" for n in range(2_500))
    text = read(w, WREN)
    (w / WREN).write_text(text.replace("## Current work\n", long + "## Current work\n", 1))
    commit(w, "a Current state with no end")
    code, data, _ = dream(w, "--pages", WREN, "--no-across")
    assert (code, data["verdict"]) == (rs.EXIT_FAILED, "failed") and called(w) == ["notes"]
    assert "for its record" in data["failed"][0]["reason"] and clean(w)


def test_a_run_says_which_corrections_did_not_fit(w: Path):
    """The model is told in its input; a person is told in the record and on stderr."""
    for n in range(1, 6):
        note = w / "lens" / "corrections" / f"2031-0{n}-01 c.md"
        note.write_text(f"Fix: number {n}\n" + "x " * 9_000)
    commit(w, "long corrections")
    for args in (("--dry-run",), ("--pages", WREN, "--no-across")):
        code, data, out = dream(w, *args)
        (said,) = [x for x in data["warnings"] if "corrections" in x]
        assert code == 0 and said in out
        assert "2031-01-01 c.md" in said and "2031-05-01 c.md" not in said
    given = calls(w, "story")[0]["files"]["dream_input.md"]
    assert "number 5" in given and "number 1\n" not in given


def test_a_lens_too_long_to_read_beside_the_rest_is_refused_at_the_start(w: Path):
    """It cannot be cut, and with it no second attempt would fit: a run would stop half way."""
    lens = w / "lens.md"
    lens.write_text(lens.read_text() + "\n## Notes\n\n" + "a line of the lens\n" * 3_300)
    commit(w, "a long lens")
    for args in (("--dry-run",), ()):
        code, data, out = dream(w, *args)
        assert code == rs.EXIT_ERRORED and data["errored"][0]["kind"] == "preflight"
        assert "lens.md is 6" in data["reason"] and "at most 60,000" in out and not calls(w)
    assert clean(w)


# ---------------------------------------------------------------- across the pages


def related(w: Path, name: str) -> list[str]:
    return re.findall(r"^Related: \[\[(.+?)\]\] \(.+\)$", read(w, name), re.MULTILINE)


def test_links_are_capped_and_everything_else_is_only_proposed(w: Path):
    add_people(w, 11, dreamed=True)
    pages = [*HUBS, *(f"{p}.md" for p in PEOPLE)]
    old = {n: read(w, n) for n in pages}
    fixed = {k: v for k, v in untouched(w).items() if k not in pages}
    code, data, out = dream(w, mode="all-links")
    assert (code, called(w)) == (0, ["across"]), out  # no page was due
    assert "0 of 0" not in data["reason"] and "60 link(s) added" in data["reason"]
    assert {len(related(w, n)) for n in pages} == {0, 5}  # five a page, sixty in all
    assert sum(len(related(w, n)) for n in pages) == 60 == data["across"]["links_added"]
    for n in pages:  # and that is all that changed on them
        kept = re.sub(r"\n\nRelated: .*", "", read(w, n))
        assert kept.split() == old[n].split() and outside(read(w, n)) == outside(old[n])
    assert {k: v for k, v in untouched(w).items() if k not in pages} == fixed
    assert not (w / "pia-lund.md").exists() and ww("lint", "--wiki", str(w)).returncode == 0

    made = json.loads(read(w, dr.PROPOSALS_REL))
    assert (len(made["links"]), len(made["contradictions"]), len(made["missing_pages"])) == (
        182,
        1,
        1,
    )
    (dropped,) = made["dropped"]  # what it quotes is on no page
    assert dropped["kind"] == "contradictions" and "is not on" in dropped["why"]
    text = read(w, dr.PROPOSALS_MD_REL)
    assert "**the rollout**" in text and "**Pia Lund**" in text and "nobody said this" not in text
    assert subjects(w, 1) == ["dream: across the pages: 60 link(s) added"] and clean(w)
    assert dream(w)[0] == rs.EXIT_EMPTY


def test_one_page_that_cannot_be_read_stops_nothing(w: Path):
    (w / IVO).write_bytes((w / IVO).read_bytes() + b"\n- caf\xe9\n")
    commit(w, "a page that is not UTF-8")
    was = (w / IVO).read_bytes()
    code, data, out = dream(w, mode="all-links")
    assert (code, data["outcome"]) == (0, "dreamed"), out
    assert [d["page"] for d in data["unfit"]] == [IVO] and (w / IVO).read_bytes() == was
    assert sorted(data["across"]["pages_linked"]) == [ROLLOUT, WREN] and clean(w)


def test_the_step_across_the_pages_stays_owed_until_it_has_an_answer(w: Path):
    assert dream(w, "--no-across")[0] == 0 and not calls(w, "across")
    code, data, _ = dream(w, mode="junk-across")
    assert (code, data["verdict"], len(calls(w, "across"))) == (rs.EXIT_FAILED, "failed", 2)
    assert "not valid JSON" in data["reason"] and not (w / dr.PROPOSALS_REL).exists()
    assert "then the step across the pages" in dream(w, "--dry-run")[1]["reason"]
    code, data, _ = dream(w)
    assert (code, data["verdict"], data["pages"]) == (0, "converged", []) and related(w, WREN) == [
        "ivo"
    ]
    # a later dream of the page keeps the link under the section it writes anew
    assert dream(w, "--pages", WREN, "--no-across")[0] == 0 and related(w, WREN) == ["ivo"]


# ---------------------------------------------------------------- roll-over after a dream


def test_a_dreamed_page_rolls_over_whole_and_its_new_volume_makes_it_due(w: Path):
    more = "".join(
        f"- **2031-02-{d:02d}:** Wren Talbot walked row {d} {Q_ROLL}.\n\n"
        for d in range(20, 10, -1)
    )
    (w / WREN).write_text(read(w, WREN).replace("## Commitments\n", more + "## Commitments\n"))
    commit(w, "a longer page")
    assert dream(w, "--no-across")[0] == 0
    before = read(w, WREN)
    r = ww("rollover", "--wiki", str(w), "--budget", "person=700")
    after = read(w, WREN)
    assert r.returncode == 0 and after != before and "Turning points" not in r.stdout, r.stderr
    assert derived.turning_points(after) == derived.turning_points(before)
    assert derived.current_state(after) == derived.current_state(before)
    assert f"({V_WREN}) \u2014 What wren-talbot did early on" in after
    assert ww("lint", "--wiki", str(w)).returncode == 0
    assert due(w)[WREN].startswith("new history file(s) since its last dream")
    assert dream(w, "--no-across")[0] == 0
    batch = calls(w, "notes")[-1]["files"]["history_batch.md"]
    new = set(listed_volumes(after)) - {V_WREN}
    assert new and set(re.findall(r"^----- (\S+) BEGINS", batch, re.MULTILINE)) == new
    assert read(w, WREN).count(" \u2014 What wren-talbot did early on") == 1 + len(new)


# ---------------------------------------------------------------- stopped, killed, passes


def test_a_correction_after_a_dream_reaches_turning_points_and_not_the_summaries(w: Path):
    """Turning points are claims like any other, so a correction edits them. A summary is free
    text in a list only code writes: a reweave that took it for a line to edit would be sent
    back for it, and held if it did edit it."""
    env = reweave_engine(w.parent)
    assert ww("reweave", "--wiki", str(w), "--mark-applied", env=env).returncode == 0
    said = "Wren asked about the soil, with no reply"
    (w / WREN).write_text(dr.set_summaries(read(w, WREN), {V_WREN: said}))
    story = f"## Turning points\n\n- 2031-03-02: He took it on; no reply recorded {Q_FIRM}\n"
    (w / IVO).write_text(derived.put(read(w, IVO), story=story))
    commit(w, "two pages as a dream leaves them")
    (w / "lens" / "corrections" / "silence.md").write_text(
        "What's wrong: person pages say someone did not reply.\nFix: remove those remarks.\n"
        "Why: silence is not information about a person.\nScope: person pages\n"
    )
    r = ww("reweave", "--wiki", str(w), "--yes", env=env)
    data = json.loads((w / rw.LAST_REL).read_text())
    assert (r.returncode, data["outcome"]) == (0, "applied"), r.stderr
    assert sorted(data["pages_edited"]) == [IVO, WREN] and data["model_calls_by_node"]["edit"] == 1
    assert f"({V_WREN}) \u2014 {said}\n" in read(w, WREN)
    assert f"- 2031-03-02: He took it on {Q_FIRM}\n" in derived.turning_points(read(w, IVO))
    assert "no reply recorded" not in read(w, WREN) + read(w, IVO)


def test_a_run_killed_outright_is_taken_up_at_the_next_due_page(w: Path):
    old = read(w, ROLLOUT)
    code, data, _ = dream(w, mode=f"kill-in-now:{ROLLOUT}")
    assert code == -signal.SIGKILL and data["status"] == "in_progress"
    assert (w / ".wiki" / "work" / "journal.json").exists()
    code, data, out = dream(w)
    assert code == 0 and "recovered interrupted dream" in out, out
    assert list(outcomes(data)) == [ROLLOUT, WREN] and len(calls(w, "notes")) == 1
    assert any("did not finish" in x for x in data["warnings"])
    assert outside(read(w, ROLLOUT)) == outside(old) and clean(w)


def test_an_ingest_after_a_killed_dream_puts_the_wiki_back_first(w: Path):
    was = {n: read(w, n) for n in HUBS}
    assert dream(w, "--pages", WREN, mode="kill-in-now")[0] == -signal.SIGKILL
    r = ww("ingest", "--wiki", str(w), env=reweave_engine(w.parent))
    assert r.returncode == rs.EXIT_EMPTY and "recovered interrupted dream" in r.stderr, r.stderr
    assert {n: read(w, n) for n in HUBS} == was and clean(w)
    assert not (w / ".wiki" / "work").exists()


def test_a_run_told_to_stop_puts_back_the_page_in_flight_and_records_it(w: Path):
    old = read(w, ROLLOUT)
    code, data, out = dream(w, mode=f"term-in-now:{ROLLOUT}")
    assert (code, data["status"], data["verdict"]) == (rs.EXIT_ERRORED, "final", "errored"), out
    assert data["errored"][0]["kind"] == "interrupted" and "SIGTERM" in data["reason"]
    assert outcomes(data) == {IVO: ("written", "replaced")}
    assert data["pages_left"] == [ROLLOUT, WREN] and read(w, ROLLOUT) == old
    assert clean(w) and not pidlock.is_held(pidlock.lock_path(w))
    assert list(outcomes(dream(w)[1])) == [ROLLOUT, WREN]


def test_a_step_that_breaks_stops_the_run_and_says_which(w: Path):
    old = read(w, IVO)
    code, data, _ = dream(w, env={"WW_FAKE_FAIL_AT": "dr_page_commit"})
    (error,) = data["errored"]
    assert code == rs.EXIT_ERRORED and error["kind"] == "engine"
    assert "dr_page_commit" in error["reason"] and read(w, IVO) == old and clean(w)


def in_process(w: Path, mp: pytest.MonkeyPatch, *args: str) -> tuple[int, dict]:
    a = cli.build_parser().parse_args(["dream", "--wiki", str(w), *args])
    code = a.func(a)
    return code, json.loads((w / dr.LAST_REL).read_text())


def test_a_run_makes_as_many_passes_as_its_pages_need(w: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(dr, "PAGES_PER_PASS", 1)
    for k, v in fake_engine(w.parent).items():
        monkeypatch.setenv(k, v)
    code, data = in_process(w, monkeypatch)
    assert (code, data["verdict"], data["passes"]) == (0, "converged", 3)
    assert list(outcomes(data)) == list(HUBS) and data["model_calls"] == len(calls(w)) == 11
    assert read(w, "log.md").count(data["run_id"]) == 1 and clean(w)


def test_a_pass_fits_the_engines_bound_on_steps():
    """dot-runner stops a run after 50 steps per node of its graph."""
    ns = nodes(GRAPH)
    most = 8 + 5 * dr.BATCHES_PER_PASS + dr.PAGE_STEPS * dr.PAGES_PER_PASS + 5 * dr.GROUPS_MAX
    assert most <= 50 * len(ns)
    prompts = {n: a["prompt"] for n, a in ns.items() if a.get("shape") == "box"}
    assert set(prompts) == set(dr.MODEL_STEPS)
    for n, prompt in prompts.items():
        out = dr.OUT_JSON if n in ("compare", "across") else dr.OUT_MD
        assert f"Read .wiki/work/{dr.INPUT}" in prompt and f"to .wiki/work/{out}." in prompt
    assert f".wiki/work/{dr.BATCH}" in prompts["notes"]


# ---------------------------------------------------------------- exit codes


def test_what_is_refused_before_the_wiki_is_touched(w: Path, tmp_path: Path):
    assert ww("dream", "--wiki", str(tmp_path / "missing")).returncode == rs.EXIT_ERRORED
    before = snapshot(w)
    for args in (
        ("--undo", WREN, "--dry-run"),
        ("--pages", WREN, "--all"),
        ("--pages", " , "),
        ("--max-pages", "0"),
        ("--pages", "nobody"),
        ("--pages", "decisions"),
        ("--pages", "source-2031-03-02-orchard-sync"),
        ("--pages", "../lens"),
        ("--undo", "nobody"),
        ("--undo", "../lens"),
    ):
        assert dream(w, *args)[0] == rs.EXIT_USAGE, args
    code, data, _ = dream(w, env={"ANTHROPIC_API_KEY": ""})
    assert code == rs.EXIT_ERRORED and data["errored"][0]["kind"] == "preflight"
    after = snapshot(w)
    assert after.pop(dr.LAST_REL) and after == before and not calls(w)
    (w / IVO).unlink()
    commit(w, "a job that carries part of the wiki")
    code, data, _ = dream(w)
    assert code == rs.EXIT_ERRORED and "whole wiki" in data["reason"] and not calls(w)


def test_exit_75_while_another_run_holds_the_wiki(w: Path):
    hold = (
        "import sys, time; from pathlib import Path; from wiki_weaver import pidlock;"
        "print(pidlock.acquire(Path(sys.argv[1])), flush=True); time.sleep(30)"
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", hold, str(pidlock.lock_path(w))], stdout=subprocess.PIPE, text=True
    )
    try:
        assert holder.stdout and holder.stdout.readline().strip() == "True"
        assert dream(w)[0] == dream(w, "--dry-run")[0] == rs.EXIT_LOCKED
    finally:
        holder.kill()
        holder.wait()
    assert not calls(w)


# ---------------------------------------------------------------- the real engine


@needs_engine_and_key
def test_passes_on_the_real_engine(w: Path, monkeypatch: pytest.MonkeyPatch):
    """dot-runner itself, twice, with no model call: every history file has its notes, and no
    page has room for its record, so each is held before its first model step."""
    for vol in (V_IVO, V_WREN):
        (w / dr.NOTES_DIR).mkdir(parents=True, exist_ok=True)
        (w / dr.notes_rel(vol)).write_text(dr.render_notes(vol, dr.Notes("What it covers")))
    long = "".join(f"It is on row {n} {Q_ROLL}.\n\n" for n in range(2_800))
    for name in HUBS:
        old = derived.current_state(read(w, name))
        (w / name).write_text(read(w, name).replace(old, old + long))
    commit(w, "no room")
    monkeypatch.setattr(dr, "PAGES_PER_PASS", 2)
    monkeypatch.setenv("PATH", f"{Path(str(ENGINE)).parent}{os.pathsep}{os.environ['PATH']}")
    code, data = in_process(w, monkeypatch, "--no-across")
    assert (code, data["verdict"], data["model_calls"]) == (rs.EXIT_FAILED, "failed", 0), data
    assert outcomes(data) == dict.fromkeys(HUBS[:2], ("held", "held"))
    assert "got nothing done" in data["reason"] and data["pages_left"] == [WREN] and clean(w)


__all__ = ["KETTLE"]

"""`## Turning points`, the section `wiki-weaver dream` writes, is outside the record: roll-over
neither counts nor moves it, the page checks accept it on any page type, and ingest never shows
it to its writer and puts it back as it was. The History list may carry a summary beside each
volume, and roll-over keeps it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_rollover_step import begin, git
from test_steps import ORCHARD, cite, page, step

from wiki_weaver import checks as ck
from wiki_weaver import derived, rollover
from wiki_weaver.lens import parse_page_types

QUOTE = "the sensors are installed in the north block"
FILLER = "Nothing in the notes says who checked the install or when. "
STORY = (
    "## Turning points\n\n"
    f'- 2030-11: the rollout moved from the south block to the north [s1: "{QUOTE}"]\n'
    f'- 2031-01-05: the frost date was wrong, and the plan with it [s2: "{QUOTE}"]\n\n'
)
STATE = f'## Current state (as of 2031-01-20)\n\nOn track [s1: "{QUOTE}"].\n\n'
KEPT = f'## Decision list\n\n- 2031-01-02 \u00b7 north first \u00b7 in force [s1: "{QUOTE}"]\n\n'


def entry(day: int) -> str:
    return f'- **2031-01-{day:02d} (orchard chat):** progress [s{day}: "{QUOTE}"]. {FILLER * 4}\n\n'


def hub(story: str = STORY, days: range = range(1, 21), history: str = "", kept: str = "") -> str:
    return (
        "---\ntitle: Orchard rollout\ntype: topics\nsources:\n"
        + "".join(f"  - chat-{d:02d}.md\n" for d in range(1, 21))
        + "last_updated: 2031-01-20\n---\n\n# Orchard rollout\n\n"
        + STATE
        + kept
        + story
        + "## Updates\n\n"
        + "".join(entry(d) for d in reversed(days))
        + history
    )


def roll(text: str, budget: int = 3000, taken: frozenset[str] = frozenset()):
    return rollover.plan_rollover(
        "orchard-rollout.md",
        text,
        budget=budget,
        keep_headings={"Updates"},
        known={d: f"chat-{d:02d}.md" for d in range(1, 21)},
        taken=set(taken),
        today="2031-02-01",
    )


# ---------------------------------------------------------------- roll-over


def test_rollover_neither_counts_nor_moves_turning_points():
    bare, dreamed = roll(hub(story="")), roll(hub())
    assert bare is not None and dreamed is not None
    # the section holds the page's oldest dates, and is not one of its entries
    assert dreamed.record_before == bare.record_before
    assert [p for p, _ in dreamed.volumes] == [p for p, _ in bare.volumes]
    assert dreamed.moved_entries == bare.moved_entries
    assert STORY in dreamed.hub_text
    assert not any("Turning points" in t or "south block" in t for _, t in dreamed.volumes)
    # alone, it can never put a page over its budget
    assert roll(hub(story=STORY * 1 + "- 2030: x\n" * 900, days=range(19, 21)), 3000) is None


def test_a_history_item_may_carry_a_summary_and_a_later_roll_keeps_it():
    first = roll(hub(days=range(1, 11)))
    assert first is not None
    (vol, _), *_ = first.volumes
    line = next(ln for ln in first.hub_text.splitlines() if f"({vol})" in ln)
    with_summary = first.hub_text.replace(line, line + " \u2014 The first weeks: wiring and frost.")
    assert rollover.listed_volumes(with_summary) == rollover.listed_volumes(first.hub_text)
    assert rollover.has_history(with_summary)
    # ten more days arrive, and the page rolls again: no refusal, and the summary stands
    grown = with_summary.replace(
        "## Updates\n\n", "## Updates\n\n" + "".join(map(entry, range(11, 21)))
    )
    again = roll(grown, taken=frozenset(p for p, _ in first.volumes))
    assert again is not None and again.volumes
    assert line + " \u2014 The first weeks: wiring and frost." in again.hub_text.splitlines()
    assert set(rollover.listed_volumes(again.hub_text)) == {
        *rollover.listed_volumes(first.hub_text),
        *(p for p, _ in again.volumes),
    }


def test_a_history_line_that_only_looks_like_an_item_is_still_refused():
    first = roll(hub())
    assert first is not None
    bad = first.hub_text.rstrip("\n") + " and a remark without its dash\n"
    grown = bad.replace("## Updates\n\n", "## Updates\n\n" + "".join(map(entry, range(1, 21))))
    with pytest.raises(rollover.RolloverRefused):
        roll(grown)


# ---------------------------------------------------------------- the page checks

LENS = (
    "## Page types\n- topics: subjects\n  Sections: Updates\n- people: persons\n  Sections: Work\n"
)


def test_the_heading_set_check_accepts_it_on_any_page_type():
    types = parse_page_types(LENS)
    before = hub(story="")
    assert ck.check_section_headings("p.md", before, hub(), types) == []
    assert ck.check_section_headings("p.md", None, hub(), types) == []
    person = hub().replace("type: topics", "type: person").replace("## Updates", "## Work")
    assert ck.check_section_headings("p.md", None, person, types) == []
    named = hub(story=STORY.replace("## Turning points", "## Turning points of the year"))
    assert len(ck.check_section_headings("p.md", before, named, types)) == 1


def test_the_loss_guard_ignores_it():
    long = STORY + "".join(f'- 2030-{m:02d}: step {m} [s1: "{QUOTE}"]\n' for m in range(1, 13))
    before, after = hub(story=long + "\n", days=range(1, 4)), hub(story="", days=range(1, 4))
    assert ck.check_content_loss("p.md", before, after) == []
    assert ck.check_content_loss("p.md", after, before) == []
    # the record is guarded as before
    assert ck.check_content_loss("p.md", before, hub(story=long + "\n", days=range(1, 2)))


def test_lint_passes_a_dreamed_page(tmp_path: Path):
    said = {d: (f"chat-{d:02d}.md", f"Wren: {QUOTE}, she said.") for d in range(1, 21)}
    (tmp_path / "history").mkdir()
    (tmp_path / "history" / "a.md").write_text("x")
    item = "- [2030-01-01 to 2030-02-01 \u00b7 3 entries](history/a.md) \u2014 The first weeks.\n"
    text = hub(kept=KEPT, history="## History\n" + item)
    assert ck.lint_page("p.md", text, tmp_path, said) == []
    # also on a page with no Current state, where it is the first section
    assert ck.lint_page("p.md", text.replace(STATE, ""), tmp_path, said) == []


# ---------------------------------------------------------------- taking it off, putting it on


@pytest.mark.parametrize("kept", ["", KEPT])
def test_a_section_goes_after_current_state_and_the_kept_sections(kept: str):
    names = ["Decision list"]
    bare = hub(story="", kept=kept)
    dreamed = derived.put(bare, story=STORY, kept=names)
    assert dreamed == hub(kept=kept)
    assert derived.turning_points(dreamed) == STORY and derived.current_state(dreamed) == STATE
    assert derived.put(dreamed, story=STORY, kept=names) == dreamed  # already there: as it was
    assert derived.put(dreamed, story="", kept=names) == bare  # off again, byte for byte
    assert derived.without(dreamed) == bare.replace(STATE, "")


def test_a_page_with_no_current_state_and_one_that_ends_with_it():
    fm = "---\ntitle: X\n---\n\n"
    page_ = fm + "# X\n\n## Updates\n\n- a\n"
    assert derived.put(page_, story=STORY) == fm + "# X\n\n" + STORY + "## Updates\n\n- a\n"
    both = derived.put(derived.put(page_, story=STORY), state=STATE)
    assert both == fm + "# X\n\n" + STATE + STORY + "## Updates\n\n- a\n"
    last = fm + "# X\n\n" + STATE.rstrip("\n") + "\n"
    dreamed = derived.put(last, story=STORY.rstrip("\n") + "\n")
    assert dreamed == fm + "# X\n\n" + STATE + STORY.rstrip("\n") + "\n"
    assert derived.put(dreamed, state=STATE.rstrip("\n") + "\n", story="") == last


# ---------------------------------------------------------------- ingest

ROLLOUT = "orchard-rollout.md"


def ingest_up_to_the_writer(corpus: Path, tmp_path: Path, text: str) -> str:
    """The rollout page as ``text``, committed; the next source up to its writer. Returns
    pages.md: what the writer is shown."""
    (corpus / ROLLOUT).write_text(text)
    rows = [
        {"source": f"chat-{d:02d}.md", "source_id": d, "hash": f"seed-{d}", "converged": True}
        for d in range(1, 21)
    ]
    ledger = corpus / ".wiki" / ".processed.jsonl"
    ledger.write_text("".join(json.dumps(r) + "\n" for r in rows))
    git(corpus, "add", "-A")
    git(corpus, "commit", "-qm", "a dreamed page")
    begin(corpus, tmp_path, ["orchard-rollout"])
    assert step(corpus, "page_select") == (0, "ok")
    q = cite(corpus, "The orchard sensor rollout ships on Friday")
    summary = json.loads((corpus / ".wiki/work/current.json").read_text())["summary_page"]
    (corpus / summary).write_text(page("Orchard Sync", [ORCHARD], f"- Rollout Friday {q}\n"))
    return (corpus / ".wiki/work/pages.md").read_text()


def news(corpus: Path) -> str:
    q = cite(corpus, "The orchard sensor rollout ships on Friday")
    return f"- **2031-03-02 (Orchard Sync):** the rollout ships on Friday {q}.\n\n"


def with_news(corpus: Path, text: str) -> str:
    return text.replace("## Updates\n\n", "## Updates\n\n" + news(corpus)).replace(
        "  - chat-01.md\n", f'  - chat-01.md\n  - "{ORCHARD}"\n'
    )


def findings(corpus: Path) -> str:
    return (corpus / ".wiki/work/findings.md").read_text()


SMALL = hub(days=range(1, 4), kept="")


@pytest.mark.parametrize("history", ["", "history"])
def test_the_writer_is_not_shown_it(corpus: Path, tmp_path: Path, history: str):
    text = SMALL
    if history:  # a page with volumes is shown its Current state, and still not this
        item = "- [2030-01-01 to 2030-02-01 \u00b7 3 entries](history/orchard-rollout--x.md)"
        text = SMALL + f"## History\n{item} \u2014 The first weeks.\n"
    shown = ingest_up_to_the_writer(corpus, tmp_path, text)
    assert "Turning points" not in shown and "south block" not in shown
    assert ("## Current state (as of 2031-01-20)" in shown) is bool(history)
    assert (corpus / ROLLOUT).read_text() == text  # the live page keeps it


def test_it_comes_back_when_the_writer_rewrites_the_page_without_it(corpus: Path, tmp_path: Path):
    ingest_up_to_the_writer(corpus, tmp_path, SMALL)
    fresh = STATE.replace("On track", "On track for Friday")
    written = with_news(corpus, derived.put(SMALL, state=fresh, story=""))
    (corpus / ROLLOUT).write_text(written)
    assert step(corpus, "checks") == (0, "pass"), findings(corpus)
    now = (corpus / ROLLOUT).read_text()
    assert now == derived.put(written, story=STORY) and STORY in now
    assert now.index(fresh) < now.index(STORY) < now.index("## Updates")
    assert step(corpus, "commit", str(tmp_path / "run")) == (0, "next")
    assert not git(corpus, "status", "--porcelain").strip()


def test_it_is_left_alone_when_the_writer_edits_in_place(corpus: Path, tmp_path: Path):
    ingest_up_to_the_writer(corpus, tmp_path, SMALL)
    written = with_news(corpus, SMALL)
    (corpus / ROLLOUT).write_text(written)
    assert step(corpus, "checks") == (0, "pass"), findings(corpus)
    assert (corpus / ROLLOUT).read_text() == written


def test_a_page_the_writer_leaves_alone_is_not_touched(corpus: Path, tmp_path: Path):
    ingest_up_to_the_writer(corpus, tmp_path, SMALL)
    before = (corpus / ROLLOUT).read_bytes()
    assert step(corpus, "checks") == (0, "pass")
    assert (corpus / ROLLOUT).read_bytes() == before
    assert step(corpus, "commit", str(tmp_path / "run")) == (0, "next")
    row = json.loads((corpus / ".wiki/.processed.jsonl").read_text().splitlines()[-1])
    assert row["converged"] and ROLLOUT not in row["pages_touched"]


def test_what_a_writer_adds_to_it_goes_back_to_the_writer(corpus: Path, tmp_path: Path):
    """The section comes back as it was, so a line the writer put there would be lost: it is
    told to put it in the page's own sections."""
    ingest_up_to_the_writer(corpus, tmp_path, SMALL)
    added = news(corpus).strip()
    text = with_news(corpus, SMALL).replace(news(corpus), "")
    (corpus / ROLLOUT).write_text(text.replace("## Updates\n", added + "\n\n## Updates\n"))
    assert step(corpus, "checks") == (0, "rewrite")
    assert "Turning points" in findings(corpus) and "2031-03-02 (Orchard Sync)" in findings(corpus)
    assert derived.turning_points((corpus / ROLLOUT).read_text()) == STORY
    assert step(corpus, "write_guard") == (0, "ok")
    (corpus / ROLLOUT).write_text(with_news(corpus, SMALL))
    assert step(corpus, "checks") == (0, "pass"), findings(corpus)


def test_a_writer_may_not_start_one(corpus: Path, tmp_path: Path):
    ingest_up_to_the_writer(corpus, tmp_path, hub(story="", days=range(1, 4)))
    mine = "## Turning points\n\n" + news(corpus)
    text = with_news(corpus, hub(story="", days=range(1, 4))).replace(news(corpus), "")
    (corpus / ROLLOUT).write_text(text.replace("## Updates\n", mine + "## Updates\n"))
    assert step(corpus, "checks") == (0, "rewrite")
    assert "Turning points" not in (corpus / ROLLOUT).read_text()
    assert ck.check_kind(findings(corpus).splitlines()[-1]) == "turning_points"

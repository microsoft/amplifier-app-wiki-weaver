"""wiki_weaver.dream, the deterministic core of `wiki-weaver dream`: which pages are due, notes on
history files, a page's record and its caps, the checks on each model answer, writing a page,
undoing it, and the proposals across pages. No engine and no model."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from drfix import (
    IVO,
    Q_CLAY,
    Q_FIRM,
    Q_KETTLE,
    Q_ROLL,
    Q_SOIL,
    ROLLOUT,
    SOIL,
    V_IVO,
    V_WREN,
    WREN,
    dream_wiki,
)

from wiki_weaver import checks as ck
from wiki_weaver import derived
from wiki_weaver import dream as dr
from wiki_weaver import reweave as rw
from wiki_weaver.rollover import listed_volumes


@pytest.fixture
def w(tmp_path: Path) -> Path:
    return dream_wiki(tmp_path)


def pages(rows: list[dict]) -> list[str]:
    return [r["page"] for r in rows]


def note(w: Path, vol: str, *lines: str, summary: str = "What it covers") -> None:
    p = w / dr.notes_rel(vol)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(dr.render_notes(vol, dr.Notes(summary, list(lines))))


def mark_dreamed(w: Path, name: str) -> None:
    state = dr.read_state(w)
    text = dr.page_text(w, name)
    state["pages"][name] = dr.page_entry(w, name, text, text, "dream-x")
    dr.write_state(w, state)


STORY = f"## Turning points\n\n- 2031-02: the pear rows came first {Q_CLAY}\n"
NOW = f"## Current state (as of 2031-03-04)\n\nThe orchard ships on Friday {Q_ROLL}.\n"


# ---------------------------------------------------------------- independence


def test_it_is_no_reweave_planner_and_ingest_does_not_know_it():
    assert [p.name for p in rw.PLANNERS] == ["lens", "corrections"]
    root = Path(dr.__file__).parent
    for name in ("reweave.py", "reweave_steps.py", "lists.py", "rollover.py", "derived.py"):
        assert (
            "import dream" not in (root / name).read_text()
            and "dream_steps" not in (root / name).read_text()
        ), name
    dot = (root.parent / "pipeline" / "ingest.dot").read_text()
    assert "dream" not in dot and " dr_" not in dot


def test_the_code_and_the_instructions_agree_on_the_statuses():
    """data/dream/compare.md is written apart from the code: a status it adds would have every
    answer that uses it refused."""
    shape = dr.instructions("compare").split('"status": "', 1)[1].split('"', 1)[0]
    assert {s.strip() for s in shape.split("|")} == set(dr.STATUSES)


# ---------------------------------------------------------------- what is due


def test_every_hub_page_is_due_until_it_is_dreamed(w: Path):
    due, wrong = dr.due_pages(w)
    assert pages(due) == [IVO, ROLLOUT, WREN] and wrong == []  # no source page, no decisions
    assert {d["why"] for d in due} == {"never dreamed"}
    mark_dreamed(w, IVO)
    assert pages(dr.due_pages(w)[0]) == [ROLLOUT, WREN]


def test_only_a_change_outside_the_two_sections_makes_a_page_due(w: Path):
    mark_dreamed(w, WREN)
    page = dr.page_text(w, WREN)
    (w / WREN).write_text(derived.put(page, state=NOW, story=STORY))
    assert WREN not in pages(dr.due_pages(w)[0])
    (w / WREN).write_text(page.replace("she asked Ivo", "she asked Ivo again"))
    (row,) = [d for d in dr.due_pages(w)[0] if d["page"] == WREN]
    assert row["why"].startswith("changed since its last dream (")
    (w / WREN).write_text(page)
    vol = "history/wren-talbot--2031-03-01--2031-03-02.md"
    (w / vol).write_text("## Current work\n\n- x\n")
    (row,) = [d for d in dr.due_pages(w)[0] if d["page"] == WREN]
    assert "new history file(s)" in row["why"] and vol in row["why"]


def test_named_pages_and_every_page_are_taken_though_nothing_changed(w: Path):
    for name in (WREN, IVO, ROLLOUT):
        mark_dreamed(w, name)
    assert dr.due_pages(w) == ([], [])
    due, _ = dr.due_pages(w, ["ivo", " wren-talbot.md "])
    assert sorted(pages(due)) == [IVO, WREN] and "--pages" in due[0]["why"]
    assert len(dr.due_pages(w, every=True)[0]) == 3
    for bad in ("source-2031-03-02-orchard-sync", "decisions", "index", "nowhere", "../x"):
        with pytest.raises(dr.Refused):
            dr.due_pages(w, [IVO, bad])


def test_a_page_that_cannot_be_read_apart_is_named_not_dreamed(w: Path):
    (w / IVO).write_text((w / IVO).read_text() + "\n```\nnever closed\n")
    (w / ROLLOUT).write_bytes(b"---\ntitle: x\n---\n\xff\xfe")
    due, wrong = dr.due_pages(w)
    assert pages(due) == [WREN] and pages(wrong) == [IVO, ROLLOUT]
    assert "never closes" in wrong[0]["why"] and "UTF-8" in wrong[1]["why"]


@pytest.mark.parametrize(
    "line", ["Sections: Turning points \u00b7 Updates", "Keep: turning points"]
)
def test_a_section_the_lens_calls_turning_points_is_never_replaced(w: Path, line: str):
    """There it is the page's record, and a dream that wrote its own would lose it."""
    lens = w / "lens.md"
    last = "  Sections: Current work \u00b7 Commitments\n"  # of the people type: a later line wins
    assert last in lens.read_text()
    lens.write_text(lens.read_text().replace(last, f"{last}  {line}\n"))
    due, wrong = dr.due_pages(w)
    assert pages(due) == [ROLLOUT] and pages(wrong) == [IVO, WREN]
    assert "Turning points" in wrong[0]["why"] and "of its own" in wrong[0]["why"]
    with pytest.raises(dr.Refused, match="of its own"):
        dr.due_pages(w, [WREN])


def test_a_state_file_that_cannot_be_read_is_not_taken_for_empty(w: Path):
    (w / dr.STATE_REL).parent.mkdir(parents=True)
    (w / dr.STATE_REL).write_text("{ not json")
    with pytest.raises(dr.Refused, match="delete it"):
        dr.due_pages(w)


# ---------------------------------------------------------------- notes


def test_notes_are_read_per_file_and_only_what_the_file_holds_stands(w: Path):
    text = (
        f"```\n### {V_IVO}\nSummary: Ivo's first weeks, see [[ivo]] [draft]\n"
        f"- 2031-01-05: Ivo kept the soil records {Q_SOIL}\n"
        f"- 2031-01-20: Wren Talbot said wait\n  for the pear rows {Q_CLAY}\n"
        '- 2031-01-20: made up [s3: "words nobody ever said at all"]\n'
        f"- 2031-01-20: another file's quote {Q_ROLL}\n"
        "- 2031-01-21: a bare one [s3]\n"
        "- undated: nothing quoted [no citation]\n"
        "- 2031-01-22: nothing said about its support\n"
        f"### {V_WREN}\nSummary: One call\nNone.\n```\n"
    )
    got = dr.parse_notes(text)
    assert list(got) == [V_IVO, V_WREN] and got[V_WREN] == dr.Notes("One call", [])
    assert got[V_IVO].summary == "Ivo's first weeks, see ivo (draft)"
    good, bad = dr.check_notes((w / V_IVO).read_text(), got[V_IVO])
    assert [g[2:12] for g in good] == ["2031-01-05", "2031-01-20", "undated: n"]
    assert "said wait for the pear rows" in good[1] and len(bad) == 4
    # a file of notes reads back as it was written
    note(w, V_IVO, *good, summary=got[V_IVO].summary)
    assert dr.read_notes(w, V_IVO) == dr.Notes(got[V_IVO].summary, good)
    note(w, V_WREN, summary="One call")
    assert dr.read_notes(w, V_WREN) == dr.Notes("One call", [])


def test_whole_files_are_batched_and_a_long_one_is_split_at_line_ends(w: Path):
    for p in (w / "history").iterdir():
        p.unlink()
    line = "- **2031-01-05:** " + "word " * 60 + "\n"
    sizes = {"a": 40_000, "b": 50_000, "c": 30_000, "d": 250_000}
    for name, n in sizes.items():
        (w / "history" / f"{name}--2031-01-01--2031-01-09.md").write_text(line * (n // len(line)))
    todo = dr.parts_to_note(w)
    assert [(p.file[8], p.n, p.of) for p in todo] == [
        ("a", 1, 1), ("b", 1, 1), ("c", 1, 1), ("d", 1, 3), ("d", 2, 3), ("d", 3, 3),
    ]  # fmt: skip
    batches = []
    while todo:
        batch = dr.next_batch(todo)
        assert sum(dr.size(p.shown()) for p in batch) <= dr.FILE_MAX
        batches.append([p.id[8:9] + p.id[-1] for p in batch])
        todo = todo[len(batch) :]
    assert batches == [["a1", "b1"], ["c1"], ["d1"], ["d2"], ["d3"]]
    whole = "".join(p.text + "\n" for p in dr.parts_to_note(w) if p.file[8] == "d")
    assert whole.rstrip("\n") == (line * (250_000 // len(line))).rstrip("\n")
    # files that have notes are not read again
    note(w, "history/a--2031-01-01--2031-01-09.md")
    assert "a" not in {p.file[8] for p in dr.parts_to_note(w)}


def test_summaries_go_beside_the_volumes_and_the_list_still_reads(w: Path):
    text = dr.page_text(w, IVO)
    out = dr.set_summaries(text, {V_IVO: "The soil records"})
    assert f"entries]({V_IVO}) \u2014 The soil records\n" in out
    assert listed_volumes(out) == listed_volumes(text) == [V_IVO]
    assert dr.set_summaries(out, {V_IVO: "Anew"}) == out.replace("The soil records", "Anew")
    assert dr.set_summaries(out, {}) == out
    assert dr.changed_outside(IVO, text, out) == []


# ---------------------------------------------------------------- the record


def record(w: Path, name: str, cap: int = dr.FILE_MAX) -> str:
    text = dr.page_text(w, name)
    types = dr.rollover.page_types(w)
    return dr.gather_record(w, name, text, dr._type_of(types, text), cap).text


def test_the_record_is_the_page_then_its_notes_then_the_rest_of_the_wiki(w: Path):
    note(w, V_WREN, f"- 2031-02-10: Pia Lund joined Wren Talbot's call {Q_ROLL}", summary="A call")
    note(
        w,
        V_IVO,
        f"- 2031-01-20: Wren Talbot told Ivo to wait {Q_CLAY}",
        f"- 2031-01-05: Ivo kept the soil records {Q_SOIL}",
    )
    text = record(w, WREN)
    own, notes, rest = (text.index(f"# {p}") for p in dr.PARTS)
    assert own < notes < rest
    # its own entries, without what is derived from them
    assert "she asked Ivo for a firmware date" in text[own:notes]
    assert "Current state" not in text and "leads the orchard rollout" not in text
    assert "## History" not in text and "entries](history/" not in text
    assert f"### {V_WREN}\n\nSummary: A call\n- 2031-02-10: Pia Lund" in text[notes:rest]
    # named by title, by file name, or in another file's notes; in date order, by month
    lines = [
        ln for ln in text[rest:].splitlines() if ln.startswith(("history/", "ivo", "orch", "dec"))
    ]
    assert lines == [
        f"{V_IVO}: - 2031-01-20: Wren Talbot told Ivo to wait {Q_CLAY}",
        f"decisions.md: - Wren Talbot ships on Friday {Q_ROLL}.",
        f"{ROLLOUT}: - **2031-03-02 (Orchard Sync):** Wren Talbot set the date {Q_ROLL}.",
    ]
    assert text.index("## 2031-01") < text.index("## 2031-03")
    assert "source-2031" not in text  # source summaries are no hub pages


def test_a_name_matches_as_a_whole_word_in_any_case_and_by_alias(w: Path):
    page = dr.page_text(w, WREN)
    names = dr.subject_names(
        WREN, page.replace("title: Wren Talbot\n", "title: Wren Talbot\naliases: [Wrenny, W]\n")
    )
    assert names == ["Wren Talbot", "wren-talbot", "Wrenny"]
    rx = dr.names_re(names)
    assert (
        rx.search("said WREN TALBOT.") and rx.search("see [[wren-talbot]]") and rx.search("wrenny,")
    )
    assert not rx.search("Wren Talbots") and not rx.search("unWrenny") and not rx.search("Wren")
    assert dr.mentions(w, "x.md", [], set()) == []


def test_other_pages_roll_ups_are_no_evidence_and_superseded_lines_say_so(w: Path):
    p = w / IVO
    p.write_text(
        derived.put(p.read_text(), story=STORY.replace("the pear rows", "Wren Talbot's rows"))
        .replace("Ivo owns the gateway firmware", "Ivo owns it for Wren Talbot")
        .replace(
            "## Current work\n\n",
            "## Current work\n\n<!-- superseded: 2031-03-01 -->\n"
            f"- **2031-02-01:** Wren Talbot led the soil walk {Q_SOIL}.\n<!-- /superseded -->\n\n",
        )
    )
    text = record(w, WREN)
    assert "Wren Talbot's rows" not in text and "Ivo owns it for" not in text
    assert "ivo.md: (superseded 2031-03-01) - **2031-02-01:** Wren Talbot led" in text


def test_own_entries_are_in_date_order_and_come_first_when_it_must_be_cut(w: Path):
    days = [(m, d) for m in range(1, 7) for d in range(1, 29)]
    entries = "".join(
        f"- **2031-{m:02d}-{d:02d}:** Wren Talbot did step {m}.{d}. {'More on it. ' * 60}{Q_ROLL}\n\n"
        for m, d in reversed(days)
    )
    page = dr.page_text(w, WREN).replace("## Current work\n\n", "## Current work\n\n" + entries)
    (w / WREN).write_text(page)
    (w / ROLLOUT).write_text((w / ROLLOUT).read_text() + "\n" + entries)
    assert dr.size(page) > dr.FILE_MAX
    rec = dr.gather_record(w, WREN, page, None, 60_000)
    assert dr.size(rec.text) <= 60_000
    kept = dr.re.findall(r"^- \*\*(2031-\d\d-\d\d):\*\* Wren", rec.text, dr.re.MULTILINE)
    assert kept == sorted(kept) and {k[:7] for k in kept} == {f"2031-{m:02d}" for m in range(1, 7)}
    # each month keeps an equal share, what was cut is said, and the page's own text went first
    cut = rec.cut[dr.PARTS[0]]
    assert len({k for k, _ in cut.values()}) <= 2 and all(k < n for k, n in cut.values())
    assert "Cut to fit" in rec.text.splitlines()[1] and "2031-01" in rec.text.splitlines()[1]
    assert dr.PARTS[2] in rec.cut and rec.text.count(f"{ROLLOUT}: ") < len(kept) / 4
    # with room for the page and half of the rest, the page is whole and the rest is thinned
    own = dr.gather_record(w, WREN, page, None, 10**9)
    rec = dr.gather_record(w, WREN, page, None, dr.size(own.text) - 60_000)
    assert dr.PARTS[0] not in rec.cut and dr.PARTS[2] in rec.cut
    months = {
        ln[len(ROLLOUT) + 6 : len(ROLLOUT) + 13]
        for ln in rec.text.splitlines()
        if ln.startswith(f"{ROLLOUT}: - **2031")
    }
    assert len(months) == 6


def test_recent_sources_come_newest_first_within_their_cap(w: Path):
    text = dr.page_text(w, WREN).replace(Q_ROLL, f"{Q_ROLL} {Q_KETTLE} {Q_CLAY}", 1)
    got = dr.recent_sources(w, text, 80_000)
    order = [got.index(f"----- s{n} \u00b7 ") for n in (2, 1, 3)]
    assert order == sorted(order) and "Fine by me, the orchard comes first this month." in got
    assert "s3" not in dr.recent_sources(w, dr.page_text(w, WREN), 80_000)  # not cited there
    (w / "_sources" / SOIL).write_text("x")  # its text is not the version s3 names
    assert "----- s3" not in dr.recent_sources(w, text, 80_000)
    for p in (w / "_sources").iterdir():
        p.unlink()
    assert dr.recent_sources(w, text, 80_000) == ""


def test_long_lines_are_broken_outside_citations_and_no_file_is_over_its_cap(w: Path):
    cite = f'[s1: "{"word " * 20}end"]'
    line = ("some text " * 185) + cite + " and so on" * 200
    out = dr.wrap(line)
    assert max(map(len, out.split("\n"))) <= dr.LINE_MAX + 2 and cite in out
    assert ck.normalize_ws(out) == ck.normalize_ws(line)
    with pytest.raises(dr.TooBig):
        dr.write_inputs(w, {"a.md": "x\n" * 50_001})
    with pytest.raises(dr.TooBig):
        dr.write_inputs(w, {n: "x\n" * 40_000 for n in ("a.md", "b.md", "c.md")})
    assert not (w / ".wiki" / "work" / "a.md").exists()
    dr.write_inputs(w, {"a.md": "\u2014" * 1000})  # three bytes each: counted as they are read
    assert dr.size((w / ".wiki" / "work" / "a.md").read_text()) == 3000


def test_the_oldest_corrections_give_way_when_they_do_not_fit(w: Path):
    d = w / "lens" / "corrections"
    for n in range(1, 6):
        (d / f"2031-0{n}-01 c.md").write_text(f"Fix: number {n}\n" + "x " * 9_000)
    text = dr.context_text(w)
    assert dr.size(text) <= dr.CONTEXT_MAX + 1_000
    assert (
        "number 5" in text and "number 1" not in text and "Left out for length: 2031-01-01" in text
    )


# ---------------------------------------------------------------- Turning points and Current state


def story(w: Path, answer: str, rec: str = "") -> tuple[str, list[str]]:
    return dr.check_story(w, WREN, dr.page_text(w, WREN), answer, rec)


def test_a_story_is_dated_cited_and_short(w: Path):
    ok = (
        "## Turning points\n\n"
        f"- **2031-02:** the pear rows came first {Q_CLAY} (\u2192 {V_IVO})\n"
        f"- 2031: the year of the orchard,\n  as [[ivo]] tells it {Q_ROLL}\n"
        f"- **2031-03-02: the date was set** by Wren {Q_ROLL}\n"
        "- 2031-01-20: Ivo is not the lead, per the owner's correction\n"
    )
    section, problems = story(w, ok)
    assert problems == []
    assert dr.re.findall(r"^- ([\d-]+):", section, dr.re.MULTILINE) == [
        "2031",
        "2031-01-20",
        "2031-02",
        "2031-03-02",
    ]
    assert "- 2031: the year of the orchard, as [[ivo]] tells it" in section
    assert "- 2031-03-02: the date was set by Wren" in section and "**" not in section
    assert story(w, "## Turning points\n\nNone.\n") == ("", [])
    assert story(w, "```markdown\n## Turning points\n\nNone.\n```") == ("", [])


@pytest.mark.parametrize(
    ("answer", "finding"),
    [
        ("", "no `## Turning points` section"),
        ("## Turning points\n", "is empty"),
        ("## Turning points\n\nIt began small.\n", "not an entry"),
        ("## Turning points\n\n- 2031-02-30: x\n", "is not a date"),
        (f"## Turning points\n\n- 2031-02 to 2031-04: x {Q_CLAY}\n", "not an entry"),
        (f"## Turning points\n\n- 2031-02 \u2014 x {Q_CLAY}\n", "not an entry"),
        ("## Turning points\n\n- 2031-02-20: it turned\n", "entry without a citation"),
        ('## Turning points\n\n- 2031-02: x [s3: "words nobody ever said at all"]\n', "verbatim"),
        (
            '## Turning points\n\n- 2031-02: x [s9: "words nobody ever said at all"]\n',
            "unknown source",
        ),
        (f"## Turning points\n\n- 2031-02: x {Q_CLAY} (\u2192 history/no.md)\n", "does not exist"),
        (f"## Turning points\n\n- 2031-02: x {Q_CLAY} [[nobody]]\n", "broken wikilink"),
        ("## Turning points\n\n" + f"- 2031-02: x {Q_CLAY}\n" * 16, "16 entries"),
        ("## Turning points\n\n" + f"- 2031-02: {'x' * 900} {Q_CLAY}\n" * 5, "characters"),
    ],
)
def test_what_keeps_a_story_off_the_page(w: Path, answer: str, finding: str):
    problems = story(w, answer)[1]
    assert any(finding in p for p in problems), problems


def test_a_quote_from_the_record_stands_when_its_source_is_not_in_the_job(w: Path):
    answer = f"## Turning points\n\n- 2031-02: x {Q_CLAY}\n"
    (w / "_sources" / SOIL).unlink()
    assert any("not verifiable" in p for p in story(w, answer)[1])
    assert story(w, answer, rec=f"history/x.md: said {Q_CLAY}")[1] == []
    # but words the record does not hold are not waved through, nor any quote whose text is here
    assert story(w, answer, rec=f"said {Q_SOIL}")[1]
    bad = '[s1: "words that stand in the record only"]'
    assert story(w, f"## Turning points\n\n- 2031: x {bad}\n", rec=f"said {bad}")[1]


def now(w: Path, answer: str) -> tuple[str, list[str]]:
    return dr.check_now(w, WREN, dr.page_text(w, WREN), answer, "")


def test_a_current_state_is_one_dated_section(w: Path):
    assert now(w, NOW) == (NOW, [])
    assert now(w, f"Here it is:\n\n{NOW}\n\n") == (NOW, [])
    for answer, finding in (
        ("", "is not one"),
        (NOW + NOW, "is not one"),
        (NOW.replace(" (as of 2031-03-04)", ""), "the heading must read"),
        (NOW.replace("03-04", "13-44"), "the heading must read"),
        (NOW + "\n## Current work\n\n- x\n", "another section"),
        ("## Current state (as of 2031-03-04)\n", "empty"),
        (NOW.replace("ships on Friday [", "ships [") + "```\n", "never closes"),
        (NOW.replace("rollout ships on", "rollout sails on"), "verbatim"),
        (NOW + "See [[nobody]].\n", "broken wikilink"),
    ):
        assert any(finding in p for p in now(w, answer)[1]), (answer, now(w, answer)[1])


def test_a_heading_is_not_dated_past_the_sources_or_before_the_cited_ones(w: Path):
    def dated(day: str, text: str = NOW) -> str:
        return now(w, text.replace("2031-03-04", day))[0].splitlines()[0][-11:-1]

    assert dated("2031-03-03") == "2031-03-03"  # after what it cites, within what there is
    assert dated("2031-12-31") == "2031-03-02" and dated("2030-01-01") == "2031-03-02"
    assert dated("2031-12-31", NOW.replace(Q_ROLL, "soon")) == "2031-03-04"


# ---------------------------------------------------------------- comparing


def compared(old: list[tuple[str, str]], new: int = 0, gain: str = "clearer") -> str:
    return json.dumps(
        {
            "old_claims": [{"claim": c, "status": s, "note": f"say {c}"} for c, s in old],
            "unsupported_new_claims": [
                {"claim": f"n{i}", "problem": "too firm", "supports": "less"} for i in range(new)
            ],
            "gain": gain,
        }
    )


def test_a_comparison_is_read_in_the_shape_its_instructions_give():
    cmp, problems = dr.read_compare(f"```json\n{compared([('a', 'kept')])}\n```", True)
    assert problems == [] and cmp["old_claims"][0]["evidence"] == ""
    for answer, had_old, finding in (
        ("nope", True, "not valid JSON"),
        ("[]", True, "not a JSON object"),
        ("{}", True, "`old_claims` is not a list"),
        (compared([]), True, "is empty"),
        (compared([("a", "gone")]), True, "status 'gone'"),
        (compared([("", "kept")]), True, "without its text"),
        ('{"unsupported_new_claims": [], "gain": 3}', False, "`gain` is not text"),
    ):
        assert any(finding in p for p in dr.read_compare(answer, had_old)[1]), answer
    # with no old section there is nothing to account for, and nothing said about it counts
    cmp, problems = dr.read_compare(compared([("ghost", "lost")]), False)
    assert problems == [] and cmp["old_claims"] == []


@pytest.mark.parametrize(
    ("old", "new", "gain", "first", "last"),
    [
        ([("a", "kept")], 0, "clearer", dr.REPLACED, dr.REPLACED),
        ([("a", "kept"), ("b", "lost")], 0, "clearer", dr.AGAIN, dr.KEPT_OLD),
        ([("a", "kept")], 1, "clearer", dr.AGAIN, dr.KEPT_OLD),
        ([("a", "kept"), ("b", "disputed"), ("c", "not_found")], 0, "", dr.KEPT_OLD, dr.KEPT_OLD),
        ([("a", "overtaken")], 0, "", dr.REPLACED, dr.REPLACED),
        ([("a", "unsupported")], 0, " ", dr.REPLACED, dr.REPLACED),
    ],
)
def test_what_a_comparison_decides(old, new: int, gain: str, first: str, last: str):
    cmp, problems = dr.read_compare(compared(old, new, gain), True)
    assert problems == []
    assert dr.verdict(cmp, True, False)[0] == first and dr.verdict(cmp, True, True)[0] == last


def test_a_page_that_had_no_current_state_gains_one_unless_a_claim_is_unsupported():
    cmp, _ = dr.read_compare(compared([], 0, ""), False)
    assert dr.verdict(cmp, False, False) == (dr.REPLACED, "the page had none")
    cmp, _ = dr.read_compare(compared([], 1), False)
    assert dr.verdict(cmp, False, False)[0] == dr.AGAIN
    assert dr.verdict(cmp, False, True)[0] == dr.KEPT_OLD


def test_the_writer_is_told_what_to_say_not_what_the_old_section_said():
    cmp, _ = dr.read_compare(compared([("OLD WORDS", "lost"), ("b", "kept")], 1), True)
    cmp["old_claims"][0].update(note="Ivo owns the firmware", evidence=Q_FIRM)
    lost, unsupported = dr.compare_findings(cmp)
    assert lost == f"Lost: Ivo owns the firmware. Citation: {Q_FIRM}" and "OLD WORDS" not in lost
    assert "'n0': too firm." in unsupported and "At most: less." in unsupported


# ---------------------------------------------------------------- writing a page


def test_a_dream_writes_its_two_sections_and_nothing_else(w: Path):
    note(w, V_WREN, summary="One call")
    before = dr.page_text(w, WREN)
    story_ = STORY.replace("\n- ", f"\n- 2031-01: x {Q_SOIL}\n- ", 1)
    after = dr.compose(w, WREN, before, state=NOW, story=story_)
    assert derived.current_state(after).strip() == NOW.strip()
    assert derived.turning_points(after).strip() == story_.strip()
    assert after.index(NOW.strip()) < after.index(story_.strip()) < after.index("## Current work")
    assert f"({V_WREN}) \u2014 One call\n" in after
    assert ck.split_frontmatter(after)[0]["sources"][-1] == SOIL  # what it cites, it lists
    assert dr.changed_outside(WREN, before, after) == []
    (w / WREN).write_text(after)
    assert dr.new_lint(w, WREN, before, after) == [] and ck.lint_errors(w)[0] == []
    # anything else would be caught
    for other in (
        after.replace("no reply", "a reply"),
        after.replace("last_updated: 2031-03-05", "last_updated: 2031-03-06"),
        after + "\n",
    ):
        assert dr.changed_outside(WREN, before, other)
    assert dr.new_lint(w, WREN, before, after.replace('ships on Friday"]', 'sails on Friday"]', 1))


def test_turning_points_go_after_the_sections_the_lens_keeps(w: Path):
    after = dr.compose(w, ROLLOUT, dr.page_text(w, ROLLOUT), state=None, story=STORY)
    order = [
        after.index(h) for h in ("## Current state", "## Decision list", "## Turning", "## Upd")
    ]
    assert order == sorted(order)


def test_links_under_a_section_stay_when_it_is_written_anew(w: Path):
    page = dr.page_text(w, WREN)
    link, dead = "Related: [[ivo]] (owns the firmware)", "Related: [[gone]] (a page since removed)"
    linked = derived.put(page, story=dr.add_related(STORY, [link, dead]))
    fresh = STORY.replace("came first", "came last")
    again = dr.compose(w, WREN, linked, state=NOW, story=fresh)
    assert link in derived.turning_points(again) and "came last" in again and dead not in again
    # with no turning points left they go under Current state, and with that kept, too
    none = dr.compose(w, WREN, linked, state=NOW, story="")
    assert "Turning points" not in none and link in derived.current_state(none)
    kept = dr.compose(w, WREN, linked, state=None, story="")
    assert link in derived.current_state(kept) and "leads the orchard rollout" in kept
    assert dr.compose(w, WREN, linked, state=None, story=None) == linked
    assert dr.sections_sha(derived.put(page, story=STORY)) == dr.sections_sha(linked)


# ---------------------------------------------------------------- undo


def dreamed(w: Path, name: str, state: str | None = NOW, story: str | None = STORY) -> str:
    """Page ``name`` dreamed as the commit step leaves it; returns it as it was."""
    before = dr.page_text(w, name)
    after = dr.compose(w, name, before, state=state, story=story)
    prev = w / dr.previous_rel(name)
    prev.parent.mkdir(parents=True, exist_ok=True)
    prev.write_text(dr.render_previous(name, "dream-x", before))
    (w / name).write_text(after)
    st = dr.read_state(w)
    st["pages"][name] = dr.page_entry(w, name, before, after, "dream-x")
    dr.write_state(w, st)
    return before


@pytest.mark.parametrize("name", [WREN, ROLLOUT])
def test_undo_puts_the_page_back_byte_for_byte_and_it_is_not_due(w: Path, name: str):
    before = dreamed(w, name)
    assert SOIL in (w / name).read_text()  # the story cites a source the page did not list
    dr.undo(w, name)
    assert dr.page_text(w, name) == before
    assert name not in pages(dr.due_pages(w)[0])
    with pytest.raises(dr.Refused, match="no dream to undo"):
        dr.undo(w, name)


def test_undo_takes_off_what_a_page_did_not_have(w: Path):
    bare = derived.put(dr.page_text(w, IVO), state="")
    (w / IVO).write_text(bare)
    assert dreamed(w, IVO) == bare and "It had neither" in (w / dr.previous_rel(IVO)).read_text()
    dr.undo(w, IVO)
    assert dr.page_text(w, IVO) == bare


def test_undo_refuses_once_a_section_changed_and_not_for_a_link_or_a_new_entry(w: Path):
    before = dreamed(w, WREN)
    after = dr.page_text(w, WREN)
    for changed in (
        after.replace("The orchard ships", "The orchard shipped"),
        after.replace("came first", "came last"),
    ):
        (w / WREN).write_text(changed)
        with pytest.raises(dr.Refused, match="changed since the dream"):
            dr.undo(w, WREN)
        assert dr.page_text(w, WREN) == changed
    entry = f"- **2031-03-04:** more {Q_KETTLE}.\n\n"
    grown = after.replace("## Current work\n\n", "## Current work\n\n" + entry)
    grown = dr.rollover.add_sources(grown, ["2031-03-04 Kettle Planning.md"])
    (w / WREN).write_text(
        derived.put(
            grown, story=dr.add_related(derived.turning_points(grown), ["Related: [[ivo]] (x)"])
        )
    )
    dr.undo(w, WREN)
    got = dr.page_text(w, WREN)
    assert got.replace(entry, "").replace("  - 2031-03-04 Kettle Planning.md\n", "") == before


def test_a_dream_that_changed_neither_section_has_nothing_to_undo(w: Path):
    dreamed(w, WREN, state=None, story=None)
    with pytest.raises(dr.Refused, match="changed neither section"):
        dr.undone(w, WREN)
    with pytest.raises(dr.Refused, match="no page"):
        dr.undone(w, "nowhere.md")


# ---------------------------------------------------------------- across the pages


def link(src: str, dst: str, evidence: str, relation: str = "it waits on the firmware.") -> dict:
    return {"from": src, "to": dst, "relation": relation, "evidence": evidence}


LEADS = f"Wren Talbot leads the orchard rollout {Q_ROLL}."
OWNS = f"Ivo owns the gateway firmware {Q_FIRM}."


def test_the_index_names_pages_as_links_and_dates_the_cited_sources(w: Path):
    text = dr.index_lines(w, f"{Q_ROLL} {Q_CLAY}", dr.FILE_MAX)
    assert (
        "- [[wren-talbot]] Wren Talbot \u00b7 2031-03-02 \u00b7 Wren Talbot on the orchard" in text
    )
    assert "source-2031" not in text and "- s1: 2031-03-02\n- s3: 2031-02-20\n" in text


def test_an_index_cut_to_fit_keeps_the_dates_of_the_sources(w: Path, monkeypatch):
    """The across step dates every statement by them."""
    idx = w / "index.md"
    idx.write_text(idx.read_text() + "".join(f"- a line on subject {n}\n" for n in range(400)))
    monkeypatch.setattr(dr, "FILE_MAX", 6_000)
    index = dr.across_inputs(w, [IVO, WREN])[dr.INDEX]
    assert "[cut here to fit]" in index and dr.size(index) <= 5_000
    assert re.search(r"^- s\d+: 2031-\d{2}-\d{2}$", index, re.MULTILINE)


def test_pages_are_grouped_by_type_and_a_type_is_split_only_when_it_must_be(w: Path):
    hubs = [(f"{k}{i}.md", k, "x" * 900) for k in ("a", "b", "c") for i in range(4)]
    n = dr.size(dr._shown(*hubs[0]))
    assert dr.across_groups(hubs, 12 * n) == [[h[0] for h in hubs]]
    assert [len(g) for g in dr.across_groups(hubs, 6 * n)] == [4, 4, 4]
    assert [len(g) for g in dr.across_groups(hubs, 3 * n)] == [3, 1, 3, 1, 3, 1]
    assert [h[0] for h in dr.hubs_with_sections(w)] == [IVO, WREN, ROLLOUT]
    files = dr.across_inputs(w, [IVO, WREN])
    assert OWNS in files[dr.SECTIONS] and "orchard-rollout" not in files[dr.SECTIONS]
    assert "[[orchard-rollout]]" in files[dr.INDEX]


@pytest.mark.parametrize(
    ("rows", "cites", "words", "all_dated"),
    [
        (500, [25] * 60, 3, True),  # many short roll-ups: 1,500 sources to date
        (1_600, [700], 9, True),  # one roll-up longer than the room there is
        (500, [4_000], 0, False),  # one of little but citations: more dates than there is room for
    ],
)
def test_a_second_attempt_of_the_across_step_fits_in_a_large_wiki(
    w: Path, rows: int, cites: list[int], words: int, all_dated: bool
):
    """Each group leaves room for the longest first attempt and the findings on it, with a lens
    near its cap. An input that does not fit is never handed to the model: it stops the run."""
    lens, idx, sid = w / "lens.md", w / "index.md", 100
    lens.write_text(lens.read_text() + "\n## Notes\n\n" + "a line of the lens\n" * 3_050)
    listed = (
        f"- [Page {n}](page-{n}.md) \u00b7 2031-03-02 \u00b7 something\n" for n in range(rows)
    )
    idx.write_text(idx.read_text() + "".join(listed))
    for n, many in enumerate(cites):
        ids = range(sid, sid := sid + many)
        body = "".join(f'- It holds{" there" * words} [s{i}: "the words of {i}"].\n' for i in ids)
        (w / f"big-{n}.md").write_text(
            f"---\ntitle: Big {n}\ntype: person\nsources: []\n---\n# Big {n}\n\n"
            f"## Current state (as of 2031-03-02)\n\n{body}"
        )
    hubs = dr.hubs_with_sections(w)
    groups = dr.across_groups(hubs, dr.across_room(w))
    assert sorted(n for g in groups for n in g) == sorted(h[0] for h in hubs)
    findings = dr.again("x" * 40_000, ["y" * 300] * 60)
    for g in groups:
        dr.write_inputs(w, dr.across_inputs(w, g, findings))  # TooBig when it does not fit
        index = (w / ".wiki" / "work" / dr.INDEX).read_text()
        shown = (w / ".wiki" / "work" / dr.SECTIONS).read_text()
        cited = {m.group(1) for m in ck.CITE_RE.finditer(shown)}
        undated = [c for c in cited if f"\n- s{c}: " not in index]
        assert not undated if all_dated or "ivo.md" in g else "[cut here to fit]" in index


def test_only_proposals_whose_quotes_are_on_the_pages_are_kept(w: Path):
    answer = {
        "contradictions": [
            {"about": "the lead", "a": {"page": "[[wren-talbot]]", "statement": LEADS, "date": "2031-03-02"},
             "b": {"page": "ivo", "statement": f"- {OWNS}", "date": "unknown"}, "settled_by": "none", "why": "both lead"},
            {"about": "nothing", "a": {"page": "ivo", "statement": LEADS}, "b": {"page": "ivo", "statement": OWNS},
             "settled_by": "a", "why": "x"},
        ],
        "links": [link("wren-talbot", "ivo.md", OWNS), link("wren-talbot", "ivo", OWNS), link("wren-talbot", "ivo", "never said")],
        "missing_pages": [
            {"subject": "Sensors", "page_type": "topics", "question": "which?",
             "mentions": [{"page": "wren-talbot", "statement": LEADS}, {"page": "ivo", "statement": OWNS}]},
            {"subject": "Bees", "page_type": "topics", "question": "how many?",
             "mentions": [{"page": "wren-talbot", "statement": LEADS}, {"page": "ivo", "statement": "bees"}]},
        ],
    }  # fmt: skip
    got, problems = dr.read_across(json.dumps(answer))
    assert problems == []
    found, dropped = dr.check_proposals(w, [got])
    assert [c["about"] for c in found["contradictions"]] == ["the lead"]
    assert [(x["from"], x["to"]) for x in found["links"]] == [(WREN, IVO)]
    assert [m["subject"] for m in found["missing_pages"]] == ["Sensors"]
    assert [d["kind"] for d in dropped] == ["contradictions", "links", "missing_pages"]
    found["links"][0]["status"] = "added"
    md = dr.render_proposals("dream-x", found, dropped, ["group 2"])
    assert "**the lead** (settled by: nothing)" in md and "3 proposal(s) dropped" in md
    assert "wren-talbot.md \u2192 ivo.md (added)" in md and "Not read this time: group 2" in md
    assert "None." in dr.render_proposals("dream-x", {k: [] for k in found}, [], [])
    for bad in (
        "x",
        "[]",
        '{"links": []}',
        '{"links": [], "missing_pages": [], "contradictions": [{"a": 1}]}',
    ):
        assert dr.read_across(bad)[1], bad


def test_a_link_is_one_line_every_check_accepts(w: Path):
    (w / WREN).write_text(dr.compose(w, WREN, dr.page_text(w, WREN), state=None, story=STORY))
    links = [link(WREN, IVO, OWNS, "waits on [[ivo]]'s\nfirmware [s1]."), link(IVO, WREN, LEADS)]
    got = dr.add_links(w, links)
    assert [ln["status"] for ln in links] == ["added", "added"]
    assert derived.turning_points(got[WREN]).endswith(
        f"{Q_CLAY}\n\nRelated: [[ivo]] (waits on ivo's firmware (s1))\n\n"
    )
    assert "Related: [[wren-talbot]] (it waits on the firmware)" in derived.current_state(got[IVO])
    for name, text in got.items():
        before = dr.page_text(w, name)
        assert dr.changed_outside(name, before, text) == [] and dr.page_sha(before) == dr.page_sha(
            text
        )
        (w / name).write_text(text)
    assert ck.lint_errors(w)[0] == []
    assert dr.add_links(w, [link(WREN, IVO, OWNS)]) == {}  # it is there


def test_links_are_capped_per_page_and_per_run_and_go_only_where_they_can(w: Path, monkeypatch):
    names = [f"p{i}.md" for i in range(9)]
    for n in names:
        (w / n).write_text(
            f"---\ntitle: {n}\ntype: topics\nsources: []\nlast_updated: x\n---\n\n{NOW}"
        )
    links = [link(names[0], n, OWNS) for n in names[1:8]] + [
        link(n, names[0], OWNS) for n in names[1:]
    ]
    monkeypatch.setattr(dr, "LINKS_PER_RUN", 9)
    got = dr.add_links(w, links)
    status = [ln["status"] for ln in links]
    assert status[:5] == ["added"] * 5 and all("5 such links" in s for s in status[5:7])
    assert status[7:11] == ["added"] * 4 and all("in this run" in s for s in status[11:])
    assert got[names[0]].count("Related: [[") == 5 and len(got) == 5
    odd = [link(IVO, IVO, OWNS), link(IVO, "nowhere.md", OWNS), link("source-2031-03-02-orchard-sync.md", IVO, OWNS),
           link("decisions.md", IVO, OWNS), link(ROLLOUT, IVO, OWNS, " ")]  # fmt: skip
    assert dr.add_links(w, odd) == {}
    want = ("itself", "not a page", "source summary", "no Current state", "no relation")
    assert all(k in ln["status"] for k, ln in zip(want, odd, strict=True)), [
        x["status"] for x in odd
    ]


def test_a_link_never_goes_on_a_page_a_dream_would_not_write(w: Path):
    raw = (w / IVO).read_bytes()
    for text, why in (
        (raw + b"\n- caf\xe9\n", "not valid UTF-8"),
        (
            raw.replace(b"## Current work", b"```\nnever closed\n\n## Current work", 1),
            "never closes",
        ),
    ):
        (w / IVO).write_bytes(text)
        links = [link(IVO, WREN, OWNS), link(WREN, IVO, OWNS)]
        assert list(dr.add_links(w, links)) == [WREN]  # it can still be linked to
        assert why in links[0]["status"] and links[1]["status"] == "added"

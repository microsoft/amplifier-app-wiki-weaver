"""reweave's deterministic core (wiki_weaver/reweave.py): correction format, the planner
interface and the diff, plan check (near-duplicates, the lens quote, parts), the edit
guards, the index line, and what is recorded as applied."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from rwfix import (
    KETTLE,
    LENS,
    LENS_NEW,
    ORCHARD,
    Q_KETTLE,
    Q_SOIL,
    TEAM_NEW,
    add_soil_walk,
    make_wiki,
)

from wiki_weaver import checks as ck
from wiki_weaver import reweave as rw


@pytest.fixture
def wiki(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    w = make_wiki(tmp_path)
    monkeypatch.chdir(w)  # the git helpers the steps share run in the corpus
    return w


# ---------------------------------------------------------------- correction format


def test_light_correction_parses_its_labels_and_keeps_notes():
    c = rw.parse_correction(
        "What\u2019s wrong: person pages say someone did not reply\n"
        "and that nobody confirmed them.\n"
        "Fix: remove those remarks.\n"
        "Why: silence is not information.\n"
        "Pages: wren-talbot, ivo.md\n"
        "Scope: person pages\n\n"
        "Decided by Gurkaran on 2026-12-07.\n"
    )
    assert c["form"] == "light" and not c["missing_why"]
    assert c["wrong"] == "person pages say someone did not reply and that nobody confirmed them."
    assert c["fix"] == "remove those remarks." and c["why"] == "silence is not information."
    assert c["pages"] == ["wren-talbot.md", "ivo.md"] and c["scope"] == "person pages"
    assert c["notes"] == "Decided by Gurkaran on 2026-12-07."


def test_free_form_correction_is_taken_whole_and_a_missing_why_is_flagged():
    whole = rw.parse_correction("Remarks in history are out of date. Why: the lens changed.")
    assert whole["form"] == "free" and whole["why"] == "the lens changed." and whole["pages"] == []
    assert rw.parse_correction("Stop calling Ivo by his first name.")["missing_why"] is True


# ---------------------------------------------------------------- detect, state


def test_no_trigger_until_the_lens_or_a_correction_changes(wiki: Path):
    assert rw.detect_all(wiki) == []  # no baseline: the CLI stops before this
    rw.mark_applied(wiki, "r0")
    assert rw.has_baseline(wiki) and rw.detect_all(wiki) == []
    (wiki / "lens.md").write_text(LENS_NEW)
    (t,) = rw.detect_all(wiki)
    assert (t.planner, t.key) == ("lens", "lens.md")
    assert "-The team: Wren Talbot, Ivo." in t.body and f"+{TEAM_NEW}" in t.body
    (wiki / "lens" / "corrections" / "a.md").write_text("Fix: x\nWhy: y\n")
    assert [(t.planner, t.key, t.removed) for t in rw.detect_all(wiki)] == [
        ("lens", "lens.md", False),
        ("corrections", "a.md", False),
    ]


def test_previous_lens_overrides_the_applied_one(wiki: Path):
    rw.mark_applied(wiki, "r0")
    assert rw.detect_all(wiki, previous_lens=LENS) == []
    assert [t.key for t in rw.detect_all(wiki, previous_lens=LENS_NEW)] == ["lens.md"]


def test_a_changed_or_removed_correction_is_a_trigger(wiki: Path):
    c = wiki / "lens" / "corrections" / "a.md"
    c.write_text("Fix: one\nWhy: two\n")
    rw.mark_applied(wiki, "r0")
    c.write_text("Fix: one, changed\nWhy: two\n")
    (t,) = rw.detect_all(wiki)
    assert t.title == "correction changed: a.md" and not t.removed
    c.unlink()
    (t,) = rw.detect_all(wiki)
    assert t.title == "correction removed: a.md" and t.removed


def test_mark_applied_discards_a_pending_plan(wiki: Path):
    (wiki / rw.PLAN_REL).parent.mkdir(parents=True, exist_ok=True)
    (wiki / rw.PLAN_REL).write_text("{}")
    paths = rw.mark_applied(wiki, "r0")
    assert rw.PLAN_REL in paths and not (wiki / rw.PLAN_REL).exists()
    assert rw.read_state(wiki)["history"][-1]["how"] == "mark-applied"


def test_mark_applied_can_keep_a_pending_plan(wiki: Path):
    (wiki / rw.PLAN_REL).parent.mkdir(parents=True, exist_ok=True)
    (wiki / rw.PLAN_REL).write_text("{}")
    paths = rw.mark_applied(wiki, "r0", how="ingest-start", keep_plan=True)
    assert paths == [rw.APPLIED_REL, rw.LENS_APPLIED_REL]
    assert (wiki / rw.PLAN_REL).read_text() == "{}" and rw.has_baseline(wiki)


# ---------------------------------------------------------------- the planner interface


class NotesPlanner(rw.Planner):
    """A later planner on the same core: one trigger per file in notes/."""

    name = "notes"
    instructions = "plan-corrections.md"

    def detect(self, wiki, state, previous_lens):
        return [
            rw.Trigger(self.name, p.name, "x", f"note: {p.name}", p.read_text())
            for p in sorted((Path(wiki) / "notes").glob("*.md"))
        ]

    def check(self, item, triggers, ctx):
        return None if item["kind"] == "edit" else "notes only edit"


def test_a_new_planner_plugs_into_detect_and_plan_check(wiki: Path, monkeypatch):
    monkeypatch.setattr(rw, "PLANNERS", [*rw.PLANNERS, NotesPlanner()])
    rw.mark_applied(wiki, "r0")
    (wiki / "notes").mkdir()
    (wiki / "notes" / "n.md").write_text("Say less about replies.")
    (t,) = rw.detect_all(wiki)
    assert (t.planner, t.key) == ("notes", "n.md")
    raw = [
        {"kind": "edit", "planner": "notes", "instruction": "drop it", "patterns": ["no reply"]},
        {"kind": "create", "planner": "notes", "slug": "x", "patterns": ["x"]},
    ]
    items, dropped = rw.check_items(raw, [t], rw.Ctx.load(wiki))
    assert [(i["id"], i["trigger"], i["part_pages"]) for i in items] == [
        ("e1", "n.md", ["wren-talbot.md"])
    ]
    assert dropped[0]["reason"] == "notes only edit"


# ---------------------------------------------------------------- plan check


def _create(**kw) -> dict:
    item = {
        "kind": "create",
        "planner": "lens",
        "trigger": "lens.md",
        "slug": "pia-lund",
        "type": "people",
        "title": "Pia Lund",
        "because": TEAM_NEW,
        "patterns": ["Lund"],
    }
    return {**item, **kw}


def _check(wiki: Path, raw: list[dict]):
    (wiki / "lens.md").write_text(LENS_NEW)
    trig = [rw.Trigger("lens", "lens.md", "x", "lens.md changed")]
    return rw.check_items(raw, trig, rw.Ctx.load(wiki))


def test_near_duplicates_are_refused_unless_kept(wiki: Path):
    ctx = rw.Ctx.load(wiki)
    assert rw.near_duplicate("ivo-marsh", "Ivo Marsh", "person", ctx) == "ivo.md"
    assert rw.near_duplicate("wren", "Wren", "person", ctx) == "wren-talbot.md"
    assert rw.near_duplicate("talbot", "Wren Talbot", "person", ctx) == "wren-talbot.md"
    assert rw.near_duplicate("ivory-marsh", "Ivory Marsh", "person", ctx) is None  # not ivo-
    assert rw.near_duplicate("ivo-marsh", "Ivo Marsh", "topic", ctx) is None  # another type
    items, dropped = _check(wiki, [_create(slug="ivo-marsh", title="Ivo Marsh")])
    assert items == [] and "likely duplicate of ivo.md" in dropped[0]["reason"]
    items, _ = _check(wiki, [_create(slug="ivo-marsh", title="Ivo Marsh", duplicate_ok=True)])
    assert [i["slug"] for i in items] == ["ivo-marsh"]


def test_a_create_must_quote_the_lens_and_name_a_lens_type(wiki: Path):
    raw = [
        _create(because="Pia Lund leads the soil team"),  # not lens text
        _create(slug="pia-two", type="robots"),
        _create(slug="Bad Slug"),
        _create(slug="wren-talbot"),  # exists
        _create(slug="pia", title="Pia Lund", patterns=["("]),
        _create(),
    ]
    items, dropped = _check(wiki, raw)
    reasons = [d["reason"] for d in dropped]
    assert "`because` is not text the lens has" in reasons[0]
    assert "is not a page type the lens names" in reasons[1]
    assert "not a valid page name" in reasons[2]
    assert "already exists" in reasons[3]
    assert "does not compile" in reasons[4]
    assert [(i["id"], i["slug"], i["fm_type"], i["type_key"]) for i in items] == [
        ("c1", "pia-lund", "person", "person")
    ]


def test_an_edit_is_split_into_parts_and_counts_history(wiki: Path, monkeypatch):
    monkeypatch.setattr(rw, "PART_MAX_PAGES", 1)
    edit = {
        "kind": "edit",
        "planner": "lens",
        "trigger": "lens.md",
        "instruction": "remove the remark",
        "patterns": ["(?i)not on the team list"],
        "history_note": "What's wrong: ...",
    }
    items, dropped = _check(wiki, [edit, {**edit, "patterns": ["nowhere at all"]}])
    assert [(i["id"], i["base"], i["part"], i["part_pages"]) for i in items] == [
        ("e1.1", "e1", [1, 2], ["source-2031-03-02-orchard-sync.md"]),
        ("e1.2", "e1", [2, 2], ["source-2031-03-04-kettle-planning.md"]),
    ]
    assert items[0]["history_hits"] == 1 and items[0]["history_volumes"] == 1
    assert dropped[0]["no_change"] and "match nothing on the live pages" in dropped[0]["reason"]


def test_edit_scope_by_type_and_by_page(wiki: Path):
    edit = {"kind": "edit", "planner": "lens", "trigger": "lens.md", "instruction": "x"}
    items, _ = _check(wiki, [{**edit, "patterns": ["Ivo"], "types": ["person"]}])
    assert items[0]["part_pages"] == ["ivo.md", "wren-talbot.md"]
    items, _ = _check(wiki, [{**edit, "patterns": ["Ivo"], "pages": ["ivo.md", "history/x.md"]}])
    assert items[0]["part_pages"] == ["ivo.md"] and "history/x.md" in items[0]["notes"]


def test_a_correction_planner_never_creates(wiki: Path):
    (wiki / "lens" / "corrections" / "c.md").write_text("Fix: x\nWhy: y\n")
    trig = rw.detect_all(wiki, previous_lens=LENS)
    raw = [_create(planner="corrections", trigger="c.md")]
    items, dropped = rw.check_items(raw, trig, rw.Ctx.load(wiki))
    assert items == [] and "a correction does not create pages" in dropped[0]["reason"]


def test_coverage_leaves_an_unhandled_correction_unapplied(wiki: Path):
    rw.mark_applied(wiki, "r0")
    (wiki / "lens" / "corrections" / "c.md").write_text("Fix: x\nWhy: y\n")
    trig = rw.detect_all(wiki)
    cov = rw.coverage(trig, [], [], {"corrections"})
    assert cov[0]["covered"] is False
    plan = {"triggers": cov, "corrections": rw.current_corrections(wiki), "generated": {}}
    state = rw.read_state(wiki)
    rw.CorrectionsPlanner().record(wiki, state, plan)
    assert "c.md" not in state["corrections"]  # the next run plans it again
    cov = rw.coverage(trig, [], [{"trigger": "c.md", "what": "x", "why": "y"}], {"corrections"})
    rw.CorrectionsPlanner().record(wiki, state, {**plan, "triggers": cov})
    assert "c.md" in state["corrections"]


# ---------------------------------------------------------------- edits and their guards


def test_edit_guards_apply_only_safe_replacements(wiki: Path):
    item = {
        "patterns": ["(?i)not on the team list", "will", "Ivo owns"],
        "part_pages": ["source-2031-03-02-orchard-sync.md", "ivo.md"],
    }
    page = "source-2031-03-02-orchard-sync.md"
    edits = [
        {"page": page, "old": " (not on the team list)", "new": ""},
        {"page": page, "old": "will", "new": "shall"},  # four times on the page
        {"page": page, "old": "I will own the gateway firmware", "new": "x"},  # in a citation
        {"page": page, "old": "title: Orchard Sync", "new": "title: X"},  # frontmatter
        {"page": "wren-talbot.md", "old": "Wren", "new": "W"},  # not this item's page
        {"page": "ivo.md", "old": "Ivo owns the", "new": "Ivo owns the"},  # no change
    ]
    applied, rejected, written = rw.apply_edits(wiki, item, edits, {1: ORCHARD, 2: KETTLE})
    assert [a["old"] for a in applied] == [" (not on the team list)"]
    assert [r["reason"] for r in rejected] == [
        "old occurs 4 times on the page (it must occur exactly once)",
        "the change touches a citation; citations are never edited",
        "the change is in the frontmatter, which code keeps",
        "not one of this item's pages",
        "no change",
    ]
    assert written == [page] and "not on the team list" not in (wiki / page).read_text()


def test_an_old_may_take_in_part_of_a_citation_it_leaves_unchanged(wiki: Path):
    """Acceptance A's two skipped edits: `old` ran on into the citation after the remark."""
    page = "source-2031-03-04-kettle-planning.md"
    item = {"patterns": ["(?i)not on the team list"], "part_pages": [page]}
    edits = [
        {"page": page, "old": '"The kettle budget', "new": '"The new kettle budget'},  # inserts
        {"page": page, "old": 'fourteenth"]. Pia', "new": 'fifteenth"]. Pia'},  # changes one
        {
            "page": page,
            "old": 'fourteenth"]. Pia Lund is not on the team list.',
            "new": 'fourteenth"].',
        },
    ]
    applied, rejected, written = rw.apply_edits(wiki, item, edits, {1: ORCHARD, 2: KETTLE})
    assert len(applied) == 1 and written == [page]
    assert [r["reason"] for r in rejected] == [
        "the change touches a citation; citations are never edited"
    ] * 2
    text = (wiki / page).read_text()
    assert "not on the team list" not in text and text.count(Q_KETTLE) == 1
    assert rw.changed_span("abcXdef", "abcdef") == (3, 4)
    assert rw.changed_span("abc", "abXc") == (2, 2)  # a pure insertion


def test_the_editor_keeps_lines_by_number_and_every_other_matching_line_is_counted(wiki: Path):
    """Acceptance A, run 2: the editor of part e1.2 left one stale remark (a person \"not on the
    team list\") with no replacement and no word about it. A matching line now gets a
    replacement or a keep; a line with neither is a decision the editor did not make."""
    entries = [
        {"page": "a.md", "old": "x", "new": "y"},
        {"page": "b.md", "line": 3, "keep": True},
        {"page": "b.md", "line": "L5", "keep": True},
        {"page": "c.md", "line": "all", "keep": True},
        {"page": "d.md", "lines": [1, "L2"], "keep": True},
    ]
    reps, keeps = rw.split_keeps(entries)
    assert reps == [entries[0]]
    assert keeps == {"b.md": {3, 5}, "c.md": "all", "d.md": {1, 2}}
    orchard, kettle = "source-2031-03-02-orchard-sync.md", "source-2031-03-04-kettle-planning.md"
    item = {"patterns": ["(?i)not on the team list"], "part_pages": [orchard, kettle]}
    before = wiki / ".wiki" / "work" / "before"
    before.mkdir(parents=True)
    for p in (orchard, kettle):
        (before / p).write_text((wiki / p).read_text())
    rw.apply_edits(
        wiki, item, [{"page": orchard, "old": " (not on the team list)", "new": ""}], {1: ORCHARD}
    )
    ((line_no, line),) = rw.page_hits((wiki / kettle).read_text(), [rw.re.compile("team list")])
    left, kept = rw.unaddressed_lines(wiki, item, {})
    assert left == [(kettle, line_no, line)] and kept == 0
    assert "got no replacement and is not kept" in rw.unaddressed_findings(left)[0]
    assert rw.unaddressed_lines(wiki, item, {kettle: {line_no}}) == ([], 1)
    assert rw.unaddressed_lines(wiki, item, {kettle: "all"}) == ([], 1)


def test_a_line_of_the_history_list_is_never_an_edits_to_change():
    """Code writes that list, and a dream puts free text beside a volume there; an edit of it
    would fail the History check, and the item with it."""
    vol = "history/ivo--2031-01-05--2031-01-20.md"
    page = (
        "---\ntitle: Ivo\n---\n\nIvo gave no reply.\n\n## History\n"
        f"- [2031-01-05 to 2031-01-20 \u00b7 2 entries]({vol}) \u2014 Ivo asked, with no reply\n"
    )
    assert rw.page_hits(page, [rw.re.compile("no reply")]) == [(5, "Ivo gave no reply.")]


# ---------------------------------------------------------------- material for a new page


def _pia(wiki: Path) -> rw.Material:
    return rw.gather_material(wiki, rw.compile_patterns([r"\bPia\b", "Lund"]), False)


def test_material_runs_in_date_order_one_heading_per_month(wiki: Path):
    """Acceptance A, run 2: one new person page cited November for 74 of its 78 citations while
    its material ran May to November. The material now reads in date order, month by month."""
    add_soil_walk(wiki)
    mat = _pia(wiki)
    rows = mat.text.splitlines()
    assert rows[0] == "# 2031-02 \u00b7 6 lines" and rows[7] == "# 2031-03 \u00b7 2 lines"
    assert rows[1].startswith("history/wren-talbot--2031-02-01--2031-02-28.md:")  # its own date
    assert all(r.startswith("source-2031-02-20-soil-walk.md:") for r in rows[2:7])  # s3's date
    assert rows[8].startswith("source-2031-03-02") and rows[9].startswith("source-2031-03-04")
    assert (mat.lines, mat.files, mat.cut) == (8, 4, False)
    assert mat.months == {"2031-02": [6, 6], "2031-03": [2, 2]}
    assert mat.cited == {"2031-02": 5, "2031-03": 3}  # by the month of each cited source
    assert mat.top["2031-02"][0] == ("source-2031-02-20-soil-walk.md", 5)
    assert "| 2031-02 | 6 | source-2031-02-20-soil-walk.md (5)" in rw.material_months_md(mat)


def test_a_cut_thins_every_month_instead_of_dropping_the_oldest(wiki: Path, monkeypatch):
    assert rw.fair_shares({"a": 100, "b": 10, "c": 1000}, 300) == {"b": 10, "a": 100, "c": 190}
    assert rw.fair_shares({"a": 100, "b": 100}, 100) == {"a": 50, "b": 50}
    add_soil_walk(wiki)
    whole = _pia(wiki)
    monkeypatch.setattr(rw, "MATERIAL_MAX_CHARS", len(whole.text) // 2)
    mat = _pia(wiki)
    assert mat.cut and sum(kept for kept, _ in mat.months.values()) == mat.lines < whole.lines
    assert all(kept >= 1 for kept, _ in mat.months.values())  # February keeps its share too
    assert sum(found for _, found in mat.months.values()) == whole.lines
    assert " lines of " in mat.text and "cut" in rw.material_months_md(mat)


def test_a_page_that_cites_nothing_from_a_heavy_month_is_named(wiki: Path):
    add_soil_walk(wiki)
    mat = _pia(wiki)
    dates = rw.SourceDates(wiki)
    narrow = f'Pia moved the review {Q_KETTLE} and [s1: "I will draft the pear row soil survey"].'
    gaps = rw.months_not_cited(narrow, mat.cited, dates)
    assert gaps == [("2031-02", 5)]  # March holds 3 citations: under BREADTH_MIN, not asked for
    finding = rw.breadth_finding("pia-lund.md", gaps, mat.cited)
    assert finding.startswith("pia-lund.md: the page cites no source from 2031-02 (5)")
    assert "62% of the material's citations" in finding
    assert (
        rw.months_not_cited(narrow + f" She keeps the soil records {Q_SOIL}.", mat.cited, dates)
        == []
    )
    assert rw.months_not_cited(narrow, {}, dates) == []


def test_an_edit_that_adds_a_citation_adds_its_source(wiki: Path):
    item = {"patterns": ["Ivo owns"], "part_pages": ["ivo.md"]}
    new = 'Ivo owns the firmware; Pia moved the review [s2: "The kettle budget review moves"] and'
    rw.apply_edits(wiki, item, [{"page": "ivo.md", "old": "Ivo owns the", "new": new}], {2: KETTLE})
    fm = ck.split_frontmatter((wiki / "ivo.md").read_text())[0]
    assert fm["sources"] == [ORCHARD, KETTLE]


# ---------------------------------------------------------------- verify


def test_every_paragraph_and_bullet_of_a_new_page_carries_a_citation():
    """Acceptance A, run 1: the builder wrote roll-up bullets, scope notes and \"see Current
    work\" entries with no citation (101 lines on 8 pages). Only lines with no claim pass."""
    cite = '[s1: "I will draft the pear row soil survey"]'
    text = (
        "---\ntitle: P\ntype: person\nsources: []\nlast_updated: 2031-01-01\n---\n# P\n\n"
        f"## Current state (as of 2031-03-04)\n\nPia drafts the survey {cite}.\n\n"
        "Where she stands:\n\n"  # a lead-in
        f"- **Survey.** {cite}\n"
        "- **Open asks on her:** the kettle review (see Current work).\n"  # a pointer, uncited
        "See [[wren-talbot]], [[ivo]].\n\n"
        "- See also [[ivo]] and [[wren-talbot]]\n\n"
        "## Positions\n\nHer own views; none is a team ruling.\n\n"  # a scope note
        f"| When | What |\n|---|---|\n| 2031-03-02 | {cite} |\n| 2031-03-03 | a row |\n\n"
        "<!-- note -->\n\n---\n\n```\nnot a claim\n```\n"
    )
    errs = ck.check_uncited_lines("p.md", text)
    assert [e.split(": ", 2)[2] for e in errs] == [
        '"Where she stands:"',
        '"- **Open asks on her:** the kettle review (see Current work)."',
        '"Her own views; none is a team ruling."',
        '"| 2031-03-03 | a row |"',
    ]
    assert {ck.check_kind(e) for e in errs} == {"uncited"}
    many = "".join(f"- claim {n}\n" for n in range(45))
    errs = ck.check_uncited_lines("p.md", many)
    assert len(errs) == ck.UNCITED_SHOWN + 1 and "and 5 more lines" in errs[-1]


# ---------------------------------------------------------------- index, log, notes


def test_index_line_goes_under_its_type_in_title_order(wiki: Path):
    ctx = rw.Ctx.load(wiki)
    idx = (wiki / "index.md").read_text()
    entry = "- [Pia Lund](pia-lund.md) \u00b7 2031-03-02 to 2031-03-04 \u00b7 Pia"
    out = rw.insert_index_line(idx, entry, "person", ctx, "People").splitlines()
    assert out[out.index(entry) - 1].startswith("- [Ivo]")
    assert out[out.index(entry) + 1].startswith("- [Wren Talbot]")
    topic = "- [Soil](soil.md) \u00b7 2031-03-02 \u00b7 Soil"
    out = rw.insert_index_line(idx, topic, "topic", ctx, "Topics").splitlines()
    assert out[out.index("## Topics") :][:3] == ["## Topics", "", topic]
    assert out.index("## Topics") < out.index("## Sources")


def test_index_entry_dates_a_page_by_its_sources(wiki: Path):
    text = (
        f"---\ntitle: Pia Lund\ntype: person\nsources:\n  - {ORCHARD}\n  - {KETTLE}\n"
        "last_updated: 2031-03-05\n---\n# Pia Lund\n"
    )
    line = rw.index_entry(wiki, "pia-lund.md", text, " On the soil\nsurvey. ")
    assert (
        line
        == "- [Pia Lund](pia-lund.md) \u00b7 2031-03-02 to 2031-03-04 \u00b7 On the soil survey."
    )


def test_new_page_frontmatter_is_set_by_code(wiki: Path):
    item = {"title": "Pia Lund", "fm_type": "person"}
    draft = (
        "---\ntitle: Whatever\ntype: people\n---\n# Pia Lund\n\n## Current state (as of 2099-01-01)\n\n"
        'x [s2: "The kettle budget review moves"] y [s1: "I will draft the pear row"]\n'
    )
    out = rw.sync_frontmatter(wiki, draft, item, {1: ORCHARD, 2: KETTLE})
    fm, body = ck.split_frontmatter(out)
    assert fm["title"] == "Pia Lund" and fm["type"] == "person"
    assert fm["sources"] == [KETTLE, ORCHARD] and str(fm["last_updated"]) == rw.today()
    assert "## Current state (as of 2031-03-04)" in body and out.count("\n---\n\n# Pia Lund") == 1


def test_record_plan_advances_the_baseline_and_keeps_plan_md(wiki: Path):
    rw.mark_applied(wiki, "r0")
    (wiki / "lens.md").write_text(LENS_NEW)
    plan = {
        "plan_id": "p1",
        "made": "2031-03-06T00:00:00Z",
        "lens_sha256": rw.sha256_text(LENS_NEW),
        "lens_text": LENS_NEW,
        "baseline_lens_sha256": rw.sha256_text(LENS),
        "corrections": {},
        "triggers": [
            {"planner": "lens", "key": "lens.md", "title": "lens.md changed", "covered": True}
        ],
        "items": [
            {"id": "c1", "kind": "create", "slug": "x", "status": "applied", "trigger": "lens.md"}
        ],
        "generated": {},
    }
    rw.save_plan(wiki, plan)
    rw.record_plan(wiki, plan, "r1")
    assert rw.applied_lens(wiki) == LENS_NEW and rw.detect_all(wiki) == []
    assert not (wiki / rw.PLAN_REL).exists() and "Complete" in (wiki / rw.PLAN_MD_REL).read_text()
    assert json.loads((wiki / rw.APPLIED_REL).read_text())["history"][-1]["plan_id"] == "p1"

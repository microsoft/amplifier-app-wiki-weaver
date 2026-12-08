"""Fake models for pipeline/reweave.dot's box nodes, over the tests/rwfix.py wiki. Each takes
the corpus and writes what its box node writes; WW_FAKE_MODE (comma-separated) changes them:

    bad-build        the builder always cites a quote no source has (the item is held)
    bad-build-once   only its first draft does (the retry passes)
    uncited-once     the builder's first draft has a bullet with no citation (the retry passes)
    planner-junk     the plan step writes no JSON, twice (the run stops)
    edit-pages       the editor edits the page files itself instead of writing edits.json
    guard-once       the editor's first edits.json adds a replacement the guards skip
    guard-always     every edits.json adds it (skipped on the second attempt, and listed)
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

TEAM_NEW = "The team: Wren Talbot, Ivo Marsh, Pia Lund."


def _mode() -> set[str]:
    return {m.strip() for m in os.environ.get("WW_FAKE_MODE", "").split(",") if m.strip()}


def plan(c: Path) -> bool:
    work = c / ".wiki" / "work"
    text = (work / "plan_input.md").read_text()
    if "planner-junk" in _mode():
        (work / "plan_items.json").write_text("not json")
        return True
    if text.startswith("# Reweave planning: the lens planner"):
        out = {
            "items": [
                {
                    "kind": "create",
                    "trigger": "lens.md",
                    "slug": "pia-lund",
                    "type": "people",
                    "title": "Pia Lund",
                    "because": TEAM_NEW,
                    "why": "The lens now names Pia Lund on the team, and she has no page.",
                    "patterns": [r"\bPia\b", "Lund"],
                },
                {
                    "kind": "create",
                    "trigger": "lens.md",
                    "slug": "ivo-marsh",
                    "type": "people",
                    "title": "Ivo Marsh",
                    "because": TEAM_NEW,
                    "why": "The lens now gives Ivo's full name.",
                    "patterns": [r"\bIvo\b"],
                },
                {
                    "kind": "edit",
                    "trigger": "lens.md",
                    "why": "Pia Lund is on the team now.",
                    "instruction": "Remove remarks that a person is not on the team list; keep the rest.",
                    "patterns": ["(?i)not on the team list"],
                    "history_note": (
                        "What's wrong: history volumes say Pia Lund is not on the team list.\n"
                        "Fix: read those remarks as out of date.\n"
                        "Why: the lens team line names her since this change."
                    ),
                },
            ],
            "no_change": [{"trigger": "lens.md", "what": "Ivo Marsh", "why": "Ivo has a page"}],
        }
    else:
        keys = re.findall(
            r"^## correction (?:new|changed): .* \(trigger: (.+)\)$", text, re.MULTILINE
        )
        out = {
            "items": [
                {
                    "kind": "edit",
                    "trigger": k,
                    "why": "Silence is not information about a person.",
                    "instruction": "Remove remarks that someone did not reply; keep the facts.",
                    "patterns": ["(?i)no reply"],
                    "types": ["person"],
                }
                for k in keys
            ]
        }
    (work / "plan_items.json").write_text(json.dumps(out))
    return True


def build(c: Path) -> bool:
    work = c / ".wiki" / "work"
    retry = (work / "findings.md").exists()
    mode = _mode()
    bad = "bad-build" in mode or ("bad-build-once" in mode and not retry)
    q = (
        '[s2: "words that no source has anywhere at all"]'
        if bad
        else ('[s2: "The kettle budget review moves to the fourteenth"]')
    )
    uncited = "uncited-once" in mode and not retry
    page = (
        "---\ntitle: Pia\ntype: person\nsources: []\nlast_updated: 2031-01-01\n---\n\n"
        "# Pia Lund\n\n## Current state (as of 2031-12-31)\n\n"
        'Pia Lund drafts the pear row soil survey [s1: "I will draft the pear row soil survey"].\n\n'
        + ("- **Open:** the kettle review, see Current work.\n\n" if uncited else "")
        + "## Current work\n\n"
        f"- **2031-03-04 (Kettle Planning):** she moved the kettle review {q}. See [[wren-talbot]].\n\n"
        "## Commitments\n\n"
        '- **2031-03-02 (Orchard Sync):** the soil survey [s1: "I will draft the pear row soil survey"].\n'
    )
    (work / "draft.md").write_text(page)
    (work / "index_line.txt").write_text("Pia Lund on the soil survey and the kettle review\n")
    return True


REMARKS = {
    "team list": {" (not on the team list)": "", " Pia Lund is not on the team list.": ""},
    "reply": {"; no reply recorded": ""},
}


def edit(c: Path) -> bool:
    work = c / ".wiki" / "work"
    text = (work / "item.md").read_text()
    rules = next(v for k, v in REMARKS.items() if k in text.split("## How to edit")[0])
    edits, page = [], None
    for line in text.splitlines():
        if line.startswith("### "):
            page = line[4:].strip()
        elif page and re.match(r"L\d+: ", line):
            for old, new in rules.items():
                if old in line:
                    edits.append({"page": page, "old": old, "new": new, "why": "stale remark"})
    mode = _mode()
    if "edit-pages" in mode:
        for e in edits:
            p = c / e["page"]
            p.write_text(p.read_text().replace(e["old"], e["new"]))
        edits = []
    retry = (work / "findings.md").exists()
    if edits and ("guard-always" in mode or ("guard-once" in mode and not retry)):
        # " the " occurs more than once on every fixture page: the guards skip it
        edits.append({"page": edits[0]["page"], "old": " the ", "new": " a ", "why": "too broad"})
    (work / "edits.json").write_text(json.dumps(edits))
    return True

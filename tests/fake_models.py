"""Fake models for pipeline/reweave.dot's box nodes, over the tests/rwfix.py wiki. Each takes
the corpus and writes what its box node writes; WW_FAKE_MODE (comma-separated) changes them:

    bad-build        the builder always cites a quote no source has (the item is held)
    bad-build-once   only its first draft does (the retry passes)
    uncited-once     the builder's first draft has a bullet with no citation (the retry passes)
    planner-junk     the plan step writes no JSON, twice (the run stops)
    edit-pages       the editor edits the page files itself instead of writing edits.json
    guard-once       the editor's first edits.json adds a replacement the guards skip
    guard-always     every edits.json adds it (skipped on the second attempt, and listed)
    miss-once        the editor's first edits.json leaves out its last replacement, keeping
                     nothing in its place (the retry decides it)
    miss-always      every edits.json leaves it out (listed as left with no decision)
    keep-kettle      the editor keeps the kettle page's matching line instead of editing it
    no-edits:<page>  the editor writes nothing for an item on that page (the item is held)
    wide-on-retry    sent back for months it does not cite, the builder adds the February
                     soil walk (tests/rwfix.py add_soil_walk)
    rewrite-other    the editor also rewrites a line no pattern matches and adds an uncited
                     line after the one it fixes (the guards skip both)
    copy-bad-quote   the builder copies a quote that stands on ivo.md but is not in its source
    orphan-in-build  the builder starts a process (as a model's tool call would) that writes
                     orphan-late.md into the wiki 5 s later, records its PID in ../orphan.pid,
                     then the run is killed (SIGTERM to the CLI, its parent; code review M6)
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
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
    findings = (work / "findings.md").read_text() if retry else ""
    soil = (
        "- **2031-02-20 (Soil Walk):** she looks after the soil records "
        '[s3: "I look after the soil records for every orchard row"].\n\n'
        if "wide-on-retry" in mode and "cites no source from" in findings
        else ""
    )
    bad_copy = (
        '- **2031-03-02:** Ivo and the firmware [s1: "Ivo promised the firmware by Monday morning"].\n\n'
        if "copy-bad-quote" in mode
        else ""
    )
    page = (
        "---\ntitle: Pia\ntype: person\nsources: []\nlast_updated: 2031-01-01\n---\n\n"
        "# Pia Lund\n\n## Current state (as of 2031-12-31)\n\n"
        'Pia Lund drafts the pear row soil survey [s1: "I will draft the pear row soil survey"].\n\n'
        + ("- **Open:** the kettle review, see Current work.\n\n" if uncited else "")
        + "## Current work\n\n"
        f"- **2031-03-04 (Kettle Planning):** she moved the kettle review {q}. See [[wren-talbot]].\n\n"
        + soil
        + bad_copy
        + "## Commitments\n\n"
        '- **2031-03-02 (Orchard Sync):** the soil survey [s1: "I will draft the pear row soil survey"].\n'
    )
    (work / "draft.md").write_text(page)
    (work / "index_line.txt").write_text("Pia Lund on the soil survey and the kettle review\n")
    if "orphan-in-build" in mode:
        pid_file = c.parent / "orphan.pid"
        late = c / "orphan-late.md"
        code = (
            "import os, time\n"
            f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
            "time.sleep(5)\n"
            f"open({str(late)!r}, 'w').write('written after the run was stopped\\n')\n"
        )
        subprocess.Popen([sys.executable, "-c", code])
        for _ in range(200):
            if pid_file.exists() and pid_file.read_text():
                break
            time.sleep(0.05)
        os.kill(os.getppid(), signal.SIGTERM)  # the CLI: graphwalk, which runs this, is its child
        time.sleep(60)
    return True


REMARKS = {
    "team list": {" (not on the team list)": "", " Pia Lund is not on the team list.": ""},
    "reply": {"; no reply recorded": ""},
}


def edit(c: Path) -> bool:
    work = c / ".wiki" / "work"
    text = (work / "item.md").read_text()
    rules = next(v for k, v in REMARKS.items() if k in text.split("## How to edit")[0])
    mode = _mode()
    if any(f"no-edits:{p}" in mode for p in re.findall(r"^### (.+)$", text, re.MULTILINE)):
        return True
    edits, page = [], None
    for line in text.splitlines():
        if line.startswith("### "):
            page = line[4:].strip()
        elif page and (m := re.match(r"L(\d+): ", line)):
            if "keep-kettle" in mode and "kettle" in page:
                edits.append({"page": page, "line": int(m.group(1)), "keep": True, "why": "kept"})
                continue
            for old, new in rules.items():
                if old in line:
                    edits.append({"page": page, "old": old, "new": new, "why": "stale remark"})
    if "edit-pages" in mode:
        for e in edits:
            p = c / e["page"]
            p.write_text(p.read_text().replace(e["old"], e["new"]))
        edits = []
    retry = (work / "findings.md").exists()
    if edits and ("miss-always" in mode or ("miss-once" in mode and not retry)):
        edits = edits[:-1]
    if edits and ("guard-always" in mode or ("guard-once" in mode and not retry)):
        # " the " occurs more than once on every fixture page: the guards skip it
        edits.append({"page": edits[0]["page"], "old": " the ", "new": " a ", "why": "too broad"})
    orchard = "source-2031-03-02-orchard-sync.md"
    if "rewrite-other" in mode and any(e.get("page") == orchard for e in edits):
        survey = '[s1: "I will draft the pear row soil survey"].'
        edits += [
            {
                "page": orchard,
                "old": "Wren Talbot set the rollout for Friday",
                "new": "Wren Talbot cancelled the rollout and left the team",
                "why": "not asked for",
            },
            {
                "page": orchard,
                "old": survey,
                "new": survey + "\nThe orchard project was cancelled in March.",
                "why": "not asked for",
            },
        ]
    (work / "edits.json").write_text(json.dumps(edits))
    return True

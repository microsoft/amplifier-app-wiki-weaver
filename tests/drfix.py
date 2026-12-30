"""The tests/rwfix.py wiki made ready to dream: a third source, history volumes its pages list, a
topic page, a page of a type with no Current state; and a fake engine that walks dream.dot with
the fake models of tests/fake_dreams.py."""

from __future__ import annotations

import json
import re
from pathlib import Path

from rwfix import (
    KETTLE,
    LENS,
    ORCHARD,
    Q_FIRM,
    Q_KETTLE,
    Q_ROLL,
    Q_SOIL,
    SOIL,
    TESTS,
    _page,
    add_soil_walk,
    git,
    make_wiki,
    ww,
)
from rwfix import fake_engine as rw_fake_engine

from wiki_weaver import dream as dr

DREAM_LENS = LENS.replace(
    "- **topics:** cross-cutting subjects.\n",
    "- **topics:** cross-cutting subjects.\n  Keep: Decision list \u2014 one line per decision\n"
    "- **decisions:** settled questions, dated.\n  Current state: none\n",
)
Q_CLAY = '[s3: "The clay under the pear rows needs drainage"]'
Q_QUOTE = '[s3: "I will send the drainage quote to Wren"]'
WREN, IVO, ROLLOUT = "wren-talbot.md", "ivo.md", "orchard-rollout.md"
V_WREN = "history/wren-talbot--2031-02-01--2031-02-28.md"
V_IVO = "history/ivo--2031-01-05--2031-01-20.md"
IVO_VOLUME = (
    "---\ntitle: Ivo - history\ntype: history\nhistory_of: ivo.md\nsources: []\n---\n\n"
    "History of [[ivo]]: entries dated 2031-01-05 to 2031-01-20, moved here unchanged.\n\n"
    "## Current work\n\n"
    f"- **2031-01-20:** Wren Talbot told Ivo to leave the pear rows for later {Q_CLAY}.\n\n"
    f"- **2031-01-05:** Ivo kept the soil records then {Q_SOIL}.\n"
)
ROLLOUT_PAGE = _page(
    "Orchard rollout",
    "topics",
    [ORCHARD, KETTLE],
    f"# Orchard rollout\n\n## Current state (as of 2031-03-02)\n\nThe rollout is on {Q_ROLL}.\n\n"
    f"## Decision list\n\n- 2031-03-02 \u00b7 ship on Friday \u00b7 in force {Q_ROLL}\n\n"
    f"## Updates\n\n- **2031-03-04 (Kettle Planning):** the review moved {Q_KETTLE}.\n\n"
    f"- **2031-03-02 (Orchard Sync):** Wren Talbot set the date {Q_ROLL}.\n",
)
DECISIONS_PAGE = _page(
    "Decisions",
    "decisions",
    [ORCHARD],
    f"# Decisions\n\n## 2031-03-02\n\n- Wren Talbot ships on Friday {Q_ROLL}.\n",
)


def item(vol: str, n: int = 1) -> str:
    first, last = re.findall(r"\d{4}-\d{2}-\d{2}", vol)[:2]
    return f"- [{first} to {last} \u00b7 {n} entries]({vol})\n"


def commit(w: Path, message: str) -> None:
    git(w, "add", "-A")
    git(w, "commit", "-qm", message)


def dream_wiki(root: Path, lens: str = DREAM_LENS) -> Path:
    """Four pages to dream or skip: Wren Talbot and Ivo (each with a volume), the orchard
    rollout (a kept section, no history), and decisions, whose type has no Current state."""
    w = make_wiki(root, lens)
    add_soil_walk(w)
    for name, vol in ((WREN, V_WREN), (IVO, V_IVO)):
        p = w / name
        p.write_text(p.read_text() + "\n## History\n" + item(vol))
    (w / V_IVO).write_text(IVO_VOLUME)
    (w / ROLLOUT).write_text(ROLLOUT_PAGE)
    (w / "decisions.md").write_text(DECISIONS_PAGE)
    idx = w / "index.md"
    more = (
        "## Topics\n\n- [Orchard rollout](orchard-rollout.md) \u00b7 2031-03-02 \u00b7 The rollout\n\n"
        "## Decisions\n\n- [Decisions](decisions.md) \u00b7 2031-03-02 \u00b7 What is settled\n\n"
    )
    idx.write_text(idx.read_text().replace("## Sources\n", more + "## Sources\n"))
    commit(w, "ready to dream")
    return w


def fake_engine(tmp: Path, mode: str = "") -> dict[str, str]:
    """rwfix's fake engine with the dream's fake models (tests/fake_dreams.py), which log each
    call to <tmp>/calls.jsonl."""
    env = rw_fake_engine(tmp, mode)
    return {**env, "WW_FAKE_MODELS": str(TESTS / "fake_dreams.py")}


def dream(w: Path, *args: str, mode: str = "", env: dict | None = None) -> tuple[int, dict, str]:
    """`wiki-weaver dream`: (exit code, its record, what it printed)."""
    r = ww("dream", "--wiki", str(w), *args, env={**fake_engine(w.parent, mode), **(env or {})})
    last = w / dr.LAST_REL
    data = json.loads(last.read_text()) if last.exists() else {}
    return r.returncode, data, r.stdout + r.stderr


def calls(w: Path, *nodes: str) -> list[dict]:
    """The model calls so far (those of ``nodes``, when given), in order: {run, node, page,
    files}, with the text of each file the step was given."""
    log = w.parent / "calls.jsonl"
    rows = [json.loads(ln) for ln in log.read_text().splitlines()] if log.exists() else []
    return [r for r in rows if not nodes or r["node"] in nodes]


def called(w: Path) -> list[str]:
    """The model calls so far as `<node> <page>`, or `<node>` when it is on no one page."""
    return [f"{r['node']} {r['page']}".strip() for r in calls(w)]


def outcomes(data: dict) -> dict[str, tuple[str, str]]:
    """{page: (story, now)} from a run's record."""
    return {p["page"]: (p["story"], p["now"]) for p in data["pages"]}


__all__ = ["Q_FIRM", "Q_QUOTE", "SOIL"]  # used by the tests that import this module

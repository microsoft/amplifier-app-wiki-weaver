"""A small built wiki for the reweave tests, and a fake engine to run reweave.dot over it.

The wiki: a lens whose team line names two people; two retained sources in the ledger (s1,
s2); person pages for Wren Talbot and, by first name only, Ivo; two source summary pages that
say Pia Lund "is not on the team list"; a history volume that says it too; index.md and log.md;
all committed. LENS_NEW names Pia Lund and Ivo's full name on the team line.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from wiki_weaver import cli

TESTS = Path(__file__).resolve().parent

LENS = """# Lens

## Purpose
Track the orchard team: who works on what, and what they committed to.

## What matters
Commitments and who made them.

## People
The team: Wren Talbot, Ivo.

## Question shapes
"Who is working on Y?"

## Page types
- **people:** one page per person on the team.
  Current state covers: what they work on now.
  Sections: Current work · Commitments
- **topics:** cross-cutting subjects.

## Owner
Gurkaran
"""
TEAM_NEW = "The team: Wren Talbot, Ivo Marsh, Pia Lund."
LENS_NEW = LENS.replace("The team: Wren Talbot, Ivo.", TEAM_NEW)

ORCHARD = "2031-03-02 Orchard Sync.md"
KETTLE = "2031-03-04 Kettle Planning.md"
SOURCES = {
    ORCHARD: (
        "---\ntitle: Orchard Sync\ndate: 2031-03-02\nkind: transcript\n---\n\n"
        "# Transcript: Orchard Sync\n\n"
        "Wren Talbot: The orchard sensor rollout ships on Friday the seventh.\n"
        "Ivo Marsh: I will own the gateway firmware and report back by Thursday.\n"
        "Pia Lund: I will draft the pear row soil survey before the rollout.\n"
    ),
    KETTLE: (
        "---\ntitle: Kettle Planning\ndate: 2031-03-04\nkind: transcript\n---\n\n"
        "# Transcript: Kettle Planning\n\n"
        "Pia Lund: The kettle budget review moves to the fourteenth of March.\n"
        "Wren Talbot: Fine by me, the orchard comes first this month.\n"
    ),
}
Q_ROLL = '[s1: "The orchard sensor rollout ships on Friday"]'
Q_FIRM = '[s1: "I will own the gateway firmware"]'
Q_SURVEY = '[s1: "I will draft the pear row soil survey"]'
Q_KETTLE = '[s2: "The kettle budget review moves to the fourteenth"]'


def _page(title: str, kind: str, sources: list[str], body: str) -> str:
    srcs = "".join(f"  - {s}\n" for s in sources)
    return f"---\ntitle: {title}\ntype: {kind}\nsources:\n{srcs}last_updated: 2031-03-05\n---\n\n{body}"


PAGES = {
    "wren-talbot.md": _page(
        "Wren Talbot",
        "person",
        [ORCHARD],
        "# Wren Talbot\n\n## Current state (as of 2031-03-02)\n\n"
        f"Wren Talbot leads the orchard rollout {Q_ROLL}.\n\n## Current work\n\n"
        f"- **2031-03-02 (Orchard Sync):** the rollout is set for Friday {Q_ROLL}; she asked Ivo "
        "for a firmware date; no reply recorded.\n\n## Commitments\n\n"
        f"- **2031-03-02:** ship the sensors {Q_ROLL}.\n",
    ),
    "ivo.md": _page(
        "Ivo",
        "person",
        [ORCHARD],
        "# Ivo\n\n## Current state (as of 2031-03-02)\n\n"
        f"Ivo owns the gateway firmware {Q_FIRM}.\n\n## Current work\n\n"
        f"- **2031-03-02 (Orchard Sync):** gateway firmware {Q_FIRM}.\n",
    ),
    "source-2031-03-02-orchard-sync.md": _page(
        "Orchard Sync",
        "source",
        [ORCHARD],
        "# Orchard Sync\n\n"
        f"- Wren Talbot set the rollout for Friday {Q_ROLL}.\n"
        f"- Ivo will own the firmware {Q_FIRM}.\n"
        f"- Pia Lund (not on the team list) will draft the soil survey {Q_SURVEY}.\n",
    ),
    "source-2031-03-04-kettle-planning.md": _page(
        "Kettle Planning",
        "source",
        [KETTLE],
        "# Kettle Planning\n\n"
        f"Pia Lund moved the kettle review {Q_KETTLE}. Pia Lund is not on the team list.\n",
    ),
}
HISTORY = {
    "history/wren-talbot--2031-02-01--2031-02-28.md": (
        "# Wren Talbot: 2031-02-01 to 2031-02-28\n\n## Current work\n\n"
        f"- **2031-02-10:** Pia Lund, not on the team list, joined the call {Q_ROLL}.\n"
    )
}
INDEX = (
    "# Index\n\n## People\n\n"
    "- [Ivo](ivo.md) \u00b7 2031-03-02 \u00b7 Ivo on the gateway firmware\n"
    "- [Wren Talbot](wren-talbot.md) \u00b7 2031-03-02 \u00b7 Wren Talbot on the orchard rollout\n\n"
    "## Sources\n\n"
    "- [Orchard Sync](source-2031-03-02-orchard-sync.md) \u00b7 s1 \u00b7 2031-03-02 \u00b7 The sync\n"
    "- [Kettle Planning](source-2031-03-04-kettle-planning.md) \u00b7 s2 \u00b7 2031-03-04 \u00b7 Kettle\n"
)
LOG = "# Log\n\n## 2031-03-05 \u00b7 ingest-20310305T000000.000000Z\n\nTwo sources ingested.\n"


def git(w: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=w,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def make_wiki(root: Path, lens: str = LENS) -> Path:
    w = root / "wiki"
    w.mkdir(parents=True)
    cli.scaffold(w)
    (w / "lens.md").write_text(lens)
    (w / "history").mkdir()
    rows = []
    for n, (name, text) in enumerate(SOURCES.items(), 1):
        (w / "_sources" / name).write_text(text)
        sha = hashlib.sha256(text.encode()).hexdigest()
        rows.append(
            {
                "source": name,
                "source_id": n,
                "hash": sha,
                "status": "converged",
                "converged": True,
                "reason": "",
                "failure_kind": "",
                "failed_to": "",
                "timestamp": "2031-03-05T00:00:00",
            }
        )
    (w / ".wiki" / ".processed.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    for name, text in {**PAGES, **HISTORY, "index.md": INDEX, "log.md": LOG}.items():
        (w / name).write_text(text)
    git(w, "add", "-A")
    git(w, "commit", "-qm", "built wiki")
    return w


SOIL = "2031-02-20 Soil Walk.md"
SOIL_TEXT = (
    "---\ntitle: Soil Walk\ndate: 2031-02-20\nkind: transcript\n---\n\n# Transcript: Soil Walk\n\n"
    "Pia Lund: I look after the soil records for every orchard row we plant.\n"
    "Pia Lund: The clay under the pear rows needs drainage before spring.\n"
    "Pia Lund: I will send the drainage quote to Wren by the end of February.\n"
    "Pia Lund: The apple rows drain well and need nothing this year.\n"
    "Pia Lund: I keep the soil samples in the shed behind the kettle house.\n"
)
Q_SOIL = '[s3: "I look after the soil records for every orchard row"]'


def add_soil_walk(w: Path) -> None:
    """An older source (s3, February) and its summary page, with five lines on Pia Lund: her
    material then spans two months, and the February one holds most of it."""
    (w / "_sources" / SOIL).write_text(SOIL_TEXT)
    row = {
        "source": SOIL,
        "source_id": 3,
        "hash": hashlib.sha256(SOIL_TEXT.encode()).hexdigest(),
        "status": "converged",
        "converged": True,
        "reason": "",
        "failure_kind": "",
        "failed_to": "",
        "timestamp": "2031-03-05T00:00:00",
    }
    with (w / ".wiki" / ".processed.jsonl").open("a") as f:
        f.write(json.dumps(row) + "\n")
    lines = [
        Q_SOIL,
        '[s3: "The clay under the pear rows needs drainage"]',
        '[s3: "I will send the drainage quote to Wren"]',
        '[s3: "The apple rows drain well and need nothing"]',
        '[s3: "I keep the soil samples in the shed"]',
    ]
    body = "# Soil Walk\n\n" + "".join(f"- Pia Lund on the soil {q}.\n" for q in lines)
    (w / "source-2031-02-20-soil-walk.md").write_text(_page("Soil Walk", "source", [SOIL], body))
    git(w, "add", "-A")
    git(w, "commit", "-qm", "an older source")


Q_RIDE = '[s1: "rollout ships on Friday the seventh"]'
RIDE_LIVE, RIDE_OLD = 12, 10  # Pia Lund's lines on rollout.md and on its history volume


def add_rollout_hub(w: Path) -> None:
    """A topic hub, rollout.md, and a history volume rolled off it, with 22 lines on Pia Lund
    that all cite s1's rollout words (Q_RIDE): the largest hub of her material by far, which a
    page citing only her soil survey and the kettle review neither cites from nor links."""
    live = "".join(
        f"- **2031-03-02:** Pia Lund checks pear row {n} before the rollout {Q_RIDE}.\n"
        for n in range(1, RIDE_LIVE + 1)
    )
    body = (
        "# Rollout\n\n## Current state (as of 2031-03-02)\n\n"
        f"The sensors go out on Friday {Q_RIDE}.\n\n## Work\n\n{live}\n## History\n\n"
        "- [2031-03-01 to 2031-03-01 \u00b7 10 entries](history/rollout--2031-03-01--2031-03-01.md)\n"
    )
    (w / "rollout.md").write_text(_page("Rollout", "topic", [ORCHARD], body))
    old = "".join(
        f"- **2031-03-01:** Pia Lund walked apple row {n} for the rollout {Q_RIDE}.\n"
        for n in range(1, RIDE_OLD + 1)
    )
    (w / "history" / "rollout--2031-03-01--2031-03-01.md").write_text(
        "---\ntitle: Rollout \u2014 history, 2031-03-01 to 2031-03-01\ntype: history\n"
        f"history_of: rollout.md\nsources:\n- {ORCHARD}\nlast_updated: 2031-03-01\n---\n\n"
        f"History of [[rollout]]: entries dated 2031-03-01 to 2031-03-01.\n\n## Work\n\n{old}"
    )
    git(w, "add", "-A")
    git(w, "commit", "-qm", "a topic hub")


def snapshot(w: Path, sub: str = "") -> dict[str, str]:
    """sha256 of every file under ``w``/``sub`` (git and run output aside)."""
    base = w / sub if sub else w
    out = {}
    for p in sorted(base.rglob("*")):
        rel = p.relative_to(w).as_posix()
        if p.is_file() and not rel.startswith((".git/", ".wiki/runs/")):
            out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def fake_engine(tmp: Path, mode: str = "") -> dict[str, str]:
    """An environment whose `dot-runner` is tests/graphwalk.py with the fake models of
    tests/fake_models.py (WW_FAKE_MODE selects their behaviour)."""
    bindir = tmp / "fakebin"
    bindir.mkdir(exist_ok=True)
    exe = bindir / "dot-runner"
    exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{TESTS / "graphwalk.py"}" "$@"\n')
    exe.chmod(0o755)
    return {
        **os.environ,
        "PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}",
        "WW_FAKE_MODELS": str(TESTS / "fake_models.py"),
        "WW_FAKE_MODE": mode,
        "ANTHROPIC_API_KEY": "test-key-not-used",
    }


def ww(*args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "wiki_weaver.cli", *args],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )

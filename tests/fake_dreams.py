"""Fake models for pipeline/dream.dot's box nodes, over the tests/drfix.py wiki. Each takes the
corpus and writes what its box node writes. Every call is logged to ../calls.jsonl with the files
it was given, and leaves the status.json the engine leaves. WW_FAKE_MODE (comma-separated) changes
them. A mode may be kept to one page (`fail-story:ivo.md`), and as `<mode>-once` it holds for the
node's first call on a page in a run only:

    fail-<node>     the model step fails: the provider is overloaded
    silent-<node>   it writes nothing
    bad-note        the notes hold one whose citation is in no history file
    miss-file       the notes leave out the last file of the batch
    story-none      the subject has no turning points
    story-bad       the story cites a quote that no source has
    now-bad         so does the Current state
    now-same        the new Current state is the old one, word for word
    lost            the comparison finds an old claim lost
    missing         it finds nothing for or against an old claim whose quote stands
    unsupported     it finds a new claim without support
    overtaken       it finds an old claim overtaken
    no-gain         it finds that nothing is gained
    spoil-quote     it also puts a quote no source has into the new section, in the scratch file
                    that carries it, once that section was checked
    spoil-page      it adds a section of its own there
    junk-<node>     the comparison, or the step across the pages, answers with no JSON
    all-links       the step across the pages proposes a link from every page to every other
    edit-pages      the story step also edits the page, and another one, itself
    term-in-now     the run is stopped (SIGTERM to the CLI) while the Current state is written
    kill-in-now     the run is killed outright there (SIGKILL), its engine with it
"""

from __future__ import annotations

import json
import os
import re
import signal
import time
from pathlib import Path

CITE = re.compile(r'\[s\d+: "[^"]+"\]')
NOWHERE = '[s1: "words that no source has anywhere at all"]'
DAY = r"\d{4}-\d{2}-\d{2}"


class Call:
    """One call of box node ``node``: what it was given, logged, and how it ends."""

    def __init__(self, c: Path, node: str) -> None:
        self.c, self.node, self.work = c, node, c / ".wiki" / "work"
        self.page = json.loads((self.work / "dr_current.json").read_text()).get("page", "")
        self.files = {p.name: p.read_text() for p in sorted(self.work.glob("*.md"))}
        self.run = max((c / ".wiki" / "runs").glob("dream-*"))
        log = c.parent / "calls.jsonl"
        before = [json.loads(ln) for ln in log.read_text().splitlines()] if log.exists() else []
        me = {"run": self.run.name, "node": node, "page": self.page}
        self.nth = len({r["run"] for r in before} | {self.run.name})  # this run, counted from 1
        self.first = not any(me.items() <= r.items() for r in before)
        with log.open("a") as f:
            f.write(json.dumps({**me, "files": self.files}) + "\n")

    def on(self, mode: str) -> bool:
        have = {m.strip() for m in os.environ.get("WW_FAKE_MODE", "").split(",")}
        want = [mode, f"{mode}-once"] if self.first else [mode]
        return any(m in have or f"{m}:{self.page}" in have for m in want)

    def end(self, name: str, text: str) -> bool:
        """The step's end: its answer in ``name``, or the failure a mode asks for."""
        ok = not self.on(f"fail-{self.node}")
        status = {"status": "success"} if ok else {"status": "fail", "failure_reason": "HTTP 529"}
        logs = max((self.run / "engine").glob("pass-*")) / self.node
        logs.mkdir(exist_ok=True)
        (logs / "status.json").write_text(json.dumps(status))
        if ok and not self.on(f"silent-{self.node}"):
            (self.work / name).write_text(text)
        return ok


def cited(record: str) -> list[tuple[str, str, str]]:
    """(date, citation, its history file or "") for each cited line of record.md, oldest first."""
    out, under = [], ""
    for ln in record.splitlines():
        if ln.startswith("#"):
            m = re.match(r"### (history/\S+\.md)", ln)
            under = m.group(1) if m else ""
        m = re.match(r"(\S+\.md): (.*)$", ln)
        rel, text = m.groups() if m else (under, ln)
        if (cite := CITE.search(text)) and (day := re.search(DAY, text)):
            out.append((day.group(0), cite.group(0), rel if rel.startswith("history/") else ""))
    return sorted(out)


def notes(c: Path) -> bool:
    call = Call(c, "notes")
    batch = call.files["history_batch.md"]
    shown = re.findall(
        r"^----- (\S+\.md)(?:, part \d+ of \d+)? BEGINS -----\n(.*?)^----- \1",
        batch,
        re.DOTALL | re.MULTILINE,
    )
    out = []
    for vol, body in shown[:-1] if call.on("miss-file") else shown:
        out.append(f"### {vol}\nSummary: What {Path(vol).stem.split('--')[0]} did early on\n")
        for day, text in re.findall(rf"^- \*\*({DAY})[^*]*\*\* (.*)$", body, re.MULTILINE):
            out.append(f"- {day}: {text}\n")
        if call.on("bad-note"):
            out.append(f"- 2031-01-01: Something nobody wrote down {NOWHERE}\n")
        out.append("\n")
    return call.end("dream_out.md", "".join(out))


def story(c: Path) -> bool:
    call = Call(c, "story")
    day, cite, vol = cited(call.files["record.md"])[0]
    cite = NOWHERE if call.on("story-bad") else cite
    entry = f"- {day}: It began there {cite}" + (f" (\u2192 {vol})" if vol else "")
    if call.on("edit-pages"):
        for name in (call.page, "decisions.md"):
            (c / name).write_text("the model wrote over this page\n")
    said = "None." if call.on("story-none") else entry
    return call.end("dream_out.md", f"## Turning points\n\n{said}\n")


def now(c: Path) -> bool:
    call = Call(c, "now")
    if call.on("term-in-now"):
        os.kill(os.getppid(), signal.SIGTERM)  # the CLI: graphwalk, which runs this, is its child
        time.sleep(60)
    if call.on("kill-in-now"):
        os.kill(os.getppid(), signal.SIGKILL)
        os._exit(9)
    _, cite, _ = cited(call.files["record.md"])[-1]
    cite = NOWHERE if call.on("now-bad") else cite
    seen = f"Seen whole in dream {call.nth}, {call.page[:-3]} is on it {cite}."
    text = f"## Current state (as of 2031-03-04)\n\n{seen}\n"
    if not call.first:
        text = text.replace("Seen whole", "Seen whole and put right")
    if call.on("now-same"):
        text = json.loads((call.work / "dr_current.json").read_text())["old"]
    return call.end("dream_out.md", text)


def compare(c: Path) -> bool:
    call = Call(c, "compare")
    old, new = call.files["sections.md"].split("# The new section")
    claim = {"claim": "", "status": "kept", "evidence": "", "found_in": "", "note": ""}
    out: dict = {"old_claims": [], "unsupported_new_claims": [], "gain": "It says how it began."}
    if cite := CITE.search(old):
        out["old_claims"] = [{**claim, "claim": f"what it said {cite.group(0)}"}]
    if call.on("lost"):
        said = "say that the rollout is hers"
        lost = {"claim": "she leads it", "status": "lost", "evidence": cite and cite.group(0)}
        out["old_claims"].append({**claim, **lost, "note": said})
    if call.on("missing") and out["old_claims"]:
        out["old_claims"][0]["status"] = "not_found"
    if call.on("overtaken"):
        out["old_claims"].append({**claim, "claim": "it is on Monday", "status": "overtaken"})
    if call.on("unsupported"):
        most = {"evidence": "", "supports": "that it is planned"}
        why = {"claim": "is on it", "problem": "firmer than its source"}
        out["unsupported_new_claims"].append({**why, **most})
    if call.on("no-gain"):
        out["gain"] = ""
    more = f"\nIt is done {NOWHERE}.\n" if call.on("spoil-quote") else ""
    more += "\n## Commitments\n\n- None.\n" if call.on("spoil-page") else ""
    if more:
        scratch = call.work / "dr_current.json"
        cur = json.loads(scratch.read_text())
        scratch.write_text(json.dumps({**cur, "new": cur["new"] + more}))
    assert "Seen whole" in new or not CITE.search(new)
    text = "no JSON here" if call.on("junk-compare") else json.dumps(out)
    return call.end("dream_out.json", text)


def across(c: Path) -> bool:
    call = Call(c, "across")
    shown = re.split(r"^# \[\[(.+?)\]\].*$", call.files["across_pages.md"], flags=re.MULTILINE)[1:]
    said = {}
    for name, body in zip(shown[::2], shown[1::2], strict=True):
        said[name] = next(ln for ln in body.splitlines() if CITE.search(ln)).removeprefix("- ")

    def side(name: str, statement: str = "") -> dict:
        return {"page": name, "statement": statement or said[name], "date": "2031-03-02"}

    pairs = [("wren-talbot", "ivo")]
    if call.on("all-links"):
        pairs = [(a, b) for a in said for b in said if a != b]
    names = [n for n in ("wren-talbot", "orchard-rollout") if n in said]
    clash = {
        "about": "the rollout",
        "settled_by": "none",
        "why": "They differ, and nothing settles it.",
    }
    out = {
        "links": [
            {"from": a, "to": b, "relation": "One waits on the other.", "evidence": said[b]}
            for a, b in pairs
            if a in said and b in said
        ],
        "contradictions": [
            {**clash, "a": side(names[0]), "b": side(names[1])},
            {**clash, "a": side(names[0]), "b": side(names[1], f"nobody said this {NOWHERE}")},
        ]
        if len(names) == 2
        else [],
        "missing_pages": [
            {
                "subject": "Pia Lund",
                "page_type": "people",
                "mentions": [{"page": n, "statement": said[n]} for n in names],
                "question": "What does she look after?",
            }
        ],
    }
    text = "no JSON here" if call.on("junk-across") else json.dumps(out)
    return call.end("dream_out.json", text)

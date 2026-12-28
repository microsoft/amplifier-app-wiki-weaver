"""Check the answer keys against the sources, with no model calls: files exist, quotes are verbatim,
every required check says what counts as close enough."""

from __future__ import annotations

from . import common
from .common import load_key, load_questions, norm, required_to_pass

SOURCES_NEEDED = {"0", "1", "N", "T"}


def _source_text(name: str) -> str | None:
    p = common.SOURCES / name
    if not name or not p.resolve().is_relative_to(common.SOURCES.resolve()) or not p.is_file():
        return None
    return norm(p.read_text(encoding="utf-8", errors="replace"))


def check_key(qid: str, question: str) -> list[str]:
    """Problems with one key. Lines starting FAIL must be fixed; WARN lines are worth a look."""
    try:
        key = load_key(qid)
    except FileNotFoundError:
        return [f"FAIL no key file {qid}.yaml"]
    if not isinstance(key, dict):
        return ["FAIL the key is not a mapping"]
    out = []
    if key.get("id") != qid:
        out.append(f"FAIL id is {key.get('id')!r}")
    if key.get("question") and norm(str(key["question"])) != norm(question):
        out.append("FAIL question differs from the questions file")
    checks = key.get("checks") or []
    if not any(c.get("required") for c in checks):
        out.append("FAIL no required check")
    ids = [c.get("id") for c in checks]
    if len(set(ids)) != len(ids):
        out.append("FAIL check ids repeat")
    for c in checks:
        cid = c.get("id") or "?"
        if not c.get("statement"):
            out.append(f"FAIL {cid} has no statement")
        needed = str(c.get("sources_needed"))
        if needed not in SOURCES_NEEDED:
            out.append(f"FAIL {cid} sources_needed must be 0, 1, N or T")
        if c.get("required") and not c.get("tolerance"):
            out.append(f"FAIL {cid} is required but has no tolerance")
        evidence = c.get("evidence") or []
        if not evidence and needed != "0":
            out.append(f"FAIL {cid} has no evidence")
        for e in evidence:
            quote = norm(str(e.get("quote") or ""))
            text = _source_text(str(e.get("file") or ""))
            if text is None:
                out.append(f"FAIL {cid} no source file {e.get('file')!r}")
            elif not quote or quote not in text:
                out.append(f"FAIL {cid} quote not found in {e.get('file')}: {quote[:70]!r}")
            elif len(quote.split()) < 4:
                out.append(f"WARN {cid} quote is under 4 words")
    try:
        required_to_pass(key)
    except ValueError as exc:
        out.append(f"FAIL {exc}")
    return out


def check_all(qids: list[str] | None = None) -> tuple[int, list[str]]:
    """(number of failures, report lines) for the named questions, or for every question."""
    questions = load_questions()
    failures, lines = 0, []
    for q in qids or list(questions):
        problems = check_key(q, questions[q]["question"])
        bad = [p for p in problems if p.startswith("FAIL")]
        failures += len(bad)
        lines.append(f"{'FAIL' if bad else 'OK  '} {q}")
        lines += [f"     {p}" for p in problems]
    return failures, lines

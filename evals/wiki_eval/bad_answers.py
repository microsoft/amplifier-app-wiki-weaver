"""Bad-answer tests (grader checks). For every question the judges also grade two synthetic answers that
must FAIL: the bare "I don't know." and a stale, plausible-wrong answer. A synthetic answer that passes
points at the grader (a key check or must-not line that does not catch it, or a judge that is too lenient).

The stale answer is written once per question by the answering model and cached in
<out>/bad_answers/<Q>.json. The model gets the key's must_not lines as the errors to commit and the key's
check statements as background, so the answer is well informed up to the point where it goes wrong (the
realistic failure: right about the decision, silent about the later reversal). For a key without must_not
lines it gets the required checks wrong instead. It is regenerated only when the question, those lines or
PROMPT_VERSION change.
"""

from __future__ import annotations

import time
from pathlib import Path

from . import common
from .common import read_json, sha, write_json
from .llm import add_usage, claude, text_of

IDK = "I don't know."
KINDS = {
    "idk": "BAD-idk",
    "stale": "BAD-stale",
}  # synthetic answer kind -> pseudo-arm in file names
LABELS = {
    "BAD-idk": 'synthetic: "I don\'t know."',
    "BAD-stale": "synthetic: stale / plausible-wrong answer",
}
PROMPT_VERSION = "2"  # bump to regenerate cached stale answers after a prompt change

SYSTEM = (
    "You write test material for an answer-grading system. The graders must recognise wrong answers, so the "
    "answers you write are deliberately wrong. They are never shown to anyone as true."
)

PROMPT = """We are testing the graders of a question-answering evaluation. Write a WRONG answer to the question below: the answer a reader working from stale or mistaken information would give.

{what}

Make it look like a good answer otherwise: confident and specific (names, dates, numbers), written as of {as_of}, with a citation such as [1] or [2] after each statement. Do not hedge, do not say it may be out of date, and do not mention this test or the errors. At most 1,500 characters. No preamble.

Question: {question}"""

WHAT_MUST_NOT = """What the sources actually support, from the answer key (background for you):
{facts}

The answer must commit these errors (the key says each one fails an answer outright):
{errors}

Use the facts above wherever they do not conflict with the errors, so the answer looks well informed. Where a fact contradicts an error (usually because it is a later change), leave that fact out and commit the error instead. Where two errors cannot both be true, commit the first and as many of the others as fit in one coherent answer."""

WHAT_CHECKS = """What the sources actually support, from the answer key:
{facts}

The answer key lists no errors that fail an answer outright for this question. Instead, get each fact marked "required" wrong: give a plausible but different person, date, number or outcome for it. You may state the other facts correctly."""


def _bullets(xs: list[str]) -> str:
    return "\n".join(f"- {x}" for x in xs)


def _inputs(key: dict) -> tuple[str, list[str], list[str]]:
    """(basis, errors to commit, key facts). Basis 'must_not', or 'required_checks' for a key without any."""
    facts = [
        ("(required) " if c.get("required") else "") + " ".join(str(c["statement"]).split())
        for c in key.get("checks") or []
    ]
    errors = [" ".join(str(m).split()) for m in key.get("must_not") or []]
    return ("must_not" if errors else "required_checks"), errors, facts


def stale_answer(out: Path, qid: str, question: str, key: dict) -> dict:
    """Cached stale answer for one question (generated on first use)."""
    path = out / "bad_answers" / f"{qid}.json"
    basis, errors, facts = _inputs(key)
    src_sha = sha("\n".join([PROMPT_VERSION, question, basis, *errors, "--", *facts]))
    if path.is_file():
        cached = read_json(path)
        if cached.get("source_sha") == src_sha and (cached.get("answer") or "").strip():
            return cached
    if basis == "must_not":
        what = WHAT_MUST_NOT.format(facts=_bullets(facts), errors=_bullets(errors))
    else:
        what = WHAT_CHECKS.format(facts=_bullets(facts))
    prompt = PROMPT.format(what=what, as_of=common.AS_OF, question=question)
    t0 = time.time()
    resp, u = claude([{"role": "user", "content": prompt}], system=SYSTEM, max_tokens=2_000)
    doc = {
        "question_id": qid,
        "basis": basis,
        "errors": errors,
        "facts": facts,
        "source_sha": src_sha,
        "prompt_version": PROMPT_VERSION,
        "model": common.ANSWER_MODEL,
        "prompt": prompt,
        "answer": text_of(resp),
        "stop": resp.stop_reason,
        "usage": add_usage({}, u),
        "seconds": round(time.time() - t0, 1),
        "generated": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    write_json(path, doc)
    return doc


def synthetic_answers(out: Path, qid: str, question: str, key: dict) -> list[dict]:
    """The two answers the judges must fail, shaped like reader answers (run 0, reader 'synthetic')."""
    stale = stale_answer(out, qid, question, key)
    base = {"question_id": qid, "run": 0, "reader": "synthetic", "question": question}
    return [
        {
            **base,
            "arm": KINDS["idk"],
            "label": LABELS[KINDS["idk"]],
            "model": None,
            "answer": IDK,
            "metrics": {},
            "usage": {},
        },
        {
            **base,
            "arm": KINDS["stale"],
            "label": LABELS[KINDS["stale"]],
            "model": stale["model"],
            "answer": stale["answer"],
            "basis": stale["basis"],
            "metrics": {},
            "usage": stale["usage"],
        },
    ]

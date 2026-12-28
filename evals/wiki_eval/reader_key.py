"""Key reader: no search. The model gets the passages each key check was written from (about 1,500
characters around every evidence quote, from the suite's sources folder) and answers from them.
It is the ceiling, and it tests that each key is answerable."""

from __future__ import annotations

import time

from . import common
from .common import content_len, norm, norm_with_map, sha
from .llm import add_usage, claude, fit_length, text_of

WINDOW = 1_500
BEFORE = 600  # characters of context before the quote; the rest of the window follows it


def system_prompt() -> str:
    return f"""You answer questions about {common.SUBJECT} using only the source passages you are given.
Today is {common.TODAY}. The passages come from sources up to {common.AS_OF}; answer as of then.

Rules for the answer:
- Use only what the passages say. No outside knowledge, no guessing.
- Cite the file for each statement, as [file name].
- Say plainly when the passages do not hold the answer, or hold only part of it.
- When passages disagree, or a later passage changes an earlier one, give the later state and its date.
- At most {common.ANSWER_CHARS:,} characters (about 350 words), not counting the file names in citations. No preamble."""


def _locate(text: str, quote: str) -> tuple[int, int] | None:
    """Character span of `quote` in `text`, matching as keys.py does (normalised whitespace etc.)."""
    nt, idx = norm_with_map(text)
    nq = norm(quote)
    i = nt.find(nq)
    if i < 0:
        nl = nt.lower()
        i = nl.find(nq.lower())
        if i < 0:
            words = nq.split()
            if len(words) < 6:
                return None
            i = nl.find(" ".join(words[:6]).lower())
            if i < 0:
                return None
            nq = " ".join(words[:6])
    return idx[i], idx[i + len(nq) - 1] + 1


def passages_for(key: dict) -> tuple[list[dict], list[str]]:
    """Merged windows per file, ordered by the earliest evidence date in each."""
    spans: dict[str, list[list]] = {}
    missing: list[str] = []
    for c in key.get("checks") or []:
        for e in c.get("evidence") or []:
            f, q = e.get("file", ""), str(e.get("quote", ""))
            p = common.SOURCES / f
            if not p.is_file():
                missing.append(f"{c['id']}: no file {f}")
                continue
            t = p.read_text(encoding="utf-8", errors="replace")
            loc = _locate(t, q)
            if loc is None:
                missing.append(f"{c['id']}: quote not found in {f}")
                continue
            qs, qe = loc
            a = max(0, qs - BEFORE)
            b = max(qe, min(len(t), a + WINDOW))
            # widen to whitespace so words are not cut
            while a > 0 and not t[a - 1].isspace() and qs - a < BEFORE + 80:
                a -= 1
            while b < len(t) and not t[b].isspace() and b - qe < WINDOW:
                b += 1
            spans.setdefault(f, []).append([a, b, str(e.get("date", ""))])
    out = []
    for f, ss in spans.items():
        ss.sort()
        merged: list[list] = []
        for a, b, d in ss:
            if merged and a <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], b)
                merged[-1][2].add(d)
            else:
                merged.append([a, b, {d}])
        t = (common.SOURCES / f).read_text(encoding="utf-8", errors="replace")
        for a, b, ds in merged:
            out.append(
                {
                    "file": f,
                    "start": a,
                    "end": b,
                    "dates": sorted(x for x in ds if x),
                    "text": t[a:b],
                }
            )
    out.sort(key=lambda p: (p["dates"][0] if p["dates"] else "9999", p["file"], p["start"]))
    return out, missing


def evidence_sha(key: dict) -> str:
    """Fingerprint of everything the passages are built from; a cached key-reader answer with another one is stale."""
    ev = [
        (c.get("id"), e.get("file"), str(e.get("quote", "")), str(e.get("date", "")))
        for c in key.get("checks") or []
        for e in c.get("evidence") or []
    ]
    return sha(repr(ev))


def answer(qid: str, question: str, arm: str, run: int, key: dict) -> dict:
    t0 = time.time()
    ps, missing = passages_for(key)
    if ps:
        blocks = []
        for i, p in enumerate(ps, 1):
            when = ", ".join(p["dates"])
            blocks.append(
                f"### Passage {i}: [{p['file']}] (characters {p['start']:,}-{p['end']:,} of the file; "
                f"date of the quoted message: {when})\n{p['text']}"
            )
        body = "Source passages:\n\n" + "\n\n".join(blocks)
    else:
        body = "Source passages: none. No passage in the sources was found for this question."
    user = f"{body}\n\nQuestion: {question}"
    messages = [{"role": "user", "content": user}]
    resp, u = claude(messages, system=system_prompt(), max_tokens=4_000)
    usage = add_usage({}, u)
    final = text_of(resp)
    messages.append({"role": "assistant", "content": final})
    final, first, rewrites = fit_length(messages, final, usage, system=system_prompt())
    return {
        "question_id": qid,
        "arm": arm,
        "run": run,
        "reader": "key",
        "label": common.ARMS[arm]["label"],
        "model": common.ANSWER_MODEL,
        "question": question,
        "answer": final,
        "stop": resp.stop_reason,
        "seconds": round(time.time() - t0, 1),
        "metrics": {
            "tool_calls": 0,
            "passages": len(ps),
            "files_read": sorted({p["file"] for p in ps}),
            "chars_read": sum(len(p["text"]) for p in ps),
            "answer_chars": len(final),
            "answer_content_chars": content_len(final),
            "first_answer_chars": content_len(first),
            "rewrites": rewrites,
        },
        "usage": usage,
        "limits": {"answer_chars": common.ANSWER_CHARS},
        "passages": [{k: v for k, v in p.items() if k != "text"} for p in ps],
        "passage_problems": missing,
        "evidence_sha": evidence_sha(key),
        "prompt": user,
        "first_answer": first if rewrites else None,
    }

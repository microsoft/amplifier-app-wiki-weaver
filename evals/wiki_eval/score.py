"""Scoring.

Per answer (scores.csv): pass = every required check YES (or at least N when the key sets
`pass_rule: {min_required: N}`) and no must_not YES (judge 1 decides; judge 2 is reported beside it); share
of checks met (required, and all). Judge 2 grades only required checks and must_not lines unless the run used
--judge2-scope all, so its share of all checks is left empty. Code checks: cited files exist in the arm's
folder, tool calls and characters within limits. Also tool calls, characters read, files opened, tokens,
cost and seconds.

Over runs (summary.csv per question x arm, arm-totals.csv per arm): pass = passed in a majority of the runs
(>= 2 of 3), pass^n = passed in every run, unstable = passed in some runs and failed in others; shares of
required and of all checks met, pooled over runs.

Grader checks: bad-answers.csv (the synthetic "I don't know." and stale answers, which must fail) and
key-gate.csv (every required check the key reader missed in any run or with either judge).
"""

from __future__ import annotations

import csv
from pathlib import Path

from . import common
from .common import content_len, find_citations, required_to_pass, uncited_sentences
from .judge import in_scope, known_names

JUDGE_NAMES = ("j1", "j2")


def judge_scope(judg: dict, judge: str) -> str:
    """'all' or 'required': which items this judge grades in this judgment file."""
    return (judg.get("judge_scope") or {}).get(judge, "all")


def verdicts(judg: dict, judge: str) -> dict[str, str | None]:
    """The judge's verdict per item it grades (items outside its scope are left out)."""
    scope = judge_scope(judg, judge)
    return {
        k: (v.get(judge) or {}).get("verdict")
        for k, v in judg["items"].items()
        if in_scope(v, judge, scope)
    }


def tally(judg: dict, judge: str, need: int | None = None) -> dict:
    """One judge on one answer. `need`: required checks that must be YES to pass (the key's pass_rule
    min_required; None = all, and never more than the answer's judgment file holds). Passing also needs no
    must_not line YES. `pass` is None while a verdict the judge owes is missing. The share of all checks is
    None when the judge did not grade optional checks."""
    v = verdicts(judg, judge)
    items = judg["items"]
    req = [k for k in v if items[k]["type"] == "check" and items[k]["required"]]
    allc = [k for k in v if items[k]["type"] == "check"]
    mn = [k for k in v if items[k]["type"] == "must_not"]
    missing = [k for k in v if v[k] is None]
    req_met = sum(v[k] == "YES" for k in req)
    mn_hit = [k for k in mn if v[k] == "YES"]
    need = len(req) if need is None else min(need, len(req))
    all_graded = judge_scope(judg, judge) == "all"
    return {
        "pass": (req_met >= need and not mn_hit) if not missing else None,
        "req_met": req_met,
        "req_total": len(req),
        "req_needed": need,
        "all_met": sum(v[k] == "YES" for k in allc) if all_graded else None,
        "all_total": len(allc) if all_graded else None,
        "must_not_hit": mn_hit,
        "missing": missing,
    }


def disagreements(judg: dict, a: str = "j1", b: str = "j2") -> list[str]:
    va, vb = verdicts(judg, a), verdicts(judg, b)
    return [k for k in va if va[k] and vb.get(k) and va[k] != vb[k]]


def code_checks(ans: dict, absence: bool = False) -> tuple[list[str], list[str], dict]:
    """Problems and notes found by code (no judge), plus citation details. `absence`: the key only asks the
    answer to say the sources hold nothing, so an answer without citations is expected."""
    problems: list[str] = []
    notes: list[str] = []
    text = ans.get("answer") or ""
    m = ans.get("metrics", {})
    if ans.get("error"):
        problems.append(f"error: {ans['error']}")
    if not text.strip():
        problems.append("empty answer")
    cits = find_citations(text, known_names(ans)) if text else []
    unknown = sorted({c["text"] for c in cits if not c["known"]})
    if text.strip() and not cits:
        (notes if absence else problems).append("no citations")
    for u in unknown:
        problems.append(f"cited file not in this arm's folder: {u[:120]}")
    if content_len(text) > common.ANSWER_CHARS:
        problems.append(
            f"answer {content_len(text):,} chars without citation names > {common.ANSWER_CHARS:,}"
        )
    if ans.get("first_answer"):
        n = m.get("rewrites", 1)
        notes.append(
            f"first answer was {m.get('first_answer_chars', 0):,} chars; "
            f"asked to shorten {n} time{'s' if n != 1 else ''}"
        )
    r = ans.get("reader")
    if r == "file":
        if m.get("tool_calls", 0) > common.FILE_LIMITS["tool_calls"]:
            problems.append(f"tool calls {m['tool_calls']} > {common.FILE_LIMITS['tool_calls']}")
        if m.get("chars_read", 0) > common.FILE_LIMITS["chars"]:
            problems.append(f"chars read {m['chars_read']:,} > {common.FILE_LIMITS['chars']:,}")
        if ans.get("stop") not in ("end_turn", None):
            problems.append(f"stop reason {ans.get('stop')}")
    elif r == "key":
        for p in ans.get("passage_problems") or []:
            problems.append(f"passage: {p}")
    return (
        problems,
        notes,
        {
            "citations": len(cits),
            "distinct_cited": len({c["text"] for c in cits}),
            "unknown_citations": unknown,
            "uncited_sentences": uncited_sentences(text),
        },
    )


FIELDS = [
    "question",
    "arm",
    "run",
    "pass_j1",
    "pass_j2",
    "req_met_j1",
    "req_total",
    "req_needed",
    "req_share_j1",
    "all_met_j1",
    "all_total",
    "all_share_j1",
    "req_met_j2",
    "req_share_j2",
    "all_met_j2",
    "all_share_j2",
    "must_not_hit_j1",
    "must_not_hit_j2",
    "judge_items",
    "judge_disagreements",
    "tool_calls",
    "reads",
    "searches",
    "lists",
    "files_opened",
    "sources_opened",
    "sources_touched",
    "pages_opened",
    "chars_read",
    "front_door_chars",
    "answer_chars",
    "citations",
    "unknown_citations",
    "uncited_sentences",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "answer_cost_usd",
    "judge1_cost_usd",
    "judge2_cost_usd",
    "seconds",
    "rewrites",
    "code_problems",
    "code_notes",
]


def judge_cost(judg: dict, j: str) -> float:
    return sum(
        ((it.get(j) or {}).get("usage") or {}).get("cost_usd", 0.0) for it in judg["items"].values()
    )


def _share(a: int | None, b: int | None) -> float | None:
    return round(a / b, 3) if a is not None and b else None


def is_absence_key(key: dict | None) -> bool:
    checks = (key or {}).get("checks") or []
    return bool(checks) and all(c.get("kind") == "absence" for c in checks)


def score_row(ans: dict, judg: dict | None, key: dict | None = None) -> dict:
    problems, notes, cit = code_checks(ans, is_absence_key(key))
    u = ans.get("usage", {})
    m = ans.get("metrics", {})
    row = {
        "question": ans["question_id"],
        "arm": ans["arm"],
        "run": ans["run"],
        "tool_calls": m.get("tool_calls", 0),
        "reads": m.get("reads", m.get("passages", 0)),
        "searches": m.get("searches", 0),
        "lists": m.get("lists", 0),
        "files_opened": m.get("n_files_opened", len(m.get("files_read") or [])),
        "sources_opened": m.get("n_sources_opened", 0),
        "sources_touched": m.get("n_sources_touched", 0),
        "pages_opened": m.get("n_pages_opened", 0),
        "chars_read": m.get("chars_read", 0),
        "front_door_chars": m.get("front_door_chars", 0),
        "answer_chars": len(ans.get("answer") or ""),
        "citations": cit["citations"],
        "unknown_citations": len(cit["unknown_citations"]),
        "uncited_sentences": cit["uncited_sentences"],
        "input_tokens": u.get("input", 0),
        "output_tokens": u.get("output", 0),
        "cache_read_tokens": u.get("cache_read", 0),
        "cache_write_tokens": u.get("cache_write", 0),
        "answer_cost_usd": round(u.get("cost_usd", 0.0), 4),
        "seconds": ans.get("seconds", 0),
        "rewrites": m.get("rewrites", 0),
        "code_problems": " | ".join(problems),
        "code_notes": " | ".join(notes),
    }
    if judg:
        need = required_to_pass(key)
        t1, t2 = tally(judg, "j1", need), tally(judg, "j2", need)
        row.update(
            {
                "pass_j1": t1["pass"],
                "pass_j2": t2["pass"],
                "req_met_j1": t1["req_met"],
                "req_total": t1["req_total"],
                "req_needed": t1["req_needed"],
                "req_share_j1": _share(t1["req_met"], t1["req_total"]),
                "all_met_j1": t1["all_met"],
                "all_total": t1["all_total"],
                "all_share_j1": _share(t1["all_met"], t1["all_total"]),
                "req_met_j2": t2["req_met"],
                "req_share_j2": _share(t2["req_met"], t2["req_total"]),
                "all_met_j2": t2["all_met"],
                "all_share_j2": _share(t2["all_met"], t2["all_total"])
                if t2["all_total"] is not None
                else None,
                "must_not_hit_j1": ";".join(t1["must_not_hit"]),
                "must_not_hit_j2": ";".join(t2["must_not_hit"]),
                "judge_items": len(judg["items"]),
                "judge_disagreements": ";".join(disagreements(judg)),
                "judge1_cost_usd": round(judge_cost(judg, "j1"), 4),
                "judge2_cost_usd": round(judge_cost(judg, "j2"), 4),
            }
        )
    return row


# ---------------------------------------------------------------- over runs


def majority(n_runs: int) -> int:
    """Passes needed for 'pass' over n runs: a strict majority (2 of 3; 1 of 1)."""
    return n_runs // 2 + 1


def aggregate(rows: list[dict], n_runs: int) -> list[dict]:
    """One row per (question, arm) over its runs. A run with no answer or an incomplete verdict counts as
    not passing (and is counted in `incomplete_jN`)."""
    groups: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        groups.setdefault((r["question"], r["arm"]), []).append(r)
    out = []
    for (q, a), rs in groups.items():
        rs = sorted(rs, key=lambda r: r["run"])
        row: dict = {"question": q, "arm": a, "runs": n_runs, "answers": len(rs)}
        for j in JUDGE_NAMES:
            passes = sum(1 for r in rs if r.get(f"pass_{j}") is True)
            jr = [r for r in rs if r.get(f"pass_{j}") is not None]  # runs this judge decided
            judged = len(jr)
            req_met = sum(r.get(f"req_met_{j}") or 0 for r in jr)
            req_tot = sum(r.get("req_total") or 0 for r in jr)
            ar = [
                r for r in jr if r.get(f"all_met_{j}") is not None
            ]  # runs where it graded every check
            all_met = sum(r[f"all_met_{j}"] for r in ar) if ar else None
            all_tot = sum(r.get("all_total") or 0 for r in ar) if ar else None
            row.update(
                {
                    f"passes_{j}": passes,
                    f"judged_{j}": judged,
                    f"incomplete_{j}": n_runs - judged,
                    f"pass_{j}": (passes >= majority(n_runs)) if judged else None,
                    f"pass_all_{j}": (passes == n_runs) if judged else None,
                    f"unstable_{j}": (0 < passes < n_runs) if judged else None,
                    f"per_run_{j}": "".join(
                        "P"
                        if r.get(f"pass_{j}") is True
                        else "F"
                        if r.get(f"pass_{j}") is False
                        else "-"
                        for r in rs
                    ),
                    f"req_met_{j}": req_met,
                    f"req_total_{j}": req_tot,
                    f"req_share_{j}": _share(req_met, req_tot),
                    f"all_met_{j}": all_met,
                    f"all_total_{j}": all_tot,
                    f"all_share_{j}": _share(all_met, all_tot),
                }
            )
        for k in (
            "tool_calls",
            "chars_read",
            "files_opened",
            "sources_opened",
            "sources_touched",
            "seconds",
        ):
            vals = [float(r.get(k) or 0) for r in rs]
            row[f"mean_{k}"] = round(sum(vals) / len(vals), 1) if vals else None
        for k in ("answer_cost_usd", "judge1_cost_usd", "judge2_cost_usd"):
            row[k] = round(sum(float(r.get(k) or 0) for r in rs), 4)
        out.append(row)
    return out


def arm_totals(summary: list[dict], arms: list[str]) -> list[dict]:
    out = []
    for a in arms:
        rs = [r for r in summary if r["arm"] == a]
        if not rs:
            continue
        row: dict = {"arm": a, "questions": len(rs)}
        for j in JUDGE_NAMES:
            judged = [r for r in rs if r.get(f"pass_{j}") is not None]
            req = (sum(r[f"req_met_{j}"] for r in judged), sum(r[f"req_total_{j}"] for r in judged))
            ar = [r for r in judged if r.get(f"all_met_{j}") is not None]
            allc = (
                (sum(r[f"all_met_{j}"] for r in ar), sum(r[f"all_total_{j}"] for r in ar))
                if ar
                else (None, None)
            )
            row.update(
                {
                    f"judged_{j}": len(judged),
                    f"pass_{j}": sum(1 for r in judged if r[f"pass_{j}"]),
                    f"pass_all_{j}": sum(1 for r in judged if r[f"pass_all_{j}"]),
                    f"unstable_{j}": ";".join(r["question"] for r in judged if r[f"unstable_{j}"]),
                    f"req_met_{j}": req[0],
                    f"req_total_{j}": req[1],
                    f"req_share_{j}": _share(*req),
                    f"all_met_{j}": allc[0],
                    f"all_total_{j}": allc[1],
                    f"all_share_{j}": _share(*allc),
                }
            )
        for k in (
            "mean_tool_calls",
            "mean_chars_read",
            "mean_files_opened",
            "mean_sources_opened",
            "mean_sources_touched",
            "mean_seconds",
        ):
            vals = [r[k] for r in rs if r.get(k) is not None]
            row[k] = round(sum(vals) / len(vals), 1) if vals else None
        for k in ("answer_cost_usd", "judge1_cost_usd", "judge2_cost_usd"):
            row[k] = round(sum(r[k] for r in rs), 4)
        out.append(row)
    return out


# ---------------------------------------------------------------- grader checks


def bad_answer_rows(synth: dict[tuple[str, str], dict], keys: dict) -> list[dict]:
    """synth: (question, pseudo-arm) -> judgment doc of a synthetic answer. Each must fail; one that passes
    with either judge is a grader problem. For an absence key (the right answer is that the sources hold
    nothing), "I don't know." passing may be legitimate; it is flagged, not hidden."""
    out = []
    for (q, kind), jg in sorted(synth.items()):
        absence = is_absence_key(keys.get(q))
        row: dict = {"question": q, "answer": kind, "absence_key": absence}
        problem = []
        need = required_to_pass(keys.get(q))
        for j in JUDGE_NAMES:
            t = tally(jg, j, need)
            row.update(
                {
                    f"pass_{j}": t["pass"],
                    f"req_met_{j}": t["req_met"],
                    f"must_not_hit_{j}": ";".join(t["must_not_hit"]),
                    f"missing_{j}": ";".join(t["missing"]),
                }
            )
            if t["pass"]:
                problem.append(j)
        row["req_total"] = tally(jg, "j1", need)["req_total"]
        row["req_needed"] = need
        row["grader_problem"] = bool(problem)
        row["note"] = (
            f"PASSED with {' and '.join(problem)}"
            + (
                " (absence key: may be legitimate for 'I don't know')"
                if absence and kind.endswith("idk")
                else ""
            )
            if problem
            else ""
        )
        row["judge1_cost_usd"] = round(judge_cost(jg, "j1"), 4)
        row["judge2_cost_usd"] = round(judge_cost(jg, "j2"), 4)
        out.append(row)
    return out


def k_gate_rows(
    judgments: dict[tuple[str, str, int], dict], qids: list[str], k_arm: str
) -> list[dict]:
    """Every required check that the key reader failed in any run or with either judge. Fix, split or drop
    such a check before scoring a wiki with it. A missing verdict is not counted."""
    out = []
    for q in qids:
        runs = sorted(r for (qq, a, r) in judgments if qq == q and a == k_arm)
        if not runs:
            continue
        first = judgments[(q, k_arm, runs[0])]
        for item_id, it in first["items"].items():
            if it["type"] != "check" or not it["required"]:
                continue
            cells = []
            fails = asked = 0
            for r in runs:
                jit = judgments[(q, k_arm, r)]["items"].get(item_id) or {}
                for j in JUDGE_NAMES:
                    v = (jit.get(j) or {}).get("verdict")
                    cells.append(f"r{r} {j} {v or '-'}")
                    if v:
                        asked += 1
                        fails += v != "YES"
            if fails:
                out.append(
                    {
                        "question": q,
                        "check": item_id,
                        "fails": fails,
                        "of": asked,
                        "verdicts": "; ".join(cells),
                        "statement": it["statement"],
                    }
                )
    return out


# ---------------------------------------------------------------- csv


def write_csv(path: Path, rows: list[dict], fields: list[str] | None = None) -> None:
    if fields is None:
        fields = []
        for r in rows:
            fields += [k for k in r if k not in fields]
    with path.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def write_scores(path: Path, rows: list[dict]) -> None:
    write_csv(path, rows, FIELDS)

"""Answers (cached), judges (cached), bad-answer tests, scores and the review.

Each answer is judged as soon as it exists (answers already on disk first), while the rest are generated.
Re-running skips answers, judge verdicts and stale bad answers already on disk; delete a file to redo it.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import bad_answers, common, judge, reader_file, reader_key, report, score
from .common import (
    answer_path,
    judgment_path,
    load_key,
    load_questions,
    read_json,
    required_to_pass,
    write_json,
)

_log_lock = threading.Lock()
_log_file = None


def log(msg: str) -> None:
    line = f"{time.strftime('%H:%M:%S')} {msg}"
    with _log_lock:
        print(line, file=sys.stderr, flush=True)
        if _log_file:
            _log_file.write(line + "\n")
            _log_file.flush()


def generate(qid: str, arm: str, run: int, questions: dict, keys: dict) -> dict:
    question = questions[qid]["question"]
    reader = common.ARMS[arm]["reader"]
    if reader == "file":
        return reader_file.answer(qid, question, arm, run)
    if reader == "key":
        return reader_key.answer(qid, question, arm, run, keys[qid])
    raise ValueError(f"unknown reader {reader}")


def needs_answer(path: Path, retry_errors: bool, key: dict | None = None) -> bool:
    """An answer on disk is reused, except: with --retry-errors, one that errored or came back empty; and a
    key-reader answer built from evidence that has since changed in the key (its passages come from the key)."""
    if not path.is_file():
        return True
    a = read_json(path)
    if retry_errors and (bool(a.get("error")) or not (a.get("answer") or "").strip()):
        return True
    if key is not None and a.get("reader") == "key" and a.get("evidence_sha"):
        return a["evidence_sha"] != reader_key.evidence_sha(key)
    return False


def answer_status(res: dict) -> str:
    """One log line's worth about a generated answer."""
    if res.get("error"):
        return f"ERROR {res['error']}"
    m = res.get("metrics", {})
    return (
        f"{len(res.get('answer') or '')} chars, {m.get('tool_calls', 0)} tool calls, "
        f"{m.get('n_files_opened', len(m.get('files_read') or []))} files opened, "
        f"{m.get('chars_read', 0):,} chars read, "
        f"${res.get('usage', {}).get('cost_usd', 0):.3f}, {res.get('seconds', 0):.0f} s"
    )


def run_answers(
    out: Path,
    jobs: list[tuple[str, str, int]],
    questions: dict,
    keys: dict,
    concurrency: int,
    retry_errors: bool,
    on_answer=None,
    bad_qids: list[str] | None = None,
) -> dict:
    """Generates every missing answer (one on disk is reused) and, for `bad_qids`, the two synthetic answers
    that must fail (their stale answers go first: they are quick, and judging them then overlaps the reader
    answers). `on_answer(answer)` is called for each answer as soon as it exists, answers on disk first, so
    judging runs while the rest are still being generated. Returns the synthetic answers by
    (question, pseudo-arm)."""
    todo = [j for j in jobs if needs_answer(answer_path(out, *j), retry_errors, keys.get(j[0]))]
    log(
        f"[answer] {len(jobs) - len(todo)} cached, {len(todo)} to generate (concurrency {concurrency})"
    )
    if on_answer:
        todo_set = set(todo)
        for j in jobs:
            if j not in todo_set:
                on_answer(read_json(answer_path(out, *j)))

    def work(j):
        q, a, r = j
        t0 = time.time()
        try:
            res = generate(q, a, r, questions, keys)
        except Exception as exc:  # noqa: BLE001 - recorded in the answer file; a re-run with --retry-errors redoes it
            res = {
                "question_id": q,
                "arm": a,
                "run": r,
                "reader": common.ARMS[a]["reader"],
                "label": common.ARMS[a]["label"],
                "model": common.ANSWER_MODEL,
                "question": questions[q]["question"],
                "answer": "",
                "error": f"{type(exc).__name__}: {exc}",
                "traceback": traceback.format_exc(),
                "seconds": round(time.time() - t0, 1),
                "metrics": {},
                "usage": {},
            }
        write_json(answer_path(out, q, a, r), res)
        return j, res

    def bad_work(q):
        return q, bad_answers.synthetic_answers(out, q, questions[q]["question"], keys[q])

    synth: dict[tuple[str, str], dict] = {}
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        futs: dict = {
            pool.submit(bad_work, q): ("bad", q) for q in bad_qids or []
        }  # stale answers first
        futs.update({pool.submit(work, j): ("answer", j) for j in todo})
        for f in as_completed(futs):
            if futs[f][0] == "bad":
                try:
                    q, pair = f.result()
                except Exception as exc:  # noqa: BLE001 - reported; the reader answers are still judged and scored
                    log(f"[bad] stale answer for {futs[f][1]} failed: {type(exc).__name__}: {exc}")
                    continue
                for ans in pair:
                    synth[(q, ans["arm"])] = ans
                    if on_answer:
                        on_answer(ans)
                continue
            (q, a, r), res = f.result()
            log(f"[answer] {q}/{a}/r{r}: {answer_status(res)}")
            if on_answer:
                on_answer(res)
    if bad_qids:
        log(
            f"[bad] {len(synth)} synthetic answers ready for {len(bad_qids)} questions "
            f"(cached in {out / 'bad_answers'})"
        )
    return synth


def front_doors(arms: list[str]) -> dict:
    out = {}
    for a in arms:
        if common.ARMS[a]["reader"] != "file":
            continue
        _text, info = reader_file.build_front_door(a)
        view = reader_file.get_view(a)
        out[a] = {
            "files": info,
            "chars": len(_text),
            "view_files": len(view.files),
            "view": view.summary(),
        }
    return out


def score_all(out: Path, args, keys: dict, answers: dict, synth: dict) -> dict:
    """Scores every answer, aggregates over runs, grades the grader; writes the CSVs. Returns what the
    review needs."""
    rows: dict[tuple[str, str, int], dict] = {}
    judgments: dict[tuple[str, str, int], dict] = {}
    for (q, a, r), ans in answers.items():
        jp = judgment_path(out, q, a, r)
        jg = read_json(jp) if jp.is_file() and not args.no_judge else None
        if jg:
            judgments[(q, a, r)] = jg
        rows[(q, a, r)] = score.score_row(ans, jg, keys[q])
    score.write_scores(out / "scores.csv", list(rows.values()))
    summary_rows = score.aggregate(list(rows.values()), args.runs)
    totals = score.arm_totals(summary_rows, args.arm_list)
    score.write_csv(out / "summary.csv", summary_rows)
    score.write_csv(out / "arm-totals.csv", totals)

    synth_view: dict[tuple[str, str], dict] = {}
    for (q, kind), ans in synth.items():
        jp = judgment_path(out, q, kind, ans["run"])
        synth_view[(q, kind)] = {"ans": ans, "judgment": read_json(jp) if jp.is_file() else None}
    bad_rows = score.bad_answer_rows(
        {k: v["judgment"] for k, v in synth_view.items() if v["judgment"]}, keys
    )
    key_arm = next((a for a in args.arm_list if a in common.key_arms()), None)
    k_rows = score.k_gate_rows(judgments, args.qids, key_arm) if key_arm else []
    if bad_rows:
        score.write_csv(out / "bad-answers.csv", bad_rows)
    if key_arm:
        score.write_csv(
            out / "key-gate.csv",
            k_rows,
            ["question", "check", "fails", "of", "verdicts", "statement"],
        )
    log(
        f"[score] wrote scores.csv, summary.csv, arm-totals.csv, bad-answers.csv, key-gate.csv in {out}"
    )
    return {
        "rows": rows,
        "judgments": judgments,
        "summary": {(s["question"], s["arm"]): s for s in summary_rows},
        "totals": totals,
        "synth": synth_view,
        "bad_rows": bad_rows,
        "k_rows": k_rows,
    }


def make_run_info(
    out: Path,
    args,
    doors: dict,
    answers: dict,
    synth: dict,
    t0: float,
    judge_stats: dict | None = None,
):
    run_info = {
        "date": time.strftime("%Y-%m-%d"),
        "out": str(out),
        "runs": args.runs,
        "questions": args.qids,
        "arms": {a: common.ARMS[a]["label"] for a in args.arm_list},
        "answer_model": common.ANSWER_MODEL,
        "suite": common.NAME,
        "answer_thinking": common.THINKING,
        "judges": {
            k: {"provider": v[0], "model": v[1], "effort": v[2]} for k, v in common.JUDGES.items()
        },
        "judge_scope": {"j1": "all", "j2": args.judge2_scope},
        "judge_concurrency": {"j1": args.j1_concurrency, "j2": args.j2_concurrency},
        "judge_stats": judge_stats,
        "file_limits": common.FILE_LIMITS,
        "front_doors": doors,
        "today": common.TODAY,
        "as_of": common.AS_OF,
        "bad_answer_tests": bool(synth),
        "wall_seconds": round(time.time() - t0, 1),
        "notes": [],
    }
    errs = [f"{q}/{a}/r{r}" for (q, a, r), ans in answers.items() if ans.get("error")]
    if errs:
        run_info["notes"].append("Answers that errored (not judged): " + ", ".join(errs))
    missing_bad = [q for q in args.qids if (q, "BAD-stale") not in synth] if synth else []
    if missing_bad:
        run_info["notes"].append(
            "No stale bad answer (generation failed): " + ", ".join(missing_bad)
        )
    return run_info


def keep_awake() -> None:
    """macOS: hold an idle-sleep assertion while this process runs (`caffeinate -i -w <pid>`). Closing the
    lid on battery still sleeps the machine."""
    if sys.platform == "darwin":
        try:
            subprocess.Popen(
                ["caffeinate", "-i", "-w", str(os.getpid())],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            log("[run] caffeinate not available; the machine may sleep during the run")


def incomplete(answers: dict, judge_stats: dict | None, judges: list[str], out: Path) -> list[str]:
    """What is missing from the run: scores with gaps must not pass for finished ones."""
    found = []
    bad = [
        f"{q}/{a}/r{r}: {ans['error']}" for (q, a, r), ans in answers.items() if ans.get("error")
    ]
    if bad:
        found.append(f"{len(bad)} answers failed (first: {bad[0]}); run again with --retry-errors")
    for j in judges if judge_stats else []:
        n = judge_stats[j]["failed"]
        if n:
            why = next(
                (
                    v["error"]
                    for path in sorted((out / "judgments").glob("*.json"))
                    for it in read_json(path)["items"].values()
                    if (v := it.get(j) or {}).get("error")
                ),
                "no YES or NO in the reply",
            )
            found.append(
                f"judge {j} gave no verdict on {n} items ({why[:200]}); run again to retry them"
            )
    return found


def execute(args) -> int:
    global _log_file
    questions, qids, arms = load_questions(), args.qids, args.arm_list
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    _log_file = (out / "run.log").open("a")
    keys = {q: load_key(q) for q in qids}
    for q in qids:
        required_to_pass(
            keys[q]
        )  # a malformed pass_rule stops the run here, before anything is spent
    t0 = time.time()
    keep_awake()
    log(
        f"run: questions {','.join(qids)} arms {','.join(arms)} runs {args.runs} model {common.ANSWER_MODEL} -> {out}"
    )

    doors = front_doors(arms)
    for a, d in doors.items():
        log(
            f"[view] arm {a}: {d['view_files']:,} files; front door {d['chars']:,} chars ("
            + ", ".join(f"{f['file']} {f['chars']:,}" for f in d["files"])
            + ")"
        )
    judging = None
    if not args.no_judge:
        judging = judge.Judging(
            out,
            args.judge_list,
            {"j1": args.j1_concurrency, "j2": args.j2_concurrency},
            args.judge2_scope,
            log=log,
        )
        scope = (
            "required checks and must-not lines"
            if args.judge2_scope == "required"
            else "every item"
        )
        what = {
            "j1": f"every item ({args.j1_concurrency} at once)",
            "j2": f"{scope} ({args.j2_concurrency} at once)",
        }
        log(
            "[judge] judging each answer as it arrives: "
            + ", ".join(f"{j} {what[j]}" for j in args.judge_list)
        )

    def on_answer(ans: dict) -> None:
        if judging is not None and (ans.get("answer") or "").strip():
            judging.submit(ans, keys[ans["question_id"]])

    jobs = [(q, a, r) for r in range(1, args.runs + 1) for q in qids for a in arms]
    bad_qids = qids if (judging is not None and not args.no_bad_answers) else []
    judge_stats = None
    ok = False
    try:
        synth = run_answers(
            out, jobs, questions, keys, args.concurrency, args.retry_errors, on_answer, bad_qids
        )
        if judging is not None:
            judge_stats = judging.wait()
        ok = True
    finally:
        if judging is not None:
            judging.close(cancel=not ok)
    answers = {(q, a, r): read_json(answer_path(out, q, a, r)) for q, a, r in jobs}

    s = score_all(out, args, keys, answers, synth)
    run_info = make_run_info(out, args, doors, answers, synth, t0, judge_stats)
    write_json(out / "run-info.json", run_info)
    report.write_review(
        out / args.review,
        run_info,
        questions,
        keys,
        answers,
        s["judgments"],
        s["rows"],
        s["summary"],
        s["totals"],
        s["synth"],
        s["bad_rows"],
        s["k_rows"],
        arms,
        qids,
        args.runs,
    )
    log(f"[review] wrote {out / args.review}")
    log(f"done in {time.time() - t0:.0f} s")
    problems = incomplete(answers, judge_stats, args.judge_list, out)
    for p in problems:
        log(f"INCOMPLETE: {p}")
    return 1 if problems else 0

"""Command line: check a suite (no model calls), run it, compare two arms of a finished run."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import common, compare, keys, run

EFFORTS = ("low", "medium", "high")


def _names(value: str, known: list[str], what: str) -> list[str]:
    names = known if value == "all" else [v.strip() for v in value.split(",") if v.strip()]
    for n in names:
        if n not in known:
            raise common.SuiteError(f"unknown {what} {n!r} (known: {', '.join(known)})")
    return list(dict.fromkeys(names))


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="eval.py", description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)

    def command(name: str, text: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=text, description=text)
        p.add_argument("--suite", required=True, help="path to the suite.yaml")
        return p

    p = command("check", "Check the suite, its keys and its folders. No model calls.")
    p.add_argument("--questions", default="all")

    p = command("run", "Answer, judge and score. Makes paid model calls.")
    p.add_argument(
        "--out", required=True, help="output folder; run again with the same one to resume"
    )
    p.add_argument("--questions", default="all", help="comma-separated ids (default: all)")
    p.add_argument(
        "--arms", default="", help="comma-separated arms (default: the suite's default_arms)"
    )
    p.add_argument("--runs", type=int, default=3, help="answers per question and arm (default 3)")
    p.add_argument("--concurrency", type=int, default=4, help="answers generated at once")
    p.add_argument("--j1-concurrency", type=int, default=common.JUDGE_CONCURRENCY["j1"])
    p.add_argument("--j2-concurrency", type=int, default=common.JUDGE_CONCURRENCY["j2"])
    p.add_argument(
        "--judge2-scope",
        choices=("required", "all"),
        default="required",
        help="judge 2 grades required checks and must-not lines (default) or every item",
    )
    p.add_argument("--judge2-effort", choices=EFFORTS, help="override judge 2's effort")
    p.add_argument(
        "--judges", default="all", help="comma-separated judges (default: all in the suite)"
    )
    p.add_argument("--no-judge", action="store_true", help="only generate answers")
    p.add_argument("--no-bad-answers", action="store_true", help="skip the answers that must fail")
    p.add_argument(
        "--retry-errors", action="store_true", help="redo answers that errored or came back empty"
    )
    p.add_argument("--review", default="REVIEW.md")

    p = command("compare", "Compare two arms of a finished run. No model calls.")
    p.add_argument("--run", required=True, help="the run's output folder")
    p.add_argument(
        "--arms", default="", help="two arms, for example v1,v4 (default: the suite's compare)"
    )
    return ap


def _check(args) -> int:
    questions = common.load_questions()
    qids = _names(args.questions, list(questions), "question")
    failures, lines = keys.check_all(qids)
    print("\n".join(lines))
    for arm, door in run.front_doors(list(common.ARMS)).items():
        print(
            f"arm {arm}: {door['view_files']} files visible, front door {door['chars']:,} characters"
        )
        if not door["view_files"]:
            print(f"FAIL arm {arm} sees no files")
            failures += 1
    print(f"{len(qids)} questions, {failures} failures")
    return 1 if failures else 0


def _run(args) -> int:
    args.qids = _names(args.questions, list(common.load_questions()), "question")
    args.arm_list = _names(args.arms or ",".join(common.DEFAULT_ARMS), list(common.ARMS), "arm")
    args.judge_list = _names(args.judges, list(common.JUDGES), "judge")
    if min(args.runs, args.concurrency, args.j1_concurrency, args.j2_concurrency) < 1:
        raise common.SuiteError("--runs and the concurrency options must be at least 1")
    if "j1" not in args.judge_list and not args.no_judge:
        raise common.SuiteError("judge j1 decides pass or fail, so it cannot be left out")
    failures, lines = keys.check_all(args.qids)
    if failures:
        print("\n".join(lines))
        raise common.SuiteError(f"{failures} key failures; nothing was run")
    if args.judge2_effort and "j2" in common.JUDGES:
        provider, model, _ = common.JUDGES["j2"]
        common.JUDGES["j2"] = (provider, model, args.judge2_effort)
    return run.execute(args)


def _compare(args) -> int:
    arms = _names(args.arms or ",".join(common.COMPARE), list(common.ARMS), "arm")
    if len(arms) != 2:
        raise common.SuiteError("name exactly two arms to compare")
    print(compare.write_compare(Path(args.run).resolve(), *arms))
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        common.load_suite(args.suite)
        return {"check": _check, "run": _run, "compare": _compare}[args.command](args)
    except (common.SuiteError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

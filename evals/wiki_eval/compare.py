"""Compare two arms of a finished run (no model calls). Writes COMPARE.md into the run folder.

A question lands in one of four boxes per judge: both arms pass, only the first, only the second, or
neither. Read the questions in the two middle boxes; the counts alone rarely settle anything.
"""

from __future__ import annotations

import csv
import math
from pathlib import Path

from . import common
from .common import judgment_path, load_key, read_json

CLASSES = {
    "1": "one source",
    "N": "several sources, same period",
    "T": "several sources, across time",
    "0": "the sources hold nothing",
}


def sign_test(lost: int, gained: int) -> float:
    """Two-sided sign test on the questions where only one arm passes."""
    n = lost + gained
    if not n:
        return 1.0
    tail = sum(math.comb(n, k) for k in range(min(lost, gained) + 1)) / 2**n
    return min(1.0, 2 * tail)


def _rows(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def boxes(summary: list[dict], a: str, b: str, judge: str) -> dict[str, list[str]]:
    passed = {(r["question"], r["arm"]): r.get(f"pass_{judge}") for r in summary}
    out: dict[str, list[str]] = {"both": [], "only_a": [], "only_b": [], "neither": []}
    for q in dict.fromkeys(r["question"] for r in summary):
        pa, pb = passed.get((q, a)), passed.get((q, b))
        if pa not in ("True", "False") or pb not in ("True", "False"):
            continue  # an arm this judge did not finish says nothing about the other
        name = {"TrueTrue": "both", "TrueFalse": "only_a", "FalseTrue": "only_b"}.get(
            pa + pb, "neither"
        )
        out[name].append(q)
    return out


def splits(out: Path, arms: list[str], summary: list[dict], judge: str) -> dict:
    """(sources_needed, arm) -> [required checks met, required checks graded], over every run."""
    got: dict[tuple[str, str], list[int]] = {}
    keys: dict[str, dict] = {}
    for r in summary:
        q, arm = r["question"], r["arm"]
        if arm not in arms:
            continue
        key = keys.setdefault(q, load_key(q))
        need = {
            c["id"]: str(c.get("sources_needed"))
            for c in key.get("checks") or []
            if c.get("required")
        }
        for run in range(1, int(r["runs"]) + 1):
            path = judgment_path(out, q, arm, run)
            if not path.is_file():
                continue
            for item, doc in read_json(path)["items"].items():
                verdict = (doc.get(judge) or {}).get("verdict")
                if item in need and verdict:
                    cell = got.setdefault((need[item], arm), [0, 0])
                    cell[0] += verdict == "YES"
                    cell[1] += 1
    return got


def _pct(cell: list[int] | None) -> str:
    return f"{100 * cell[0] / cell[1]:.0f}% ({cell[0]}/{cell[1]})" if cell and cell[1] else "n/a"


def write_compare(out: Path, a: str, b: str) -> str:
    summary = _rows(out / "summary.csv")
    scores = _rows(out / "scores.csv")
    present = {r["arm"] for r in summary}
    for arm in (a, b):
        if arm not in present:
            raise common.SuiteError(f"arm {arm} is not in {out / 'summary.csv'}")
    lines = [
        f"# {a} against {b}",
        "",
        f"- **{a}**: {common.ARMS[a]['label']}",
        f"- **{b}**: {common.ARMS[b]['label']}",
        "",
        "## Which questions each arm passes",
        "",
        f"| judge | both | only {a} | only {b} | neither | sign test p |",
        "|---|---|---|---|---|---|",
    ]
    detail = []
    for judge in common.JUDGES:
        box = boxes(summary, a, b, judge)
        if not any(box.values()):
            continue
        p = sign_test(len(box["only_a"]), len(box["only_b"]))
        lines.append(
            f"| {judge} | {len(box['both'])} | {len(box['only_a'])} | {len(box['only_b'])} | "
            f"{len(box['neither'])} | {p:.2f} |"
        )
        for name, arm in (("only_a", a), ("only_b", b)):
            detail.append(f"- {judge}, only {arm}: {', '.join(box[name]) or 'none'}")
    lines += ["", *detail, ""]
    lines += ["## Required checks met, by how many sources a fact needs (judge 1)", ""]
    lines += [f"| sources needed | {a} | {b} |", "|---|---|---|"]
    got = splits(out, [a, b], summary, "j1")
    for code, label in CLASSES.items():
        if (code, a) in got or (code, b) in got:
            lines.append(f"| {label} | {_pct(got.get((code, a)))} | {_pct(got.get((code, b)))} |")
    lines += ["", "## Effort per answer", "", f"| mean per answer | {a} | {b} |", "|---|---|---|"]

    def mean(arm: str, *fields: str) -> float:
        rs = [r for r in scores if r["arm"] == arm]
        return sum(float(r.get(f) or 0) for r in rs for f in fields) / len(rs) if rs else 0.0

    tokens = ("input_tokens", "cache_read_tokens", "cache_write_tokens")
    for label, fields, form in (
        ("input tokens", tokens, "{:,.0f}"),
        ("tool calls", ("tool_calls",), "{:.1f}"),
        ("characters read", ("chars_read",), "{:,.0f}"),
        ("answer cost (USD)", ("answer_cost_usd",), "{:.3f}"),
    ):
        lines.append(
            f"| {label} | {form.format(mean(a, *fields))} | {form.format(mean(b, *fields))} |"
        )
    text = "\n".join(lines) + "\n"
    (out / "COMPARE.md").write_text(text, encoding="utf-8")
    return text

"""Writes the review file (REVIEW.md by default): results over runs (question x arm), totals per arm,
unstable answers, grader checks (bad answers that must fail; required checks the key reader missed), judge agreement,
cost and effort per arm, problems found by code, then every question with its required checks, every run's
full answer and verdicts, and the synthetic bad answers."""

from __future__ import annotations

import statistics
from collections import defaultdict
from pathlib import Path

from . import common
from .bad_answers import LABELS as BAD_LABELS
from .common import required_to_pass
from .judge import in_scope
from .score import judge_scope, tally


def _short(s: str, n: int = 110) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _quote(text: str) -> str:
    return "\n".join(
        "> " + line if line.strip() else ">" for line in (text or "(empty answer)").splitlines()
    )


def _pct(a: float, b: float) -> str:
    return f"{100 * a / b:.0f}%" if b else "n/a"


def _pf(v) -> str:
    return "PASS" if v else "FAIL"


def _cell(s: dict | None, n_runs: int) -> str:
    """One question x arm over its runs (summary row)."""
    if not s:
        return "not run"
    if s.get("pass_j1") is None:
        return "not judged"
    if n_runs == 1:
        txt = f"**{_pf(s['pass_j1'])}**"
    else:
        txt = f"**{_pf(s['pass_j1'])} {s['passes_j1']}/{n_runs}**" + (
            " unstable" if s["unstable_j1"] else ""
        )
    txt += (
        f" · req {s['req_met_j1']}/{s['req_total_j1']} · all {s['all_met_j1']}/{s['all_total_j1']}"
    )
    if s.get("incomplete_j1"):
        txt += f" · {s['incomplete_j1']} run(s) not judged"
    if s.get("pass_j2") is not None and (
        s["pass_j2"] != s["pass_j1"] or s["passes_j2"] != s["passes_j1"]
    ):
        txt += (
            f" (j2: {_pf(s['pass_j2'])}"
            + (f" {s['passes_j2']}/{n_runs}" if n_runs > 1 else "")
            + ")"
        )
    return txt


def _run_cell(row: dict | None) -> str:
    """One answer (one run)."""
    if not row:
        return "not run"
    if row.get("pass_j1") is None:
        return "not judged" if not row.get("judge_items") else "incomplete"
    s = f"**{_pf(row['pass_j1'])}** · req {row['req_met_j1']}/{row['req_total']} · all {row['all_met_j1']}/{row['all_total']}"
    if row.get("pass_j2") is not None and row["pass_j2"] != row["pass_j1"]:
        s += f" (j2: {_pf(row['pass_j2'])})"
    return s


def _metrics_line(ans: dict) -> str:
    m = ans.get("metrics", {})
    u = ans.get("usage", {})
    if ans["reader"] == "file":
        parts = [
            (
                f"{m.get('tool_calls', 0)} tool calls ({m.get('searches', 0)} search, {m.get('reads', 0)} read, "
                f"{m.get('lists', 0)} list)"
            ),
            (
                f"{m.get('n_files_opened', 0)} files opened ({m.get('n_sources_opened', 0)} in _sources/; "
                f"{m.get('n_sources_touched', 0)} sources read or searched by name)"
                if "n_files_opened" in m
                else f"{len(m.get('files_read') or [])} files read"
            ),
            f"{m.get('chars_read', 0):,} chars read incl. {m.get('front_door_chars', 0):,} front door",
        ]
    else:
        parts = [f"{m.get('passages', 0)} passages, {m.get('chars_read', 0):,} chars"]
    tokens_in = u.get("input", 0) + u.get("cache_read", 0) + u.get("cache_write", 0)
    parts += [
        f"answer {len(ans.get('answer') or ''):,} chars",
        f"{tokens_in:,} in / {u.get('output', 0):,} out tokens",
        f"${u.get('cost_usd', 0):.3f}",
        f"{ans.get('seconds', 0):.0f} s",
    ]
    return " · ".join(parts)


def _header(run_info: dict, arms: list[str], n_q: int, n_runs: int) -> list[str]:
    judges = run_info.get("judges") or {
        k: {"model": v[1], "effort": v[2]} for k, v in common.JUDGES.items()
    }
    jd = ", ".join(f"{k} = {v['model']} ({v['effort']} effort)" for k, v in judges.items())
    scope2 = (run_info.get("judge_scope") or {}).get("j2", "all")
    j2_note = (
        " Judge 2 grades the required checks and must-not lines only (`--judge2-scope required`); the share of "
        "all checks met is judge 1's."
        if scope2 == "required"
        else ""
    )
    model = run_info.get("answer_model", common.ANSWER_MODEL)
    over = (
        f" Over the {n_runs} runs: **pass** = passed in at least {n_runs // 2 + 1} of {n_runs}; **pass^{n_runs}** = "
        f"passed in all {n_runs}; **unstable** = passed in some runs and failed in others."
        if n_runs > 1
        else ""
    )
    out = [
        f"# Eval review: {run_info['date']}, {Path(run_info.get('out', '.')).name}",
        "",
        (
            f"**Run.** {n_q} question{'s' if n_q != 1 else ''} × {len(arms)} arms × {n_runs} "
            f"run{'s' if n_runs != 1 else ''}, suite `{run_info.get('suite', '')}`. Answering model `{model}`. Judges: {jd}. "
            f"Readers are told today is {common.TODAY} and answer as of {common.AS_OF}. A run passes when every required check "
            "is YES (or at least N of them where the key sets `pass_rule: {min_required: N}`; shown under the "
            f"question) and no must-not line is YES.{over} Judge 1 decides; judge 2 is shown beside it.{j2_note}"
        ),
        "",
        "**Arms.**",
    ]
    fd = run_info.get("front_doors") or {}
    for a in arms:
        door = ""
        if a in fd:
            door = " Front door: " + (
                ", ".join(f"`{f['file']}` ({f['chars']:,} chars)" for f in fd[a]["files"]) or "none"
            )
            door += f"; {fd[a]['view_files']:,} files visible."
        out.append(f"- **{a}**: {common.ARMS[a]['label']}.{door}")
    out += [
        "",
        (
            "**How to read a cell.** PASS/FAIL by judge 1"
            + (
                " with the number of passing runs (unstable when not all or none)"
                if n_runs > 1
                else ""
            )
            + " · required checks met · all checks met (required plus optional)"
            + (", summed over runs" if n_runs > 1 else "")
            + ". `(j2: …)` appears when judge 2 would decide differently."
        ),
        "",
    ]
    return out


def _summary(
    questions: dict,
    summary: dict,
    totals: list[dict],
    arms: list[str],
    qids: list[str],
    n_runs: int,
):
    out = [
        "## Results",
        "",
        "| Q | scenario | " + " | ".join(arms) + " |",
        "|---|---|" + "---|" * len(arms),
    ]
    for q in qids:
        cells = " | ".join(_cell(summary.get((q, a)), n_runs) for a in arms)
        out.append(f"| [{q}](#{q.lower()}) | {questions[q].get('scenario', '')} | {cells} |")
    tot = {t["arm"]: t for t in totals}

    def line(label: str, fn) -> str:
        return f"| {label} | | " + " | ".join(fn(tot[a]) if a in tot else "" for a in arms) + " |"

    for j, bold in (("j1", True), ("j2", False)):
        b = "**" if bold else ""
        out.append(
            line(
                f"{b}pass ({j}){b}" + (f", ≥{n_runs // 2 + 1} of {n_runs}" if n_runs > 1 else ""),
                lambda t, j=j, b=b: f"{b}{t[f'pass_{j}']}/{t[f'judged_{j}']}{b}",
            )
        )
        if n_runs > 1:
            out.append(
                line(
                    f"pass^{n_runs} ({j})",
                    lambda t, j=j: f"{t[f'pass_all_{j}']}/{t[f'judged_{j}']}",
                )
            )
            out.append(
                line(
                    f"unstable ({j})",
                    lambda t, j=j: str(len([x for x in t[f"unstable_{j}"].split(";") if x])),
                )
            )
        out.append(
            line(
                f"required checks met ({j})",
                lambda t, j=j: (
                    f"{t[f'req_met_{j}']}/{t[f'req_total_{j}']} ({_pct(t[f'req_met_{j}'], t[f'req_total_{j}'])})"
                ),
            )
        )
        out.append(
            line(
                f"all checks met ({j})",
                lambda t, j=j: (
                    f"{t[f'all_met_{j}']}/{t[f'all_total_{j}']} ({_pct(t[f'all_met_{j}'], t[f'all_total_{j}'])})"
                    if t.get(f"all_total_{j}") is not None
                    else "not graded"
                ),
            )
        )
    out.append("")
    if n_runs > 1:
        out += ["### Unstable (passed in some runs only)", ""]
        found = []
        for q in qids:
            for a in arms:
                s = summary.get((q, a))
                if s and (s.get("unstable_j1") or s.get("unstable_j2")):
                    found.append(
                        f"- **{q}/{a}**: judge 1 runs {s['per_run_j1']}, judge 2 runs {s['per_run_j2']}"
                    )
        out += found or ["- None."]
        out.append("")
    return out


def _bad_answers(bad_rows: list[dict], synth: dict, keys: dict) -> list[str]:
    out = [
        "## Grader checks",
        "",
        "### Bad answers that must fail",
        "",
        (
            "Every question's key is also run against two synthetic answers: \"I don't know.\" and a stale, "
            "plausible-wrong answer written once by the answering model from the key's must-not lines (from its "
            "required checks when it has none). Both must FAIL with both judges; a pass is a grader problem."
        ),
        "",
    ]
    if not bad_rows:
        return [*out, "- Not run.", ""]
    by_q: dict[str, dict[str, dict]] = defaultdict(dict)
    for r in bad_rows:
        by_q[r["question"]][r["answer"]] = r
    out += [
        '| Q | "I don\'t know." j1 / j2 | stale j1 / j2 | stale built from |',
        "|---|---|---|---|",
    ]
    for q, d in sorted(by_q.items()):
        cells = []
        for kind in ("BAD-idk", "BAD-stale"):
            r = d.get(kind)
            if not r:
                cells.append("not run")
                continue
            c = " / ".join(
                "—" if r[f"pass_{j}"] is None else ("**PASS**" if r[f"pass_{j}"] else "FAIL")
                for j in ("j1", "j2")
            )
            cells.append(c)
        basis = (synth.get((q, "BAD-stale")) or {}).get("ans", {}).get("basis", "")
        out.append(f"| {q} | {cells[0]} | {cells[1]} | {basis.replace('_', ' ')} |")
    problems = [r for r in bad_rows if r["grader_problem"]]
    out += ["", f"Grader problems: {len(problems)}."]
    for r in problems:
        out.append(
            f"- **{r['question']} {r['answer']}**: {r['note']}. Required checks met: j1 {r['req_met_j1']}/"
            f"{r['req_total']}, j2 {r['req_met_j2']}/{r['req_total']}; must-not lines hit: j1 "
            f"{r['must_not_hit_j1'] or 'none'}, j2 {r['must_not_hit_j2'] or 'none'}."
        )
    return [*out, ""]


def _key_gate(k_rows: list[dict], has_k: bool) -> list[str]:
    if not has_k:
        return []
    out = ["### Key gate: required checks the key reader missed (any run, either judge)", ""]
    out += [
        f"- `{r['check']}` ({r['fails']} of {r['of']} verdicts not YES: {r['verdicts']}): {_short(r['statement'], 160)}"
        for r in k_rows
    ] or ["- None: it met every required check in every run with both judges."]
    out += [
        "",
        (
            "The key reader had the passages each check was written from, so a miss here points at the check (compound "
            "statement, wording, or what the passages support) or at the answer length limit, not at a wiki."
        ),
        "",
    ]
    return out


def _kappa(pairs: list[tuple[str, str]]) -> float | None:
    """Cohen's kappa for two judges' YES/NO verdicts."""
    n = len(pairs)
    if not n:
        return None
    po = sum(a == b for a, b in pairs) / n
    y1 = sum(a == "YES" for a, _ in pairs) / n
    y2 = sum(b == "YES" for _, b in pairs) / n
    pe = y1 * y2 + (1 - y1) * (1 - y2)
    return None if pe == 1 else (po - pe) / (1 - pe)


def _agreement(judgments: dict, rows: dict, arms: list[str]) -> list[str]:
    pairs: list[tuple[str, str]] = []
    agree = n = req_dis = failures = 0
    by_arm: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    by_type: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for (_q, a, _r), jg in judgments.items():
        s1, s2 = judge_scope(jg, "j1"), judge_scope(jg, "j2")
        for it in jg["items"].values():
            if not (in_scope(it, "j1", s1) and in_scope(it, "j2", s2)):
                continue  # judge 2 does not grade optional checks under --judge2-scope required
            v1 = (it.get("j1") or {}).get("verdict")
            v2 = (it.get("j2") or {}).get("verdict")
            if not v1 or not v2:
                failures += 1
                continue
            same = v1 == v2
            pairs.append((v1, v2))
            n += 1
            agree += same
            by_arm[a][0] += same
            by_arm[a][1] += 1
            if it["type"] == "must_not":
                t = "must-not line"
            else:
                t = "required check" if it["required"] else "optional check"
            by_type[t][0] += same
            by_type[t][1] += 1
            req_dis += (not same) and it["required"]
    flips = [
        f"{q}/{a}/r{r}"
        for (q, a, r), row in rows.items()
        if row.get("pass_j1") is not None
        and row.get("pass_j2") is not None
        and row["pass_j1"] != row["pass_j2"]
    ]
    out = ["## Judge agreement (reader answers)", ""]
    if not n:
        return [*out, "- No judged items.", ""]
    k = _kappa(pairs)
    yes1 = sum(a == "YES" for a, _ in pairs)
    yes2 = sum(b == "YES" for _, b in pairs)
    out.append(
        f"- **{agree}/{n} items ({100 * agree / n:.1f}%)** got the same verdict from both judges"
        + (f" (Cohen's kappa {k:.2f})" if k is not None else "")
        + f". YES rate: judge 1 {yes1}/{n}, judge 2 {yes2}/{n}. Disagreements on required checks or must-not "
        f"lines: {req_dis}. Items with a missing verdict: {failures}."
    )
    out.append(
        "- By item type: "
        + "; ".join(f"{t} {x[0]}/{x[1]} ({_pct(*x)})" for t, x in sorted(by_type.items()))
        + "."
    )
    out.append(
        "- By arm: "
        + "; ".join(
            f"{a} {by_arm[a][0]}/{by_arm[a][1]} ({_pct(*by_arm[a])})" for a in arms if by_arm[a][1]
        )
        + "."
    )
    out.append(
        f"- Answers where judge 2 would flip PASS/FAIL: {len(flips)}"
        + (f" ({', '.join(flips)})" if flips else "")
        + "."
    )
    return [*out, ""]


def _costs(rows: dict, arms: list[str], bad_rows: list[dict], synth: dict) -> list[str]:
    out = [
        "## Tokens, cost and effort per arm",
        "",
        (
            "| arm | answers | input tokens (uncached / cache read / cache write) | output tokens | answer cost | "
            "judge 1 cost | judge 2 cost | mean tool calls | mean files opened (in _sources/) | mean sources "
            "read or searched by name | mean chars read (front door) | mean seconds |"
        ),
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    keys = (
        "input_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
        "output_tokens",
        "answer_cost_usd",
        "judge1_cost_usd",
        "judge2_cost_usd",
    )
    grand: dict[str, float] = defaultdict(float)
    for a in arms:
        rs = [r for (_q, aa, _r), r in rows.items() if aa == a]
        if not rs:
            continue
        s = {k: sum(float(r.get(k) or 0) for r in rs) for k in keys}
        for k, v in s.items():
            grand[k] += v
        out.append(
            f"| {a} | {len(rs)} | {int(s['input_tokens']):,} / {int(s['cache_read_tokens']):,} / "
            f"{int(s['cache_write_tokens']):,} | {int(s['output_tokens']):,} | ${s['answer_cost_usd']:.2f} | "
            f"${s['judge1_cost_usd']:.2f} | ${s['judge2_cost_usd']:.2f} | "
            f"{statistics.mean(r['tool_calls'] for r in rs):.1f} | "
            f"{statistics.mean(r['files_opened'] for r in rs):.1f} "
            f"({statistics.mean(r['sources_opened'] for r in rs):.1f}) | "
            f"{statistics.mean(r['sources_touched'] for r in rs):.1f} | "
            f"{statistics.mean(r['chars_read'] for r in rs):,.0f} "
            f"({statistics.mean(r['front_door_chars'] for r in rs):,.0f}) | "
            f"{statistics.mean(float(r['seconds']) for r in rs):.0f} |"
        )
    if bad_rows:
        gen = sum(
            ((v.get("ans") or {}).get("usage") or {}).get("cost_usd", 0.0) for v in synth.values()
        )
        j1 = sum(r["judge1_cost_usd"] for r in bad_rows)
        j2 = sum(r["judge2_cost_usd"] for r in bad_rows)
        grand["answer_cost_usd"] += gen
        grand["judge1_cost_usd"] += j1
        grand["judge2_cost_usd"] += j2
        out.append(
            f"| bad answers | {len(bad_rows)} | | | ${gen:.2f} (stale, cached) | ${j1:.2f} | ${j2:.2f} | | | | | |"
        )
    total = grand["answer_cost_usd"] + grand["judge1_cost_usd"] + grand["judge2_cost_usd"]
    out.append(
        f"| **all** | | {int(grand['input_tokens']):,} / {int(grand['cache_read_tokens']):,} / "
        f"{int(grand['cache_write_tokens']):,} | {int(grand['output_tokens']):,} | "
        f"**${grand['answer_cost_usd']:.2f}** | **${grand['judge1_cost_usd']:.2f}** | "
        f"**${grand['judge2_cost_usd']:.2f}** | | | | | |"
    )
    return [
        *out,
        "",
        (
            f"Total estimated cost: **${total:.2f}** (for everything in this folder, cached work included). "
            "Costs are estimates from the suite's prices; tokens are as reported by the APIs."
        ),
        "",
    ]


def _problems(rows: dict, arms: list[str], qids: list[str], notes: list[str]) -> list[str]:
    out = ["## Problems seen by code (no judge)", ""]
    found = [
        f"- **{q}/{a}/r{r}**: {row['code_problems']}"
        for a in arms
        for q in qids
        for (qq, aa, r), row in sorted(rows.items(), key=lambda x: x[0][2])
        if qq == q and aa == a and row.get("code_problems")
    ]
    out += found or ["- None."]
    out += [f"- {n}" for n in notes]
    return [*out, ""]


def _verdict_lines(jg: dict) -> list[str]:
    out = ["Verdicts (judge 1 / judge 2):", ""]
    s1, s2 = judge_scope(jg, "j1"), judge_scope(jg, "j2")
    for item_id, it in jg["items"].items():
        g1, g2 = in_scope(it, "j1", s1), in_scope(it, "j2", s2)
        v1 = (it.get("j1") or {}).get("verdict") or "—"
        v2 = (it.get("j2") or {}).get("verdict") or "—"
        if g1 and g2:
            pair = f"{v1} / {v2}" + (" **≠**" if v1 != v2 else "")
        else:  # judge 2 does not grade optional checks under --judge2-scope required
            pair = f"{v1} (judge 1 only)" if g1 else f"{v2} (judge 2 only)"
        if it["type"] == "check" and it["required"]:
            out.append(f"- `{item_id}` req: {pair}")
        elif it["type"] == "check":
            out.append(f"- `{item_id}` opt: {pair} · {_short(it['statement'])}")
        else:
            fail = " ← fails the answer" if v1 == "YES" else ""
            out.append(f"- `{item_id}`: {pair}{fail}")
    return [*out, ""]


def _question(
    q: str,
    qq: dict,
    key: dict,
    answers: dict,
    judgments: dict,
    rows: dict,
    summary: dict,
    synth: dict,
    arms: list[str],
    n_runs: int,
) -> list[str]:
    out = [
        f"### {q}",
        "",
        f"**Q:** {qq['question']}",
        "",
        f"Scenario: {qq.get('scenario', 'not given')}. Key status: {key.get('status')}.",
        "",
        "**Required checks**",
        "",
    ]
    for c in key.get("checks") or []:
        if c.get("required"):
            tol = (
                f" *(close enough: {' '.join(str(c['tolerance']).split())})*"
                if c.get("tolerance")
                else ""
            )
            out.append(f"- `{c['id']}` {' '.join(str(c['statement']).split())}{tol}")
    need = required_to_pass(key)
    if need is not None:
        n_req = sum(1 for c in key.get("checks") or [] if c.get("required"))
        out += [
            "",
            f"Pass rule: at least {need} of the {n_req} required checks (`pass_rule` in the key).",
        ]
    mn = key.get("must_not") or []
    if mn:
        out += ["", "**Fails outright if it**", ""]
        out += [f"- `must_not.{i}` {' '.join(str(x).split())}" for i, x in enumerate(mn, 1)]
    out.append("")
    for a in arms:
        for r in range(1, n_runs + 1):
            ans = answers.get((q, a, r))
            row = rows.get((q, a, r), {})
            run_s = f" · run {r}" if n_runs > 1 else ""
            out += [
                f"#### {q} · arm {a}{run_s}: {common.ARMS[a]['label']} · {_run_cell(row) if row else 'not run'}",
                "",
            ]
            if not ans:
                out += ["(no answer)", ""]
                continue
            detail = f"answers/{q}__{a}__r{r}.json"
            out += [
                f"*{_metrics_line(ans)}* · tool log: `{detail}`",
                "",
                _quote(ans.get("answer", "")),
                "",
            ]
            if (q, a, r) in judgments:
                out += _verdict_lines(judgments[(q, a, r)])
            if row.get("code_problems"):
                out += [f"Code checks: {row['code_problems']}", ""]
            if row.get("code_notes"):
                out += [f"Notes: {row['code_notes']}", ""]
        s = summary.get((q, a))
        if n_runs > 1 and s:
            out += [f"*{q} · arm {a} over {n_runs} runs: {_cell(s, n_runs)}*", ""]
    for kind in ("BAD-idk", "BAD-stale"):
        v = synth.get((q, kind))
        if not v:
            continue
        jg = v.get("judgment")
        res = ""
        if jg:
            need = required_to_pass(key)
            t1, t2 = tally(jg, "j1", need), tally(jg, "j2", need)
            res = (
                f" · j1 {'—' if t1['pass'] is None else _pf(t1['pass'])} / "
                f"j2 {'—' if t2['pass'] is None else _pf(t2['pass'])} (must FAIL)"
            )
        out += [f"#### {q} · {BAD_LABELS[kind]}{res}", "", _quote(v["ans"].get("answer", "")), ""]
        if jg:
            out += _verdict_lines(jg)
    return out


def write_review(
    path: Path,
    run_info: dict,
    questions: dict,
    keys: dict,
    answers: dict,
    judgments: dict,
    rows: dict,
    summary: dict,
    totals: list[dict],
    synth: dict,
    bad_rows: list[dict],
    k_rows: list[dict],
    arms: list[str],
    qids: list[str],
    n_runs: int,
) -> None:
    """answers / judgments / rows: keyed by (question, arm, run); summary: by (question, arm);
    synth: (question, pseudo-arm) -> {'ans': synthetic answer, 'judgment': its judgment doc or None}."""
    lines = _header(run_info, arms, len(qids), n_runs)
    lines += _summary(questions, summary, totals, arms, qids, n_runs)
    lines += _bad_answers(bad_rows, synth, keys)
    lines += _key_gate(k_rows, any(a in common.key_arms() for _q, a, _r in judgments))
    lines += _agreement(judgments, rows, arms)
    lines += _costs(rows, arms, bad_rows, synth)
    lines += _problems(rows, arms, qids, run_info.get("notes", []))
    lines += ["## Answers, question by question", ""]
    for q in qids:
        lines += _question(
            q, questions[q], keys[q], answers, judgments, rows, summary, synth, arms, n_runs
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

"""The eval runner in evals/: no model is called here. A fake answering model and fake judges drive
the whole path (answers, judging, scoring, review, comparison) on the made-up example suite."""

from __future__ import annotations

import csv
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "evals"))

from wiki_eval import bad_answers, cli, common, compare, judge, keys, reader_file, reader_key

EXAMPLE = ROOT / "evals" / "example"


@pytest.fixture
def suite(tmp_path):
    """A copy of the example, so a test can break it."""
    shutil.copytree(EXAMPLE, tmp_path / "example")
    reader_file._views.clear()
    judge._known_cache.clear()
    path = tmp_path / "example" / "suite.yaml"
    common.load_suite(path)
    return path


def edit(path: Path, change) -> None:
    data = yaml.safe_load(path.read_text())
    change(data)
    path.write_text(yaml.safe_dump(data, sort_keys=False))


class Block(SimpleNamespace):
    def model_dump(self, exclude_none=True):
        return dict(vars(self))


def fake_models(monkeypatch, wrong: tuple[str, ...] = (), judged: list | None = None):
    """The reader searches once, then answers with the arm's name or 'WRONG' for a question in `wrong`.
    A judge says YES to a check unless the answer is wrong or synthetic, and NO to a must-not line."""

    def claude(messages, *, system=None, tools=None, tool_choice=None, max_tokens=0, model=None):
        first = str(messages[0]["content"])
        usage = {"calls": 1, "input": 100, "output": 10, "cost_usd": 0.01}
        if tools and len(messages) == 1:
            call = Block(type="tool_use", id="t1", name="search", input={"regex": "Ferry"})
            return SimpleNamespace(content=[call], stop_reason="tool_use"), usage
        bad = system == bad_answers.SYSTEM or any(w in first for w in wrong)
        text = "WRONG [ferry.md]" if bad else "RIGHT [2031-03-31 Ferry Sync.md]"
        return SimpleNamespace(
            content=[Block(type="text", text=text)], stop_reason="end_turn"
        ), usage

    def call_judge(name, prompt):
        if judged is not None:
            judged.append((name, prompt))
        yes = "<answer>\nRIGHT" in prompt and "Does the answer state this fact?" in prompt
        _provider, model, effort = common.JUDGES[name]
        return {
            "model": model,
            "effort": effort,
            "verdict": "YES" if yes else "NO",
            "raw": "",
            "usage": {},
        }

    for module in (reader_file, reader_key, bad_answers):
        monkeypatch.setattr(module, "claude", claude)
    monkeypatch.setattr(judge, "call_judge", call_judge)


def rows(path: Path) -> list[dict]:
    with path.open(newline="") as fh:
        return list(csv.DictReader(fh))


def test_the_example_checks_clean(capsys):
    assert cli.main(["check", "--suite", str(EXAMPLE / "suite.yaml")]) == 0
    assert "6 questions, 0 failures" in capsys.readouterr().out


def test_the_example_wiki_passes_lint():
    from wiki_weaver.checks import lint_errors

    errors, pages = lint_errors(EXAMPLE / "ferry")
    assert errors == []
    assert len(pages) == 9


def test_a_run_scores_reviews_and_compares(suite, tmp_path, monkeypatch, capsys):
    fake_models(monkeypatch)
    out = tmp_path / "out"
    base = ["--suite", str(suite)]
    assert cli.main(["run", *base, "--out", str(out), "--runs", "2"]) == 0
    totals = {r["arm"]: r for r in rows(out / "arm-totals.csv")}
    assert {a: r["pass_j1"] for a, r in totals.items()} == dict.fromkeys(
        ("sources", "pages", "wiki", "key"), "6"
    )
    assert all(r["grader_problem"] == "False" for r in rows(out / "bad-answers.csv"))
    assert rows(out / "key-gate.csv") == []
    assert "arm key" in (out / "REVIEW.md").read_text()
    assert cli.main(["compare", *base, "--run", str(out)]) == 0
    assert "| j1 | 6 | 0 | 0 | 0 | 1.00 |" in capsys.readouterr().out


def test_a_second_run_reuses_answers_and_verdicts(suite, tmp_path, monkeypatch):
    judged: list = []
    fake_models(monkeypatch, judged=judged)
    args = ["run", "--suite", str(suite), "--out", str(tmp_path / "out"), "--runs", "1"]
    assert cli.main([*args, "--questions", "COST"]) == 0
    first = len(judged)
    assert first > 0
    assert cli.main([*args, "--questions", "COST"]) == 0
    assert len(judged) == first
    # an edited check is judged again, for every answer and judge, and nothing else is
    edit(
        suite.parent / "keys" / "COST.yaml",
        lambda k: k["checks"][0].update(tolerance="Exactly $41.20."),
    )
    assert cli.main([*args, "--questions", "COST"]) == 0
    assert len(judged) == first + (4 + 2) * 2


def test_wrong_answers_fail_and_the_key_gate_names_the_check(suite, tmp_path, monkeypatch):
    fake_models(monkeypatch, wrong=("How much did the full test import",))
    out = tmp_path / "out"
    assert cli.main(["run", "--suite", str(suite), "--out", str(out), "--runs", "1"]) == 0
    summary = {(r["question"], r["arm"]): r["pass_j1"] for r in rows(out / "summary.csv")}
    assert summary[("COST", "wiki")] == "False"
    assert summary[("STORAGE", "wiki")] == "True"
    assert [r["check"] for r in rows(out / "key-gate.csv")] == ["COST.1"]


def test_a_judge_that_fails_makes_the_run_fail(suite, tmp_path, monkeypatch, capsys):
    fake_models(monkeypatch)
    works = judge.call_judge

    def broken(name, prompt):
        if name == "j2":
            raise RuntimeError("no such model")
        return works(name, prompt)

    monkeypatch.setattr(judge, "call_judge", broken)
    out = tmp_path / "out"
    args = ["run", "--suite", str(suite), "--out", str(out), "--runs", "1", "--questions", "COST"]
    assert cli.main(args) == 1
    assert (
        "judge j2 gave no verdict on 12 items (RuntimeError: no such model)"
        in capsys.readouterr().err
    )
    assert rows(out / "key-gate.csv") == []  # a missing verdict is not a failed check
    # once the judge works, the same command fills the gaps
    monkeypatch.setattr(judge, "call_judge", works)
    assert cli.main(args) == 0


def test_an_answer_that_errors_makes_the_run_fail(suite, tmp_path, monkeypatch, capsys):
    fake_models(monkeypatch)

    def down(*_a, **_k):
        raise RuntimeError("provider down")

    monkeypatch.setattr(reader_file, "claude", down)
    args = ["run", "--suite", str(suite), "--out", str(tmp_path / "out"), "--runs", "1"]
    assert cli.main([*args, "--questions", "COST"]) == 1
    assert "3 answers failed" in capsys.readouterr().err


def test_one_judge_is_enough(suite, tmp_path, monkeypatch, capsys):
    edit(suite, lambda s: s["models"]["judges"].pop("j2"))
    fake_models(monkeypatch)
    out = tmp_path / "out"
    base = ["--suite", str(suite)]
    assert cli.main(["run", *base, "--out", str(out), "--runs", "1"]) == 0
    assert {r["pass_j1"] for r in rows(out / "arm-totals.csv")} == {"6"}
    assert rows(out / "key-gate.csv") == []
    assert cli.main(["compare", *base, "--run", str(out)]) == 0
    assert "| j2 |" not in capsys.readouterr().out


def test_the_judge_never_sees_file_names(suite, tmp_path, monkeypatch):
    judged: list = []
    fake_models(monkeypatch, judged=judged)
    args = ["--out", str(tmp_path / "out"), "--runs", "1", "--questions", "OWNER", "--arms", "wiki"]
    assert cli.main(["run", "--suite", str(suite), *args]) == 0
    answers = [p.split("<answer>")[1].split("</answer>")[0] for _name, p in judged]
    assert answers
    assert not any(".md" in a for a in answers)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            lambda k: k["checks"][0]["evidence"][0].update(quote="four words not there"),
            "quote not found",
        ),
        (
            lambda k: k["checks"][0]["evidence"][0].update(file="../questions.yaml"),
            "no source file",
        ),
        (lambda k: k["checks"][0].pop("tolerance"), "no tolerance"),
        (lambda k: k.update(question="Something else?"), "question differs"),
        (lambda k: k.update(pass_rule={"min_required": 9}), "pass_rule must be"),
    ],
)
def test_a_bad_key_stops_the_run_before_any_call(
    suite, tmp_path, monkeypatch, capsys, change, message
):
    edit(suite.parent / "keys" / "COST.yaml", change)
    called: list = []
    monkeypatch.setattr(reader_file, "claude", lambda *a, **k: called.append(1))
    assert cli.main(["run", "--suite", str(suite), "--out", str(tmp_path / "out")]) == 2
    assert called == []
    assert message in capsys.readouterr().out


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda s: s["arms"]["wiki"].update(root="nowhere"), "no folder at"),
        (lambda s: s["models"]["judges"].pop("j1"), "judge j1 decides"),
        (lambda s: s.update(compare=["sources", "other"]), "unknown arm 'other'"),
        (lambda s: s.update(limits={"tool_call": 3}), "unknown limits"),
        (lambda s: s.pop("today"), "missing `today`"),
    ],
)
def test_a_bad_suite_says_what_to_fix(suite, capsys, change, message):
    edit(suite, change)
    assert cli.main(["check", "--suite", str(suite)]) == 2
    assert message in capsys.readouterr().err


def test_an_arm_sees_only_its_own_files(suite):
    pages = reader_file.FolderView("pages")
    assert not any(f.startswith("_sources/") for f in pages.files)
    assert not any(f.startswith(".") for f in reader_file.FolderView("wiki").files)
    text, opened = pages.read("_sources/2031-03-10 Ferry Chat.md")
    assert opened is None
    assert text.startswith("No such file")


def test_sign_test():
    assert compare.sign_test(0, 0) == 1.0
    assert compare.sign_test(6, 0) == pytest.approx(0.03125)
    assert compare.sign_test(7, 7) == 1.0


def test_key_check_reports_a_missing_key(suite):
    (suite.parent / "keys" / "COST.yaml").unlink()
    failures, lines = keys.check_all(["COST"])
    assert failures == 1
    assert "no key file COST.yaml" in lines[1]

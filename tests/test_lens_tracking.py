"""Ingest tracks the lens for reweave: it records the baseline when a wiki has none, never
changes one that exists, and says when lens.md or a standing correction has changed since.
Model-free: the engine is the stand-in from test_contract_corpus (the real glue steps, model
outputs by hand) or, where only the CLI's part matters, one that does nothing."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from rwfix import LENS, LENS_NEW, fake_engine, make_wiki, ww
from test_contract_corpus import _engine, _newest_result, _pack
from test_steps import ORCHARD

from wiki_weaver import cli, pidlock
from wiki_weaver import reweave as rw

SUBJECT = "chore: start tracking the lens for reweave"
LENS_REASON = "lens.md changed since the wiki was last brought in line"
FIELDS = ("lens_tracking_started", "reweave_suggested", "reweave_reasons")
STARTED = (True, False, [])
QUIET = (False, False, [])


def idle(*a, **kw) -> int:
    """An engine that does nothing, for tests of what the CLI does around it."""
    return 0


def ingest(w: Path, monkeypatch, *args: str, engine=None) -> tuple[int, dict]:
    """`wiki-weaver ingest` in this process: (exit code, the run's record), which is the same
    in result.json and in .wiki/last-run.json."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", os.environ.get("ANTHROPIC_API_KEY") or "x")
    monkeypatch.setattr(cli, "run_graph", engine or _engine())
    a = cli.build_parser().parse_args(["ingest", "--wiki", str(w), *args])
    code = a.func(a)
    data = json.loads((w / ".wiki/last-run.json").read_text())
    assert data == _newest_result(w)
    return code, data


def said(data: dict) -> tuple:
    return tuple(data[k] for k in FIELDS)


def git(w: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=w,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def head(w: Path) -> str:
    return git(w, "rev-parse", "HEAD").strip()


def subjects(w: Path) -> list[str]:
    """Commit subjects, oldest first."""
    return git(w, "log", "--reverse", "--format=%s").splitlines()


def drop(w: Path, n: int) -> str:
    """A new source in _inbox/."""
    name = f"2031-04-{n:02} Note.md"
    (w / "_inbox" / name).write_text(f"# Note {n}\n\nWren Talbot: the kettle count is {n}.\n")
    return name


def edit_lens(w: Path, line: str = "Track the kettles too.") -> str:
    p = w / "lens.md"
    p.write_text(p.read_text() + f"\n{line}\n")
    return p.read_text()


def correct(w: Path, name: str, fix: str = "say less") -> Path:
    p = w / "lens" / "corrections" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"What's wrong: too long\nFix: {fix}\nWhy: readers skim\n")
    return p


def baseline(w: Path) -> dict[str, bytes]:
    return {rel: (w / rel).read_bytes() for rel in (rw.APPLIED_REL, rw.LENS_APPLIED_REL)}


def forget(w: Path) -> None:
    """Make ``w`` a wiki from before ingest tracked the lens."""
    git(w, "rm", "-rq", rw.STATE_DIR)
    git(w, "commit", "-qm", "a wiki from before tracking")
    assert not (w / rw.STATE_DIR).exists()


@pytest.fixture
def one(corpus: Path) -> Path:
    """A new wiki: a lens, no page, one source waiting."""
    for f in (corpus / "_inbox").glob("*.md"):
        if f.name != ORCHARD:
            f.unlink()
    return corpus


@pytest.fixture
def built(one: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A wiki after its first ingest, tracked."""
    assert ingest(one, monkeypatch)[0] == 0
    return one


# ---------------------------------------------------------------- the baseline


def test_the_first_ingest_of_a_new_wiki_starts_tracking(one: Path, monkeypatch):
    lens = (one / "lens.md").read_text()
    code, data = ingest(one, monkeypatch)
    assert code == 0 and said(data) == STARTED
    assert rw.has_baseline(one) and rw.applied_lens(one) == lens
    state = rw.read_state(one)
    assert state["lens_sha256"] == rw.sha256_text(lens) and state["corrections"] == {}
    (row,) = state["history"]
    assert (row["how"], row["run_id"]) == ("ingest-start", data["run_id"])


def test_the_baseline_is_its_own_commit_before_the_first_source(one: Path, monkeypatch):
    ingest(one, monkeypatch)
    log = subjects(one)
    assert log.count(SUBJECT) == 1
    assert log.index(SUBJECT) < log.index(f"ingest: {ORCHARD}")
    sha = git(one, "log", "--format=%H", f"--grep={SUBJECT}").strip()
    files = git(one, "show", "--name-only", "--format=", sha).split()
    assert sorted(files) == sorted([rw.APPLIED_REL, rw.LENS_APPLIED_REL])
    assert not git(one, "status", "--porcelain").strip()


def test_a_later_ingest_never_changes_the_baseline(built: Path, monkeypatch):
    before = baseline(built)
    drop(built, 1)
    code, data = ingest(built, monkeypatch)
    assert code == 0 and said(data) == QUIET
    edit_lens(built)
    correct(built, "a.md")
    drop(built, 2)
    code, data = ingest(built, monkeypatch)
    assert code == 0 and data["reweave_suggested"] is True
    assert baseline(built) == before
    assert subjects(built).count(SUBJECT) == 1


def test_a_lens_edited_before_the_first_ingest_is_the_baseline(one: Path, monkeypatch):
    # a run with nothing to do on a wiki with no pages does not start tracking: nothing was
    # built under this lens yet
    source = (one / "_inbox" / ORCHARD).read_bytes()
    (one / "_inbox" / ORCHARD).unlink()
    before = head(one)
    code, data = ingest(one, monkeypatch)
    assert code == 3 and said(data) == QUIET
    assert head(one) == before and not (one / rw.STATE_DIR).exists()
    lens = edit_lens(one)
    correct(one, "a.md")
    (one / "_inbox" / ORCHARD).write_bytes(source)
    code, data = ingest(one, monkeypatch)
    assert code == 0 and said(data) == STARTED
    assert rw.applied_lens(one) == lens and list(rw.read_state(one)["corrections"]) == ["a.md"]
    drop(one, 1)
    assert said(ingest(one, monkeypatch)[1]) == QUIET


def test_an_existing_wiki_starts_at_its_next_ingest(built: Path, monkeypatch):
    correct(built, "old.md")
    forget(built)
    drop(built, 1)
    code, data = ingest(built, monkeypatch)
    assert code == 0 and said(data) == STARTED
    assert list(rw.read_state(built)["corrections"]) == ["old.md"]
    drop(built, 2)
    assert said(ingest(built, monkeypatch)[1]) == QUIET


def test_an_existing_wiki_starts_even_with_nothing_to_ingest(built: Path, monkeypatch):
    """`reweave` tells a wiki with no baseline to run an ingest first: that has to work when
    no source is waiting."""
    forget(built)
    code, data = ingest(built, monkeypatch)
    assert code == 3 and data["verdict"] == "empty" and said(data) == STARTED
    assert rw.has_baseline(built) and subjects(built)[-1] == SUBJECT
    assert not git(built, "status", "--porcelain").strip()


def test_a_wiki_with_no_git_gets_both(built: Path, monkeypatch):
    forget(built)
    shutil.rmtree(built / ".git")
    drop(built, 1)
    code, data = ingest(built, monkeypatch)
    assert code == 0 and said(data) == STARTED
    assert subjects(built) == ["chore: scaffold wiki", SUBJECT, "ingest: 2031-04-01 Note.md"]


@pytest.mark.parametrize(
    "args", [["--source", ORCHARD], ["--limit", "1"], ["--max-cycles", "4"], ["--keep-going"]]
)
def test_every_way_to_run_ingest_starts_tracking(one: Path, monkeypatch, args: list[str]):
    code, data = ingest(one, monkeypatch, *args)
    assert code == 0 and said(data) == STARTED and rw.has_baseline(one)


# ---------------------------------------------------------------- the suggestion


def test_a_lens_edit_is_flagged_on_every_ingest_until_the_baseline_moves(built: Path, monkeypatch):
    edit_lens(built)
    for n in (1, 2):
        drop(built, n)
        code, data = ingest(built, monkeypatch)
        assert code == 0 and said(data) == (False, True, [LENS_REASON])
    code, data = ingest(built, monkeypatch)  # nothing to do: the flag stands
    assert code == 3 and said(data) == (False, True, [LENS_REASON])
    rw.mark_applied(built, "r1")
    drop(built, 3)
    assert said(ingest(built, monkeypatch)[1]) == QUIET


def test_corrections_new_and_changed_are_reasons_and_removed_is_not(one: Path, monkeypatch):
    kept, gone = correct(one, "b kept.md"), correct(one, "c gone.md")
    assert said(ingest(one, monkeypatch)[1]) == STARTED
    correct(one, "a new.md")
    drop(one, 1)
    assert said(ingest(one, monkeypatch)[1]) == (False, True, ["new correction: a new.md"])
    correct(one, "b kept.md", "say even less")
    gone.unlink()
    edit_lens(one)
    drop(one, 2)
    want = [LENS_REASON, "new correction: a new.md", "changed correction: b kept.md"]
    assert said(ingest(one, monkeypatch)[1]) == (False, True, want)
    assert kept.exists() and not gone.exists()


def test_a_removed_correction_alone_is_not_flagged(one: Path, monkeypatch):
    correct(one, "a.md")
    ingest(one, monkeypatch)
    shutil.rmtree(one / "lens" / "corrections")  # the whole folder, as an archive drops it
    drop(one, 1)
    code, data = ingest(one, monkeypatch)
    assert code == 0 and said(data) == QUIET
    assert list(rw.read_state(one)["corrections"]) == ["a.md"]  # the baseline is as it was


def test_no_corrections_folder_starts_and_flags_the_first_one(one: Path, monkeypatch):
    shutil.rmtree(one / "lens")
    assert said(ingest(one, monkeypatch)[1]) == STARTED
    correct(one, "a.md")
    drop(one, 1)
    assert said(ingest(one, monkeypatch)[1]) == (False, True, ["new correction: a.md"])


def test_the_flag_agrees_with_what_reweave_would_plan(built: Path):
    def agree() -> list[str]:
        why = rw.changed_since_baseline(built)
        assert bool(why) == any(not t.removed for t in rw.detect_all(built)), why
        return why

    assert agree() == []
    c = correct(built, "a.md")
    assert agree() == ["new correction: a.md"]
    rw.mark_applied(built, "r1")
    correct(built, "a.md", "say more")
    assert agree() == ["changed correction: a.md"]
    c.unlink()
    assert agree() == []
    edit_lens(built)
    assert agree() == [LENS_REASON]
    shutil.rmtree(built / rw.STATE_DIR)
    assert rw.changed_since_baseline(built) == []  # no baseline: nothing to compare with


def test_the_flag_changes_nothing_a_caller_gates_on(built: Path, tmp_path: Path, monkeypatch):
    """Twin wikis with the same lens and the same source, one last brought in line with an
    older lens: the same exit code and the same record, the flag and the clock aside."""
    twin = tmp_path / "twin"
    shutil.copytree(built, twin)
    older = twin / rw.LENS_APPLIED_REL
    older.write_text(older.read_text() + "\nA line the lens has lost since.\n")
    records = []
    for w, flagged in ((built, False), (twin, True)):
        drop(w, 1)
        code, data = ingest(w, monkeypatch)
        assert code == 0 and data["reweave_suggested"] is flagged and "warnings" not in data
        aside = {*FIELDS, "run_id", "started", "finished", "wall_seconds"}
        records.append({k: v for k, v in data.items() if k not in aside})
    assert records[0] == records[1]


def test_the_in_progress_record_carries_the_fields(one: Path, monkeypatch):
    drop(one, 1)
    seen: list[dict] = []
    real = _engine()

    def watched(graph, corpus, params, logs_root, **kw):
        run = Path(params["run_dir"]).parent / "result.json"
        seen.append(json.loads(run.read_text()))  # as the engine starts
        code = real(graph, corpus, params, logs_root, **kw)
        seen.append(json.loads(run.read_text()))  # as the steps refreshed it, per source
        return code

    assert ingest(one, monkeypatch, engine=watched)[0] == 0
    assert [(d["status"], d["counts"]["total"]) for d in seen] == [
        ("in_progress", 0),
        ("in_progress", 2),
    ]
    assert all(said(d) == STARTED for d in seen)


# ---------------------------------------------------------------- runs that end badly


def test_a_run_that_holds_every_source_keeps_the_baseline(one: Path, monkeypatch):
    code, data = ingest(one, monkeypatch, engine=_engine(hold=True))
    assert code == 5 and data["verdict"] == "failed" and said(data) == STARTED
    assert rw.has_baseline(one) and not git(one, "status", "--porcelain").strip()
    drop(one, 1)
    assert said(ingest(one, monkeypatch)[1]) == QUIET


def test_an_engine_failure_keeps_the_baseline(one: Path, monkeypatch):
    code, data = ingest(one, monkeypatch, engine=lambda *a, **kw: 1)
    assert code == 1 and data["errored"][0]["kind"] == "engine" and said(data) == STARTED
    assert rw.has_baseline(one) and subjects(one)[-1] == SUBJECT


def test_an_interrupted_run_keeps_the_baseline(one: Path, monkeypatch):
    def stop(*a, **kw):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        ingest(one, monkeypatch, engine=stop)
    data = _newest_result(one)
    assert data["errored"][0]["kind"] == "interrupted" and said(data) == STARTED
    assert rw.has_baseline(one)


def _no_key(w: Path, monkeypatch) -> None:
    monkeypatch.setattr(cli, "_preflight", lambda c: ["ANTHROPIC_API_KEY is not set"])


def _no_lens(w: Path, monkeypatch) -> None:
    (w / "lens.md").unlink()


def _dead_run(w: Path, monkeypatch) -> None:
    (w / ".wiki/work").mkdir()
    (w / ".wiki/work/draft.md").write_text("scratch no journal names")


@pytest.mark.parametrize(
    ("setup", "kind"), [(_no_key, "preflight"), (_no_lens, "preflight"), (_dead_run, "recovery")]
)
def test_a_refused_run_records_and_commits_nothing(one: Path, monkeypatch, setup, kind: str):
    setup(one, monkeypatch)
    status, before = git(one, "status", "--porcelain"), head(one)
    code, data = ingest(one, monkeypatch)
    assert code == 1 and data["errored"][0]["kind"] == kind and said(data) == QUIET
    assert head(one) == before and git(one, "status", "--porcelain") == status
    assert not (one / rw.STATE_DIR).exists()


def test_an_unknown_source_is_refused_before_tracking_starts(built: Path, monkeypatch):
    forget(built)
    before = head(built)
    code, data = ingest(built, monkeypatch, "--source", "nowhere.md")
    assert code == 1 and data["errored"][0]["kind"] == "usage" and said(data) == QUIET
    assert head(built) == before and not (built / rw.STATE_DIR).exists()


def test_a_locked_wiki_is_left_alone(one: Path, monkeypatch):
    monkeypatch.setattr(pidlock, "acquire", lambda path: False)
    before = head(one)
    a = cli.build_parser().parse_args(["ingest", "--wiki", str(one)])
    assert a.func(a) == 75
    assert head(one) == before and not (one / rw.STATE_DIR).exists()


# ---------------------------------------------------------------- tracking never costs an ingest


def test_a_baseline_that_cannot_be_written_does_not_stop_the_ingest(
    one: Path, monkeypatch, capsys: pytest.CaptureFixture[str]
):
    (one / rw.STATE_DIR).write_text("a file where the folder goes")
    code, data = ingest(one, monkeypatch)
    assert code == 0 and data["verdict"] == "converged" and said(data) == QUIET
    assert "not tracked for reweave" in capsys.readouterr().err


def test_a_state_file_that_cannot_be_read_does_not_stop_the_ingest(
    one: Path, monkeypatch, capsys: pytest.CaptureFixture[str]
):
    state = one / rw.APPLIED_REL
    state.parent.mkdir(parents=True)
    state.write_text("{}\n")
    real = Path.read_bytes

    def refused(self):
        if self.name == state.name:
            raise PermissionError(13, "Permission denied", str(self))
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", refused)
    code, data = ingest(one, monkeypatch)
    assert code == 0 and data["verdict"] == "converged" and said(data) == QUIET
    assert "not tracked for reweave" in capsys.readouterr().err
    assert state.read_text() == "{}\n" and not rw.has_baseline(one)


@pytest.mark.parametrize("earlier", [None, '{"history": []}\n'])
@pytest.mark.parametrize("refused", [("commit",), ("add", "commit")])  # staged, or untracked
def test_a_baseline_that_cannot_be_committed_is_taken_back(
    one: Path,
    monkeypatch,
    capsys: pytest.CaptureFixture[str],
    refused: tuple[str, ...],
    earlier: str | None,
):
    """Left uncommitted, its files would read as the writer's own writes outside the pages it
    was given, and every source of the run would be held for them - even where the owner's git
    is told not to show untracked files. State without a lens (``earlier``) is no baseline: it
    is put back as it was."""
    git(one, "config", "status.showUntrackedFiles", "no")
    state = one / rw.APPLIED_REL
    if earlier:
        state.parent.mkdir(parents=True)
        state.write_text(earlier)
        git(one, "add", "-A")
        git(one, "commit", "-qm", "state without a lens")
    real = cli.git

    def locked(corpus, *args):
        if args[0] in refused and rw.LENS_APPLIED_REL in args:
            return subprocess.CompletedProcess(args, 128, "", "fatal: index.lock exists")
        return real(corpus, *args)

    monkeypatch.setattr(cli, "git", locked)
    code, data = ingest(one, monkeypatch)
    assert code == 0 and data["verdict"] == "converged" and said(data) == QUIET
    assert not rw.has_baseline(one) and state.exists() is bool(earlier)
    assert not earlier or state.read_text() == earlier
    assert not git(one, "status", "--porcelain", "--untracked-files=all").strip()
    assert "not tracked for reweave" in capsys.readouterr().err
    monkeypatch.setattr(cli, "git", real)
    drop(one, 1)
    assert said(ingest(one, monkeypatch)[1]) == STARTED  # the next ingest tries again


def test_a_malformed_state_file_does_not_stop_the_ingest(built: Path, monkeypatch):
    (built / rw.APPLIED_REL).write_text('{"corrections": ["not", "a", "map"]}')
    correct(built, "a.md")
    drop(built, 1)
    code, data = ingest(built, monkeypatch)
    assert code == 0 and said(data) == (False, True, ["new correction: a.md"])


def test_a_run_killed_between_the_two_files_leaves_no_half_baseline(one: Path, monkeypatch):
    """lens.applied.md is what makes a baseline, so it is written last: without applied.json
    beside it every correction would look new for good, since ingest never changes a
    baseline that exists."""
    correct(one, "a.md")
    real, written = rw.atomic_write_text, []

    def killed_at_the_second(path, *a, **kw):
        if written:
            raise KeyboardInterrupt
        written.append(Path(path).name)
        return real(path, *a, **kw)

    monkeypatch.setattr(rw, "atomic_write_text", killed_at_the_second)
    with pytest.raises(KeyboardInterrupt):
        ingest(one, monkeypatch)
    assert written == ["applied.json"] and not rw.has_baseline(one)
    monkeypatch.setattr(rw, "atomic_write_text", real)
    assert said(ingest(one, monkeypatch)[1]) == STARTED
    drop(one, 1)
    assert said(ingest(one, monkeypatch)[1]) == QUIET


# ---------------------------------------------------------------- the package, and reweave


def test_the_baseline_travels_and_still_flags_on_the_other_side(
    built: Path, tmp_path: Path, monkeypatch
):
    there = tmp_path / "elsewhere" / "c"
    there.parent.mkdir()
    _pack(built, there)
    assert not (there / ".git").exists() and baseline(there) == baseline(built)
    drop(there, 1)
    assert said(ingest(there, monkeypatch)[1]) == QUIET
    edit_lens(there)
    drop(there, 2)
    assert said(ingest(there, monkeypatch)[1]) == (False, True, [LENS_REASON])
    assert baseline(there) == baseline(built)


def test_a_package_without_the_baseline_starts_over(built: Path, tmp_path: Path, monkeypatch):
    """What a caller that drops .wiki/reweave/ sees: every job starts tracking, and an edit
    between two jobs is never flagged."""
    there = tmp_path / "elsewhere" / "c"
    there.parent.mkdir()
    _pack(built, there)
    shutil.rmtree(there / rw.STATE_DIR)
    lens = edit_lens(there)
    drop(there, 1)
    assert said(ingest(there, monkeypatch)[1]) == STARTED
    assert rw.applied_lens(there) == lens


def reweave(w: Path, *args: str) -> tuple[int, dict]:
    r = ww("reweave", "--wiki", str(w), *args, env=fake_engine(w.parent))
    return r.returncode, json.loads((w / rw.LAST_REL).read_text())


def test_ingest_edit_flag_dry_run_apply(tmp_path: Path, monkeypatch):
    """The whole flow, with no --mark-applied in it: an ingest starts tracking, the lens
    changes, each ingest flags it (a pending plan is left alone), and the applied plan ends it."""
    w = make_wiki(tmp_path)
    code, data = reweave(w)
    assert (
        code == 2 and "wiki-weaver ingest" in data["reason"] and "--mark-applied" in data["reason"]
    )
    assert said(ingest(w, monkeypatch, engine=idle)[1]) == STARTED
    assert rw.applied_lens(w) == LENS
    (w / "lens.md").write_text(LENS_NEW)
    assert said(ingest(w, monkeypatch, engine=idle)[1]) == (False, True, [LENS_REASON])
    assert reweave(w, "--dry-run")[0] == 0
    plan = (w / rw.PLAN_REL).read_bytes()
    assert said(ingest(w, monkeypatch, engine=idle)[1]) == (False, True, [LENS_REASON])
    assert (w / rw.PLAN_REL).read_bytes() == plan
    code, data = reweave(w)
    assert code == 0 and data["outcome"] == "applied" and data["baseline_advanced"] is True
    # the note the plan left in lens/corrections/ is part of the baseline: it is no reason
    assert data["history_notes"] and rw.applied_lens(w) == LENS_NEW
    assert said(ingest(w, monkeypatch, engine=idle)[1]) == QUIET


def test_a_change_from_before_tracking_is_taken_as_applied_and_can_still_be_planned(
    tmp_path: Path, monkeypatch
):
    """An existing wiki whose lens and corrections changed before its first tracked ingest:
    nothing can tell, so they are the baseline. docs/REWEAVE.md names the way to plan each."""
    w = make_wiki(tmp_path)
    old = tmp_path / "old-lens.md"
    old.write_text(LENS)
    (w / "lens.md").write_text(LENS_NEW)
    correct(w, "a.md")
    assert said(ingest(w, monkeypatch, engine=idle)[1]) == STARTED
    assert said(ingest(w, monkeypatch, engine=idle)[1]) == QUIET
    assert reweave(w, "--dry-run")[0] == 3  # nothing to do
    correct(w, "a.md", "say less, and say it once")
    want = (False, True, ["changed correction: a.md"])
    assert said(ingest(w, monkeypatch, engine=idle)[1]) == want
    code, data = reweave(w, "--previous-lens", str(old), "--dry-run")
    assert code == 0 and [t["key"] for t in data["trigger"]] == ["lens.md", "a.md"]


def test_starting_to_track_keeps_a_pending_plan(tmp_path: Path, monkeypatch):
    """`--previous-lens` plans without a baseline. The ingest that then records one leaves
    that plan as it was reviewed, and it still applies."""
    w = make_wiki(tmp_path)
    old = tmp_path / "old-lens.md"
    old.write_text(LENS)
    (w / "lens.md").write_text(LENS_NEW)
    assert reweave(w, "--previous-lens", str(old), "--dry-run")[0] == 0
    plan = (w / rw.PLAN_REL).read_bytes()
    assert not rw.has_baseline(w)
    drop(w, 1)
    assert said(ingest(w, monkeypatch, engine=idle)[1]) == STARTED
    assert (w / rw.PLAN_REL).read_bytes() == plan
    assert not git(w, "status", "--porcelain").strip()
    code, data = reweave(w)
    assert code == 0 and data["pages_created"] == ["pia-lund.md"], data
    assert rw.applied_lens(w) == LENS_NEW

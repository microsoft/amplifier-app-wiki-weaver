"""wiki-weaver CLI: a dispatcher.

Verbs that need a model (init --purpose / interview, ingest, reweave, dream, ask) launch
``dot-runner run pipeline/<graph>.dot``. Everything else is plain Python.
This module never calls a model.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from . import __version__, lists, pidlock
from . import checks as ck
from . import result as rs
from .dashboard import build_dashboard
from .ledger import eligible
from .lens import describe, parse_page_types
from .lib import (
    ATOMIC_TEMP_EXCLUDE,
    GIT_ID,
    atomic_copy,
    contained_file,
    corrections_dir,
    feedback_log,
    lens_path,
    page_files,
    wiki_failed,
    wiki_inbox,
    wiki_ledger,
    wiki_runs,
    wiki_sources,
    wiki_work,
)
from .rollover import ConservationError, history_without_keep, page_types, roll_wiki
from .steps import git_fatal, jlines
from .version import resolve_version

PKG = Path(__file__).resolve().parent
CORPUS_IGNORES = (
    "_inbox/",
    ".wiki/work/",
    ".wiki/runs/",
    ".wiki/ask/",
    ".wiki/init/",
    ".wiki/ingest.lock",
    ".wiki/last-run.json",
    ".wiki/last-reweave.json",
    ".wiki/last-dream.json",
    ".DS_Store",
)


def pipeline_dir() -> Path:
    for cand in (PKG / "pipeline", PKG.parent / "pipeline"):
        if (cand / "ingest.dot").is_file():
            return cand
    raise SystemExit("wiki-weaver: pipeline/*.dot not found (broken install)")


def stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def new_run_dir(parent: Path, kind: str) -> tuple[str, Path]:
    """Create ``<parent>/<kind>-<UTC time to the microsecond>`` and return (run id, dir).

    Two runs started in the same second used to collide on one directory: the second
    crashed before writing result.json, and a reader of the newest result.json got the
    first run's. The microsecond suffix keeps names unique and in start order; a name
    already taken (a frozen or coarse clock) is retried with a counter."""
    parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC)
    base = f"{kind}-{now:%Y%m%dT%H%M%S}.{now:%f}Z"
    for n in range(1000):
        run_id = base if n == 0 else f"{base}-{n}"
        try:
            (parent / run_id).mkdir()
        except FileExistsError:
            continue
        return run_id, parent / run_id
    raise FileExistsError(f"no free run directory under {parent} for {base}")


def die(msg: str, code: int = 1) -> None:
    print(f"wiki-weaver: {msg}", file=sys.stderr)
    raise SystemExit(code)


def run_graph(
    graph: str,
    corpus: Path,
    params: dict[str, str],
    logs_root: Path,
    human_gate: str = "fail",
    log_file: Path | None = None,
    own_group: bool = False,
) -> int:
    """Launch one graph on the dot-runner engine with the corpus as cwd. With ``own_group``
    the engine runs in a process group of its own; if this process is interrupted, that
    whole group (the engine, its steps and model sessions) is stopped before the exception
    goes on, so nothing writes to the corpus while the caller recovers it."""
    exe = shutil.which("dot-runner")
    if not exe:
        die("dot-runner not found on PATH (run `wiki-weaver doctor`)")
    cmd = [exe, "run", str(pipeline_dir() / f"{graph}.dot"), "--cwd", "."]
    cmd += ["--logs-root", str(logs_root), "--on-human-gate", human_gate]
    for k, v in {"py": sys.executable, **params}.items():
        cmd += ["--param", f"{k}={v}"]
    logs_root.parent.mkdir(parents=True, exist_ok=True)
    log_file = log_file or logs_root.parent / f"{graph}.engine.log"
    if human_gate == "console":
        return subprocess.run(cmd, cwd=corpus, check=False).returncode
    with log_file.open("a") as fh:
        if not own_group:
            return subprocess.run(
                cmd,
                cwd=corpus,
                stdout=fh,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                check=False,
            ).returncode
        proc = subprocess.Popen(
            cmd,
            cwd=corpus,
            stdout=fh,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            return proc.wait()
        except BaseException:
            with contextlib.suppress(ValueError):  # a second signal must not cut this short
                signal.signal(signal.SIGTERM, signal.SIG_IGN)
                signal.signal(signal.SIGINT, signal.SIG_IGN)
            stop_group(proc)
            raise


def stop_group(proc: subprocess.Popen, grace: float = 5.0) -> None:
    """End ``proc`` and every process in its group (it leads one: start_new_session):
    SIGTERM, then SIGKILL after ``grace`` seconds; return once none is left, or after the
    SIGKILL's wait. Git and Python steps clean up on SIGTERM (no stale index.lock)."""
    for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 5.0)):
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            proc.poll()
            return
        deadline = time.time() + wait
        while time.time() < deadline:
            proc.poll()  # reap the leader, or the group never empties
            try:
                os.killpg(proc.pid, 0)
            except (ProcessLookupError, PermissionError):
                return
            time.sleep(0.1)


def git(corpus: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *GIT_ID, *args], cwd=corpus, capture_output=True, text=True, check=False
    )


def trust_corpus(corpus: Path) -> None:
    """Trust the corpus for git in this process and every git child it starts, whoever owns
    the directory. In Resolve a corpus packed by a non-root user arrives owned by that uid
    while the worker runs as root; git then refuses every command ("detected dubious
    ownership"). The trust is ``safe.directory=<corpus>`` passed through git's environment
    config (GIT_CONFIG_COUNT / GIT_CONFIG_KEY_n / GIT_CONFIG_VALUE_n), which git honours as
    command-line scope: nothing is written to ~/.gitconfig. Idempotent; appends to any
    entries already in the environment."""
    path = str(corpus.resolve())
    env = os.environ
    try:
        n = int(env.get("GIT_CONFIG_COUNT", "0"))
    except ValueError:
        n = 0
    for i in range(n):
        if env.get(f"GIT_CONFIG_KEY_{i}", "").lower() == "safe.directory" and env.get(
            f"GIT_CONFIG_VALUE_{i}"
        ) in (path, "*"):
            return
    env[f"GIT_CONFIG_KEY_{n}"] = "safe.directory"
    env[f"GIT_CONFIG_VALUE_{n}"] = path
    env["GIT_CONFIG_COUNT"] = str(n + 1)


def scaffold(corpus: Path) -> None:
    """Create the layout. Idempotent: never overwrites anything that exists."""
    for d in (
        wiki_inbox(corpus),
        wiki_sources(corpus),
        wiki_failed(corpus),
        wiki_runs(corpus),
        corpus / "lens" / "corrections",
        corpus / "feedback",
    ):
        d.mkdir(parents=True, exist_ok=True)
    # No .gitkeep placeholders: RepoWeaver lists .wiki/failed/ as held sources with no
    # dotfile filter. Remove any an older init left; the folders are recreated every run.
    for d in (wiki_sources(corpus), wiki_failed(corpus), corpus / "lens" / "corrections"):
        (d / ".gitkeep").unlink(missing_ok=True)
    feedback_log(corpus).touch()
    reading = corpus / "READING.md"
    if not reading.exists():
        atomic_copy(PKG / "data" / "READING.md", reading)
    gi = corpus / ".gitignore"
    have = gi.read_text().splitlines() if gi.exists() else []
    missing = [line for line in CORPUS_IGNORES if line not in have]
    if missing:
        with gi.open("a") as f:
            if have and have[-1].strip():
                f.write("\n")
            f.write("\n".join(missing) + "\n")
    if not (corpus / ".git").exists():
        # No history: scratch a dead run left behind has nothing to recover against
        # (Resolve's archive never carries .git). With .git present, recover() decides.
        work = wiki_work(corpus)
        if work.is_dir() and any(work.iterdir()):
            shutil.rmtree(work)
            print(
                "wiki-weaver: cleared .wiki/work/ - scratch with no git history to recover against",
                file=sys.stderr,
            )
        git(corpus, "init", "-q")
    commit_pending(corpus, "chore: scaffold wiki")


def recover(corpus: Path) -> tuple[bool, str]:
    """Undo whatever a dead run left half-done (wiki_weaver.steps recover), before any
    scaffold or snapshot commit can stage it. Returns (ok, message)."""
    if not (corpus / ".git").exists():
        return True, ""
    trust_corpus(corpus)
    r = subprocess.run(
        [sys.executable, "-m", "wiki_weaver.steps", "recover"],
        cwd=corpus,
        capture_output=True,
        text=True,
        check=False,
    )
    if r.returncode != 0:
        tail = git_fatal(r.stderr) or (r.stderr.strip().splitlines() or ["no output"])[-1]
        return False, f"recover failed (exit {r.returncode}): {tail}"
    return True, r.stderr.strip() if r.stdout.strip().endswith("recovered") else ""


def commit_pending(corpus: Path, message: str) -> None:
    """Snapshot the owner's pending work. Stages explicitly and never .wiki/work/."""
    if git(corpus, "status", "--porcelain").stdout.strip():
        git(corpus, "add", "-A", "--", ".", ":(exclude).wiki/work", ATOMIC_TEMP_EXCLUDE)
        if git(corpus, "diff", "--cached", "--name-only").stdout.strip():
            git(corpus, "commit", "-q", "-m", message)


# ---------------------------------------------------------------- verbs


def cmd_init(a: argparse.Namespace) -> int:
    corpus = Path(a.wiki_dir).expanduser().resolve()
    corpus.mkdir(parents=True, exist_ok=True)
    trust_corpus(corpus)
    lock = pidlock.lock_path(corpus)
    if not pidlock.acquire(lock):
        print(
            f"wiki-weaver: another run holds {corpus} (PID {pidlock.holder(lock)}); skipping",
            file=sys.stderr,
        )
        return rs.EXIT_LOCKED
    try:
        return _init_locked(corpus, a)
    finally:
        pidlock.release(lock)


def _init_locked(corpus: Path, a: argparse.Namespace) -> int:
    ok, msg = recover(corpus)
    if not ok:
        print(f"wiki-weaver: {msg}; not initializing", file=sys.stderr)
        return rs.EXIT_ERRORED
    if msg:
        print(f"wiki-weaver: {msg}", file=sys.stderr)
    scaffold(corpus)
    if lens_path(corpus).exists():
        print(f"wiki-weaver: {corpus} already initialized; lens.md kept as is")
        return 0
    if a.plain:
        mode = "plain"
    elif a.purpose:
        mode = "purpose"
        p = corpus / ".wiki" / "init" / "purpose.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(a.purpose.strip() + "\n")
    else:
        mode = "interview" if sys.stdin.isatty() else "plain"
    run_dir = wiki_runs(corpus) / f"init-{stamp()}"
    gate = "console" if mode == "interview" else "fail"
    rc = run_graph("init", corpus, {"mode": mode}, run_dir / "engine", human_gate=gate)
    if rc != 0 or not lens_path(corpus).exists():
        die(f"init failed (engine exit {rc}); logs in {run_dir}")
    commit_pending(corpus, "init: lens.md")
    print(f"wiki-weaver: initialized {corpus} (lens: {mode})")
    return 0


def _trace(logs_root: Path) -> list[dict]:
    rows: list[dict] = []
    for tr in sorted(logs_root.rglob("trace.jsonl")):
        rows += jlines(tr)
    return rows


def _engine_git_fatal(engine_dir: Path, trace: list[dict]) -> str | None:
    """The first git ``fatal:`` line from the batch's failed nodes, in trace order: the
    engine records a tool node's stderr in <node>/status.json failure_reason and output.txt,
    which never leave the container in Resolve."""
    for t in trace:
        if t.get("status") == "success" or not t.get("node_id"):
            continue
        d = engine_dir / str(t["node_id"])
        texts = []
        try:
            st = json.loads((d / "status.json").read_text())
            texts.append(str((st or {}).get("failure_reason") or ""))
        except (OSError, ValueError, AttributeError):
            pass
        try:
            texts.append((d / "output.txt").read_text(errors="replace"))
        except OSError:
            pass
        for text in texts:
            line = git_fatal(text)
            if line:
                return line
    return None


def _preflight(corpus: Path) -> list[str]:
    problems = []
    if not lens_path(corpus).exists():
        problems.append(f"{corpus} has no lens.md; run `wiki-weaver init {corpus}` first")
    if not shutil.which("dot-runner"):
        problems.append("dot-runner not found on PATH")
    if not shutil.which("git"):
        problems.append("git not found on PATH")
    if not os.environ.get("ANTHROPIC_API_KEY"):
        problems.append("ANTHROPIC_API_KEY is not set")
    return problems


BATCH = 40  # sources per engine run; the engine caps steps at 50 x node count per run


def _lists_pending(corpus: Path) -> int | None:
    """`lists.pending_count`, for result.json; None (and why, on stderr) when the list
    state cannot be read - the run record is written regardless."""
    try:
        return lists.pending_count(corpus)
    except (OSError, ValueError, TypeError) as e:
        print(f"wiki-weaver: lists_pending not counted: {e}", file=sys.stderr)
        return None


def _lens_changes(corpus: Path) -> list[str]:
    """`reweave.changed_since_baseline`, for result.json, and on stderr for whoever runs the
    ingest: no model, nothing written. [] (and why, on stderr) when the lens or its baseline
    cannot be read."""
    from .reweave import changed_since_baseline

    try:
        reasons = changed_since_baseline(corpus)
    except (OSError, ValueError, TypeError) as e:
        print(f"wiki-weaver: the lens was not compared with its baseline: {e}", file=sys.stderr)
        return []
    if reasons:
        print(
            f"wiki-weaver: a reweave is suggested ({'; '.join(reasons)}): "
            "`wiki-weaver reweave --dry-run` plans it",
            file=sys.stderr,
        )
    return reasons


def _start_lens_tracking(corpus: Path, run_id: str) -> bool:
    """Give a wiki that has no reweave baseline one: the lens and standing corrections as they
    are now, in a commit of its own, a pending plan left as it is. True when this run recorded
    it; a baseline that exists is never changed.

    It cannot cost an ingest. What is not written or not committed is put back as it was, with
    why on stderr, and the next ingest tries again: left uncommitted, these files would read as
    the writer's own, outside the pages it was given, and every source would be held."""
    from . import reweave as rw

    paths = [rw.APPLIED_REL, rw.LENS_APPLIED_REL]
    was: dict[str, bytes | None] = {}
    try:
        if rw.has_baseline(corpus):
            return False
        was = {p: (corpus / p).read_bytes() if (corpus / p).is_file() else None for p in paths}
        rw.mark_applied(corpus, run_id, how="ingest-start", keep_plan=True)
        _commit_paths(corpus, paths, "chore: start tracking the lens for reweave")
        # as the scope check looks (steps.changed_paths), whatever git config says
        left = git(corpus, "status", "--porcelain", "--untracked-files=all", "--", *paths)
        why = "git did not commit it" if left.returncode or left.stdout.strip() else ""
    except (OSError, ValueError, TypeError, AttributeError) as e:
        why = f"{type(e).__name__}: {e}"
    if not why:
        print(
            "wiki-weaver: now tracking lens.md and lens/corrections/ for reweave", file=sys.stderr
        )
        return True
    for p, old in was.items():
        with contextlib.suppress(OSError):
            if old is None:
                (corpus / p).unlink(missing_ok=True)
            else:
                (corpus / p).write_bytes(old)
    git(corpus, "reset", "-q", "--", *paths)
    print(f"wiki-weaver: the lens is not tracked for reweave yet: {why}", file=sys.stderr)
    return False


def cmd_ingest(a: argparse.Namespace) -> int:
    corpus = Path(a.wiki).expanduser().resolve()
    if not corpus.is_dir():
        print(f"wiki-weaver: wiki dir not found: {corpus}", file=sys.stderr)
        return rs.EXIT_ERRORED
    trust_corpus(corpus)
    lock = pidlock.lock_path(corpus)
    if not pidlock.acquire(lock):
        print(
            f"wiki-weaver: another ingest holds {corpus} (PID {pidlock.holder(lock)}); skipping",
            file=sys.stderr,
        )
        return rs.EXIT_LOCKED
    prev = signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(SystemExit(1)))
    try:
        return _ingest_locked(corpus, a)
    finally:
        signal.signal(signal.SIGTERM, prev)
        pidlock.release(lock)


def _ingest_locked(corpus: Path, a: argparse.Namespace) -> int:
    started, t0 = datetime.now(UTC), time.time()
    run_id, run_dir = "", None
    rows: list[dict] = []
    errored: list[dict] = []
    trace: list[dict] = []
    before_pages = {p.name for p in page_files(corpus)}
    batches = 0
    lens_view: list[dict] = []
    # the lens against reweave's baseline, as this run found it; callers do not gate on it
    tracking: dict = {
        "lens_tracking_started": False,
        "reweave_suggested": False,
        "reweave_reasons": [],
    }

    def snapshot(status: str) -> dict:
        per_node = {
            n: sum(1 for t in trace if t.get("node_id") == n)
            for n in ("brief", "lists", "write", "index")
        }
        conv = [r for r in rows if r.get("converged")]
        touched = {p for r in conv for p in r.get("pages_touched", [])}
        data = rs.build(
            run_id=run_id,
            status=status,
            rows=rows,
            errored=errored,
            extra={
                "started": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "finished": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
                if status == "final"
                else None,
                "wall_seconds": round(time.time() - t0, 1),
                "pages_written": len(touched),
                "pages_created": len({p for p in touched if p not in before_pages}),
                "model_calls": sum(per_node.values()),
                "model_calls_by_node": per_node,
                "lens_page_types": lens_view,
                "writer_chars_max": max(
                    (c for r in rows for c in r.get("writer_chars_per_call") or []), default=0
                ),
                # the rollover step: volumes it created, and pages still over their budget
                # (the pages it refused, with why, are row-driven: result.build adds them)
                "rollovers": sum(len(r.get("rolled_over") or []) for r in rows),
                "over_budget_pages": sorted({p for r in rows for p in r.get("over_budget") or []}),
                # history files the list step has still to read, over the whole wiki
                "lists_pending": _lists_pending(corpus),
                **tracking,
                "batches": batches,
                "max_cycles": a.max_cycles,
                "limit": a.limit,
                "source": a.source,
                "wiki_weaver_version": resolve_version(__version__),
            },
        )
        if run_dir is not None:
            rs.write(run_dir / "result.json", data)
            if status == "final":
                # .wiki/runs/ never leaves Resolve; this copy does (corpus-package clause 10)
                rs.write(corpus / ".wiki" / "last-run.json", data)
        return data

    try:
        run_id, run_dir = new_run_dir(wiki_runs(corpus), "ingest")
        problems = _preflight(corpus)
        if problems:
            errored += [{"kind": "preflight", "reason": f"preflight: {p}"} for p in problems]
            for p in problems:
                print(f"wiki-weaver: {p}", file=sys.stderr)
            return rs.EXIT_FOR_VERDICT[snapshot("final")["verdict"]]
        # A run that died mid-source leaves that writer's edits uncommitted; undo them
        # before the snapshot below would commit them as if they were the owner's.
        ok, msg = recover(corpus)
        if not ok:
            errored.append({"kind": "recovery", "reason": msg})
            print(f"wiki-weaver: {msg}; not starting", file=sys.stderr)
            return rs.EXIT_FOR_VERDICT[snapshot("final")["verdict"]]
        if msg:
            print(f"wiki-weaver: {msg}", file=sys.stderr)
        scaffold(corpus)
        commit_pending(corpus, "chore: snapshot before ingest")
        reasons = _lens_changes(corpus)
        tracking.update(reweave_suggested=bool(reasons), reweave_reasons=reasons)
        lens_file = contained_file(corpus, "lens.md")
        lens_view[:] = describe(parse_page_types(lens_file.read_text())) if lens_file else []
        print("wiki-weaver: lens page types as parsed:", file=sys.stderr)
        for t in lens_view or [{"type": "(none)", "rule": "-", "current_state": "-"}]:
            print(
                f"  {t['type']}: {t['rule']}; Current state {t['current_state']}"
                + (f"; keep: {', '.join(t['kept'])}" if t.get("kept") else ""),
                file=sys.stderr,
            )
        only = Path(a.source).name if a.source else None
        if only:
            if not ((wiki_inbox(corpus) / only).exists() or (wiki_failed(corpus) / only).exists()):
                errored.append(
                    {"kind": "usage", "reason": f"--source {only}: not in _inbox/ or .wiki/failed/"}
                )
                print(f"wiki-weaver: --source {only} not found", file=sys.stderr)
                return rs.EXIT_FOR_VERDICT[snapshot("final")["verdict"]]
        elif not eligible(corpus):
            # decided once, before any batching
            if page_files(corpus):  # with no page yet, nothing was built under this lens
                tracking["lens_tracking_started"] = _start_lens_tracking(corpus, run_id)
            print("wiki-weaver: nothing to do (no new sources in _inbox/)")
            snapshot("final")
            return rs.EXIT_EMPTY
        # past every refusal, and committed before the engine starts
        tracking["lens_tracking_started"] = _start_lens_tracking(corpus, run_id)
        snapshot("in_progress")
        remaining = a.limit
        while True:
            batches += 1
            cap = BATCH if remaining is None else min(BATCH, remaining)
            assert run_dir is not None
            bdir = run_dir / f"batch-{batches:02d}"
            bdir.mkdir()
            params = {"run_dir": str(bdir), "cap": str(cap), "only": only or "-"}
            rc = run_graph("ingest", corpus, params, bdir / "engine", log_file=bdir / "engine.log")
            brows = jlines(bdir / "changes.jsonl")
            rows += brows
            btrace = _trace(bdir / "engine")
            trace += btrace
            fatal = (
                _engine_git_fatal(bdir / "engine", btrace)
                if rc != 0 or any(t.get("status") != "success" for t in btrace)
                else None
            )
            cause = f": {fatal}" if fatal else ""
            if rc != 0:
                errored.append(
                    {
                        "kind": "engine",
                        "reason": f"engine run failed in batch {batches} (exit {rc}){cause}; see {bdir}/engine.log",
                    }
                )
            if any(t.get("node_id") == "index" and t.get("status") != "success" for t in btrace):
                errored.append(
                    {
                        "kind": "engine",
                        "reason": f"index step failed in batch {batches}{cause}; pages were committed, index.md/log.md may be stale",
                    }
                )
            attempted = sum(1 for r in brows if r.get("status") != "skipped")
            if remaining is not None:
                remaining -= attempted
            snapshot("in_progress")
            if rc != 0 or only or attempted < cap or (remaining is not None and remaining <= 0):
                break
        data = snapshot("final")
        print(
            json.dumps(
                {k: data[k] for k in ("run_id", "verdict", "counts", "model_calls", "wall_seconds")}
            )
        )
        return rs.EXIT_FOR_VERDICT[data["verdict"]]
    except BaseException as exc:
        errored.append(
            {"kind": "interrupted", "reason": f"ingest interrupted: {type(exc).__name__}: {exc}"}
        )
        snapshot("final")
        if isinstance(exc, Exception):
            print(f"wiki-weaver: {exc}", file=sys.stderr)
            return rs.EXIT_ERRORED
        raise


class Terminated(SystemExit):
    """SIGTERM, raised in the main thread while a reweave or a dream runs: the run stops its
    engine, recovers the item in flight and writes its final result before it exits 1."""


def _terminate(*_) -> None:
    raise Terminated(1)


def _run_locked(corpus: Path, run: Callable[[], int]) -> int:
    """``run`` under the ingest lock, SIGTERM raised as Terminated meanwhile."""
    trust_corpus(corpus)
    lock = pidlock.lock_path(corpus)
    if not pidlock.acquire(lock):
        print(
            f"wiki-weaver: another run holds {corpus} (PID {pidlock.holder(lock)}); skipping",
            file=sys.stderr,
        )
        return rs.EXIT_LOCKED
    prev_term = signal.signal(signal.SIGTERM, _terminate)
    prev_int = signal.getsignal(signal.SIGINT)
    try:
        return run()
    finally:
        signal.signal(signal.SIGTERM, prev_term)
        signal.signal(signal.SIGINT, prev_int)
        pidlock.release(lock)


def _reweave_usage(a: argparse.Namespace) -> str | None:
    """The flag combinations reweave refuses before it touches the wiki."""
    if a.mark_applied and (a.dry_run or a.replan or a.previous_lens or a.sources or a.yes):
        return "--mark-applied takes no other reweave flag"
    if a.dry_run and a.yes:
        return "--dry-run plans for review and --yes plans and applies in one run: pass one"
    if a.replan and not (a.dry_run or a.yes):
        return (
            "--replan discards the pending plan and plans again: pass --dry-run to plan for "
            "review, or --yes to plan and apply in one run"
        )
    return None


def cmd_reweave(a: argparse.Namespace) -> int:
    """Bring an existing wiki in line with its lens and its standing corrections, under the
    ingest lock (wiki_weaver.reweave, pipeline/reweave.dot)."""
    corpus = Path(a.wiki).expanduser().resolve()
    if not corpus.is_dir():
        print(f"wiki-weaver: wiki dir not found: {corpus}", file=sys.stderr)
        return rs.EXIT_ERRORED
    usage = _reweave_usage(a)
    if usage:
        print(f"wiki-weaver: {usage}", file=sys.stderr)
        return rs.EXIT_USAGE
    if a.previous_lens and not Path(a.previous_lens).expanduser().is_file():
        print(f"wiki-weaver: --previous-lens {a.previous_lens}: not a file", file=sys.stderr)
        return rs.EXIT_USAGE
    return _run_locked(corpus, lambda: _reweave_locked(corpus, a))


# reweave's verdicts and exit codes. Beyond ingest's: a dry run that wrote a plan, a baseline
# marked by hand, a plan completed with no item left to run (each a success, 0). `partial` is
# EXIT_PARTIAL, not ingest's 0: some items applied, others failed or are left, the baseline
# holds. `blocked` (EXIT_BLOCKED) is the lint gate's hold. 0 always means the plan is applied
# and recorded (or planned, or marked).
REWEAVE_EXIT = {
    **rs.EXIT_FOR_VERDICT,
    "partial": rs.EXIT_PARTIAL,
    "planned": 0,
    "marked": 0,
    "recorded": 0,
}
# one plain word per verdict, for a caller that needs only what happened
REWEAVE_OUTCOME = {
    "converged": "applied",
    "recorded": "applied",
    "partial": "partial",
    "failed": "failed",
    "blocked": "blocked",
    "errored": "errored",
    "empty": "nothing to do",
    "planned": "planned",
    "marked": "marked",
}


def reweave_verdict(rows: list[dict], errored: list[dict], rec: dict, mode, dry_run: bool) -> str:
    """A reweave run's verdict, from its item rows, its errors, its record (record.json:
    whether the baseline advanced) and what rw_begin decided (`mode`): `errored`; `empty`
    (nothing to do); `planned` (a dry run); `blocked` when new lint errors since the plan
    was made hold the baseline; `converged` or `recorded` when the plan is complete and
    recorded (items run now, or none); else `partial` (items applied, others failed or
    left) or `failed` (items ran, none applied)."""
    if errored:
        return "errored"
    if mode == "nothing":
        return "empty"
    if dry_run and mode in ("plan", "planned"):
        return "planned"
    if rec.get("lint_new"):
        return "blocked"
    if rec.get("baseline_advanced"):
        return "converged" if rows else "recorded"
    if any(r.get("status") == "converged" for r in rows):
        return "partial"
    if any(r.get("status") == "failed" for r in rows):
        return "failed"
    return "partial"


def _lint_blocked(rec: dict) -> list[dict]:
    """The lint gate's hold, from record.json, as result.json's one `blocked[]` entry: new
    lint errors since the plan was made keep the baseline where it was until they are fixed
    (exit 4; a re-run compares against the same findings)."""
    if not rec.get("lint_new"):
        return []
    n = rec.get("lint_new_count") or len(rec["lint_new"])
    reason = (
        f"{n} new lint error(s) since the plan was made hold the baseline until they are "
        f"fixed: {rec['lint_new'][0]}"
    )
    return [{"kind": "lint", "reason": reason}]


def _reweave_reason(data: dict) -> str:
    """One sentence for result.json `reason`: why the run ended as it did."""
    from .reweave import _short

    v, items = data["verdict"], data.get("items") or {}
    if v == "errored":
        return data["errored"][0]["reason"] if data["errored"] else "the run errored"
    if v == "empty":
        return "nothing to do: the wiki is in line with its lens and standing corrections"
    if v == "marked":
        return "the current lens and standing corrections are recorded as applied; no page changed"
    if v == "planned":
        return (
            f"plan {data.get('plan_id')}: {items.get('items', 0)} item(s), "
            f"{items.get('dropped', 0)} dropped by plan check; nothing applied. Read "
            ".wiki/reweave/plan.md, then run `wiki-weaver reweave` to apply it"
        )
    if v in ("converged", "recorded"):
        return (
            f"plan {data.get('plan_id')} is applied and recorded: {items.get('applied', 0)} "
            f"item(s) applied, {items.get('skipped', 0)} skipped; the wiki is in line with "
            "lens.md and its standing corrections"
        )
    failed = "; ".join(f"{f['source']} ({_short(f['reason'], 160)})" for f in data["failed"][:5])
    if v == "blocked":
        held = data["blocked"][0]["reason"] if data.get("blocked") else "a gate holds the baseline"
        return (
            f"{items.get('applied', 0)} of {items.get('items', 0)} item(s) applied"
            + (f"; failed: {failed}" if failed else "")
            + f"; {held}. Fix them (`wiki-weaver lint` lists them), then run `wiki-weaver "
            "reweave` again"
        )
    if v == "failed":
        return f"no item applied, failed: {failed}. The baseline holds; run again to retry"
    parts = [f"{items.get('applied', 0)} of {items.get('items', 0)} item(s) applied"]
    if failed:
        parts.append(f"failed: {failed}")
    if items.get("pending"):
        parts.append(f"{items['pending']} pending")
    return (
        "; ".join(parts) + ". The baseline holds until every item is applied or skipped: run "
        "`wiki-weaver reweave` again to retry"
    )


def _reweave_warnings(data: dict, rows: list[dict], notes: list[str], more: list[str]) -> list[str]:
    """What a person should look at though the run did what it could: notes, a recovery, what
    each applied item reported rather than held (the plan and log name each one), and items no
    pass got to, with why the run ended before them."""
    from .reweave import MAX_PASSES

    out = [*notes, *more]
    for r in rows:
        if r.get("status") != "converged":
            continue
        sid = r.get("source")
        if r.get("edits_rejected"):
            out.append(f"{sid}: {r['edits_rejected']} replacement(s) skipped by the guards")
        if r.get("lines_undecided"):
            out.append(f"{sid}: {r['lines_undecided']} matching line(s) left with no decision")
        if r.get("months_not_cited"):
            months = ", ".join(str(m[0]) for m in r["months_not_cited"])
            out.append(f"{sid}: the new page cites nothing from {months}")
    pending = (data.get("items") or {}).get("pending")
    if pending and data["verdict"] in ("partial", "failed", "blocked"):
        out.append(
            f"{pending} item(s) left pending: "
            + (
                f"the run stopped at its limit of {MAX_PASSES} passes; run again"
                if data["passes"] >= MAX_PASSES
                else "the run stopped because its last pass applied none of the items it tried; "
                "fix what failed them, then run again"
            )
        )
    return out


def _left_for_another_pass(corpus: Path, rows: list[dict], new: list[dict], passes: int) -> int:
    """How many items a reweave goes on to in another pass over the same plan; 0 when it ends
    here. It ends when it has tried every item (``rows`` holds one row per item tried), when the
    pass that just ended applied none (``new``, its rows: whatever failed them all would most
    likely fail the next ones too), or after MAX_PASSES."""
    from . import reweave as rw

    plan = rw.plan_or_none(corpus)  # None once a completed plan is recorded
    if plan is None or passes >= rw.MAX_PASSES:
        return 0
    if not any(r.get("status") == "converged" for r in new):
        return 0
    return len(rw.items_left(plan, {r["source"] for r in rows}))


def _stop_reason(
    run_dir: Path, engine_dir: Path, trace: list[dict], rc: int, models: tuple[str, ...]
) -> str:
    """Why the engine stopped, from what its pass left (its logs in ``engine_dir``): the step's
    own reason (stop.json), else the last node that failed (the cause from its status.json when
    it is one of ``models``, the graph's model steps), else the engine's exit code."""
    from .reweave import jread
    from .reweave_steps import STOP, model_failure

    stop = jread(run_dir / STOP, None)
    if isinstance(stop, dict) and stop.get("reason"):
        return f"{stop.get('step')}: {stop['reason']}"
    failed = [
        str(t["node_id"])
        for t in trace
        if t.get("status") != "success" and t.get("node_id") not in (None, "start", "stop", "done")
    ]
    if failed:
        if failed[-1] in models:
            return model_failure(run_dir, failed[-1])[1]
        fatal = _engine_git_fatal(engine_dir, trace)
        return f"{failed[-1]} failed" + (f": {fatal}" if fatal else "")
    return f"the engine exited {rc}"


def _recover_after(corpus: Path, errored: list[dict], warnings: list[str]) -> None:
    """Return the item in flight to HEAD (its journal names its writes) before the run
    exits, whatever stopped it: the package that goes back carries no half-written item."""
    ok, msg = recover(corpus)
    if not ok:
        errored.append(
            {"kind": "recovery", "reason": f"{msg}; the item in flight may be left half-written"}
        )
    elif msg:
        warnings.append(f"recovered the item in flight: {msg}")


def _commit_paths(corpus: Path, paths: list[str], message: str) -> None:
    keep = [
        p
        for p in paths
        if (corpus / p).exists() or git(corpus, "cat-file", "-e", f"HEAD:{p}").returncode == 0
    ]
    if keep:
        git(corpus, "add", "-A", "--", *keep)
        if git(corpus, "diff", "--cached", "--name-only", "--", *keep).stdout.strip():
            git(corpus, "commit", "-q", "--only", "-m", message, "--", *keep)


def _reweave_locked(corpus: Path, a: argparse.Namespace) -> int:
    from . import reweave as rw

    started, t0 = datetime.now(UTC), time.time()
    run_id, run_dir = "", None
    errored: list[dict] = []
    notes: list[str] = []
    warnings: list[str] = []
    triggers: list[dict] = []
    state: dict = {"verdict": None, "mode": None, "touched": False, "passes": 0}

    def record(status: str) -> dict:
        rows = jlines(run_dir / "changes.jsonl") if run_dir else []
        trace = _trace(run_dir / "engine") if run_dir else []
        per_node = {
            n: sum(1 for t in trace if t.get("node_id") == n) for n in ("plan", "build", "edit")
        }
        rec = (rw.jread(run_dir / "record.json", {}) if run_dir else {}) or {}
        plan = rw.plan_or_none(corpus) or {}
        data = rs.build(
            run_id=run_id,
            status=status,
            rows=rows,
            errored=errored,
            blocked=_lint_blocked(rec),
            extra={
                "kind": "reweave",
                "started": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "finished": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
                if status == "final"
                else None,
                "wall_seconds": round(time.time() - t0, 1),
                "dry_run": a.dry_run,
                "yes": a.yes,
                "replan": a.replan,
                "with_sources": a.sources,
                "trigger": triggers,
                "plan_id": rec.get("plan_id") or plan.get("plan_id"),
                "items": rec.get("counts") or (rw.plan_counts(plan) if plan else {}),
                "passes": state["passes"],
                "pages_created": sorted(
                    {
                        p
                        for r in rows
                        if r.get("kind") == "create" and r.get("status") == "converged"
                        for p in r.get("pages_touched") or []
                    }
                ),
                "pages_edited": sorted(
                    {
                        p
                        for r in rows
                        if r.get("kind") == "edit" and r.get("status") == "converged"
                        for p in r.get("pages_touched") or []
                    }
                ),
                "history_notes": [r["history_note"] for r in rows if r.get("history_note")],
                "baseline_advanced": bool(rec.get("baseline_advanced")),
                "lint": {k: rec[k] for k in ("lint_before", "lint_after", "lint_new") if k in rec},
                "model_calls": sum(per_node.values()),
                "model_calls_by_node": per_node,
                "tokens": rw.usage(run_dir / "engine") if run_dir else {},
                "notes": notes,
                "wiki_weaver_version": resolve_version(__version__),
            },
        )
        if status != "final":
            return {**data, "verdict": None, "outcome": "in progress", "reason": "", "warnings": []}
        verdict = state["verdict"] or reweave_verdict(rows, errored, rec, state["mode"], a.dry_run)
        data["verdict"] = "errored" if errored else verdict
        data["outcome"] = REWEAVE_OUTCOME[data["verdict"]]
        data["reason"] = _reweave_reason(data)
        data["warnings"] = _reweave_warnings(data, rows, notes, warnings)
        return data

    def in_flight(run_dir: Path) -> None:
        """Save the record of a run whose engine is about to start, with what its earlier passes
        did. The copy that travels says so too: a package from a run killed outright (SIGKILL,
        so nothing recovered or recorded) carries this in_progress record, never the last
        finished run's `final` one."""
        data = record("in_progress")
        rs.write(run_dir / "result.json", data)
        rs.write(corpus / rw.LAST_REL, data)

    def done(code: int | None = None) -> int:
        data = record("final")
        code = REWEAVE_EXIT[data["verdict"]] if code is None else code
        data["exit_code"] = code
        if run_dir is not None:
            rs.write(run_dir / "result.json", data)
            rs.write(corpus / rw.LAST_REL, data)  # travels; .wiki/runs/ does not
        keys = ("run_id", "verdict", "outcome", "reason", "counts", "items", "model_calls")
        print(json.dumps({k: data.get(k) for k in (*keys, "wall_seconds")}))
        return code

    def refuse(reason: str) -> int:
        """A plan that cannot be applied, or an apply with no reviewed plan: exit 2, nothing
        changed."""
        errored.append({"kind": "usage", "reason": reason})
        print(f"wiki-weaver: {reason}", file=sys.stderr)
        return done(rs.EXIT_USAGE)

    try:
        run_id, run_dir = new_run_dir(wiki_runs(corpus), "reweave")
        no_corrections = not corrections_dir(corpus).is_dir()
        last = rw.jread(corpus / rw.LAST_REL, {})
        if isinstance(last, dict) and last.get("status") == "in_progress":
            dead = (
                f"the previous reweave ({last.get('run_id')}) did not finish: it was stopped "
                "before it could record an end. Without .git and .wiki/work/ from that run, what "
                "it was writing cannot be told apart from the owner's edits: check the pages its "
                "plan names"
            )
            warnings.append(dead)
            print(f"wiki-weaver: {dead}", file=sys.stderr)
        problems = _preflight(corpus)
        if a.mark_applied:  # no model: the engine and its key are not needed
            problems = [p for p in problems if "dot-runner" not in p and "API_KEY" not in p]
        if problems:
            errored += [{"kind": "preflight", "reason": f"preflight: {p}"} for p in problems]
            for p in problems:
                print(f"wiki-weaver: {p}", file=sys.stderr)
            return done()
        ok, msg = recover(corpus)
        if not ok:
            errored.append({"kind": "recovery", "reason": msg})
            print(f"wiki-weaver: {msg}; not starting", file=sys.stderr)
            return done()
        if msg:
            print(f"wiki-weaver: {msg}", file=sys.stderr)
            warnings.append(f"recovered what a run that died left: {msg}")
        # Every refusal is decided before the run touches the wiki: a refused run neither
        # scaffolds nor commits the owner's pending work (code review M9). Any other run does
        # both first, as before, so that recovery takes its own writes back to a HEAD that
        # holds that work.
        missing = rw.missing_index_pages(corpus)
        if missing:
            reason = (
                f"index.md links to {len(missing)} page(s) not in this wiki ({', '.join(missing[:5])}): "
                "reweave needs the whole wiki, not the pages one job carries"
            )
            errored.append({"kind": "preflight", "reason": reason})
            print(f"wiki-weaver: {reason}", file=sys.stderr)
            return done()
        prev_text = (
            Path(a.previous_lens).expanduser().read_text(encoding="utf-8")
            if a.previous_lens
            else None
        )
        plan, found, empty_wiki = None, [], False
        if not a.mark_applied:
            if not a.replan:  # --replan discards the pending plan, whatever it holds
                try:
                    plan = rw.load_plan(corpus)
                except rw.PlanError as e:
                    return refuse(rw.plan_error_message(e))
                stale = rw.stale_reasons(corpus, plan) if plan is not None else []
                if plan is not None and stale:
                    return refuse(rw.stale_message(plan, stale))
            if prev_text is None and plan is None and not rw.has_baseline(corpus):
                if page_files(corpus):
                    return refuse(
                        "no baseline: reweave does not know which lens this wiki was built under. "
                        "With that lens in place, run `wiki-weaver ingest` (it starts tracking the "
                        "lens, even with nothing to ingest) or `wiki-weaver reweave "
                        "--mark-applied`; then edit the lens and run again. Or pass "
                        "--previous-lens FILE"
                    )
                empty_wiki = True
            else:
                found = rw.detect_all(corpus, prev_text)
                triggers[:] = [t.brief() for t in found]
                if found and plan is None and not a.dry_run and not a.yes:
                    return refuse(rw.NO_REVIEWED_PLAN)
        scaffold(corpus)
        commit_pending(corpus, "chore: snapshot before reweave")
        state["touched"] = True
        if no_corrections:
            gone = sorted(rw.read_state(corpus).get("corrections") or {})
            note = "lens/corrections/ was missing from this wiki; it was created empty" + (
                f" ({len(gone)} correction(s) recorded as applied are not here: {', '.join(gone[:5])};"
                " removing a correction undoes nothing)"
                if gone
                else ""
            )
            notes.append(note)
            print(f"wiki-weaver: {note}", file=sys.stderr)
        plan_file = corpus / rw.PLAN_REL
        if a.replan and (plan_file.exists() or plan_file.is_symlink()):
            plan_file.unlink()
            _commit_paths(corpus, [rw.PLAN_REL], "reweave: discard the pending plan (--replan)")
            notes.append("--replan: the pending plan was discarded")
        if a.mark_applied:
            paths = rw.mark_applied(corpus, run_id)
            _commit_paths(corpus, paths, "reweave: mark the lens and corrections applied")
            print("wiki-weaver: the current lens and corrections are recorded as applied")
            state["verdict"] = "marked"
            return done()
        if empty_wiki:
            paths = rw.mark_applied(corpus, run_id, how="empty wiki")
            _commit_paths(corpus, paths, "reweave: an empty wiki starts in line with its lens")
            notes.append("no baseline: the wiki has no pages, so its lens is recorded as applied")
            print("wiki-weaver: nothing to do (an empty wiki; its lens is now the baseline)")
            state["verdict"] = "empty"
            return done(rs.EXIT_EMPTY)
        pending = plan is not None
        if not found and not pending:
            print("wiki-weaver: nothing to do (the wiki is in line with its lens and corrections)")
            state["verdict"] = "empty"
            return done()
        for t in found:
            print(f"wiki-weaver: {t.title}", file=sys.stderr)
        if pending:
            print("wiki-weaver: a plan is pending in .wiki/reweave/plan.json", file=sys.stderr)
        params = {
            "run_dir": str(run_dir),
            "dry_run": "1" if a.dry_run else "0",
            "sources": "1" if a.sources else "0",
            "previous_lens": str(Path(a.previous_lens).expanduser().resolve())
            if a.previous_lens
            else "-",
            "yes": "1" if a.yes else "0",
            "cap": str(rw.MAX_ITEMS_PER_RUN),
        }
        # One pass is one engine run, which tries at most `cap` items; the run makes passes until
        # its plan is done. They share the run dir, because the plan, its log entry and its
        # history are named for the run, and the items a pass tried are not tried again by the next.
        rows: list[dict] = []
        while True:
            in_flight(run_dir)
            (run_dir / "record.json").unlink(missing_ok=True)  # the last pass's: stale from here
            state["passes"] += 1
            engine_dir = run_dir / "engine" / f"pass-{state['passes']:02d}"
            rc = run_graph(
                "reweave",
                corpus,
                params,
                engine_dir,
                log_file=run_dir / "engine.log",
                own_group=True,
            )
            trace = _trace(engine_dir)
            if rc != 0 or any(
                t.get("status") != "success" for t in trace if t.get("node_id") == "stop"
            ):
                why = _stop_reason(run_dir, engine_dir, trace, rc, ("plan", "build", "edit"))
                errored.append(
                    {
                        "kind": "engine",
                        "reason": f"engine stopped: {why} (logs: .wiki/runs/{run_id}/engine.log)",
                    }
                )
                break
            before, rows = len(rows), jlines(run_dir / "changes.jsonl")
            left = _left_for_another_pass(corpus, rows, rows[before:], state["passes"])
            if not left:
                break
            print(
                f"wiki-weaver: pass {state['passes']} done, {left} item(s) left: starting another",
                file=sys.stderr,
            )
        _recover_after(corpus, errored, warnings)
        state["mode"] = (rw.jread(run_dir / "options.json", {}) or {}).get("mode")
        return done()
    except BaseException as exc:
        with contextlib.suppress(ValueError):  # finish the cleanup; the caller restores them
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            signal.signal(signal.SIGINT, signal.SIG_IGN)
        why = "SIGTERM" if isinstance(exc, Terminated) else f"{type(exc).__name__}: {exc}"
        errored.append({"kind": "interrupted", "reason": f"reweave interrupted: {why}"})
        if state["touched"]:
            _recover_after(corpus, errored, warnings)
        if run_dir is not None:
            done(rs.EXIT_ERRORED)
        if isinstance(exc, Exception):
            print(f"wiki-weaver: {exc}", file=sys.stderr)
            return rs.EXIT_ERRORED
        raise


def _dream_usage(a: argparse.Namespace) -> str | None:
    """The flag combinations dream refuses before it touches the wiki."""
    others = (a.dry_run, a.pages is not None, a.all, a.max_pages, a.no_across, a.no_now)
    if a.undo is not None and any(others):
        return "--undo takes no other dream flag"
    if a.pages is not None and a.all:
        return "--pages names the pages to dream and --all takes every one: pass one"
    if a.pages is not None and not a.pages.replace(",", " ").strip():
        return "--pages names no page"
    return None


def cmd_dream(a: argparse.Namespace) -> int:
    """Look back over an existing wiki and rewrite what hindsight changes on its pages, under
    the ingest lock (wiki_weaver.dream, pipeline/dream.dot)."""
    corpus = Path(a.wiki).expanduser().resolve()
    if not corpus.is_dir():
        print(f"wiki-weaver: wiki dir not found: {corpus}", file=sys.stderr)
        return rs.EXIT_ERRORED
    usage = _dream_usage(a)
    if usage:
        print(f"wiki-weaver: {usage}", file=sys.stderr)
        return rs.EXIT_USAGE
    return _run_locked(corpus, lambda: _dream_locked(corpus, a))


# dream's verdicts and exit codes follow reweave's. `partial` is EXIT_PARTIAL: some pages
# dreamed, others held or left. A dry run that listed pages and an --undo are successes, 0.
DREAM_EXIT = {
    **rs.EXIT_FOR_VERDICT,
    "partial": rs.EXIT_PARTIAL,
    "planned": 0,
    "undone": 0,
}
DREAM_OUTCOME = {
    "converged": "dreamed",
    "partial": "partial",
    "failed": "failed",
    "errored": "errored",
    "empty": "nothing to do",
    "planned": "planned",
    "undone": "undone",
}


def dream_verdict(rows: list[dict], errored: list[dict], left: list[str], across: dict) -> str:
    """A dream's verdict, from its page rows, its errors, the pages it did not get to and what
    the step across the pages came to: `errored`; `converged` when all it had to do is done;
    `partial` when some is, `failed` when none; `empty` when there was nothing to do."""
    if errored:
        return "errored"
    did = sum(r.get("status") == "converged" for r in rows) + bool(across.get("ran"))
    short = sum(r.get("status") == "failed" for r in rows) + len(left) + bool(across.get("failed"))
    if not short:
        return "converged" if did else "empty"
    return "partial" if did else "failed"


def _dream_reason(data: dict) -> str:
    """One sentence for result.json `reason`: why the run ended as it did."""
    from .reweave import _names, _short

    v, pages = data["verdict"], data["pages"]
    if v == "errored":
        return data["errored"][0]["reason"]
    if v == "empty":
        return "nothing to do: no page changed since its last dream"
    if v == "undone":
        return f"{data['undone']} says again what it said before its last dream"
    if v == "planned":
        across = ", then the step across the pages" if data["across_owed"] else ""
        return f"{len(data['due'])} page(s) due{across}; nothing was changed"
    dreamed = [p for p in pages if p["status"] == "converged"]
    parts, across = [], data["across"]
    if of := len(pages) + len(data["pages_left"]):
        parts.append(
            f"{len(dreamed)} of {of} page(s) dreamed: "
            f"{sum(p['now'] == 'replaced' for p in dreamed)} Current state(s) replaced, "
            f"{sum(p['story'] == 'written' for p in dreamed)} with Turning points"
        )
    if across.get("ran"):
        parts.append(f"across the pages: {across['links_added']} link(s) added")
    if data["failed"]:
        held = (f"{f['source']} ({_short(f['reason'], 160)})" for f in data["failed"][:5])
        parts.append(f"held: {'; '.join(held)}")
    if data["pages_left"]:
        parts.append(f"not reached: {_names(data['pages_left'])} ({data['stopped'] or 'stopped'})")
    if across.get("failed"):
        parts.append(f"across the pages, not read: {'; '.join(across['failed'][:3])}")
    if v != "converged":
        parts.append("what is left is still due: run again")
    return "; ".join(parts)


def _dream_warnings(data: dict) -> list[str]:
    """What a person should look at though the run did what it could."""
    from .dream import PREVIOUS_DIR

    out = []
    for p in data["pages"]:
        if p["status"] != "converged":
            continue
        if p["story"] == "held":
            out.append(f"{p['page']}: Turning points left as they were: {p['story_why']}")
        if p["now"] == "held":
            out.append(f"{p['page']}: Current state left as it was: {p['now_why']}")
        if p["now"] == "replaced" and p["claims_not_found"]:
            out.append(
                f"{p['page']}: {len(p['claims_not_found'])} claim(s) of its old Current state "
                f"were found nowhere in its record (what it said: {PREVIOUS_DIR}/{p['page']})"
            )
    failed = data["notes_on_history"].get("failed") or {}
    out += [f"{vol}: no notes: {why}" for vol, why in failed.items()]
    return out + [f"{d['page']}: not dreamed: {d['why']}" for d in data["unfit"]]


def _dream_locked(corpus: Path, a: argparse.Namespace) -> int:
    from . import dream as dr
    from . import reweave as rw

    started, t0 = datetime.now(UTC), time.time()
    run_id, run_dir = "", None
    errored: list[dict] = []
    warnings: list[str] = []
    state: dict = {"verdict": None, "touched": False, "passes": 0, "due": [], "unfit": []}
    state.update(across_owed=False, undone=None)

    def record(status: str) -> dict:
        rows = jlines(run_dir / "changes.jsonl") if run_dir else []
        trace = _trace(run_dir / "engine") if run_dir else []
        per_node = {n: sum(t.get("node_id") == n for t in trace) for n in dr.MODEL_STEPS}
        progress = (rw.jread(run_dir / "progress.json", {}) if run_dir else {}) or {}
        rec = (rw.jread(run_dir / "record.json", {}) if run_dir else {}) or {}
        tried = {r["source"] for r in rows}
        left = [p for p in progress.get("pages") or [] if p not in tried]
        across = {k: v for k, v in (progress.get("across") or {}).items() if k != "next"}
        claims: Counter = Counter()
        for r in rows:
            claims.update(r.get("claims") or {})
        data = rs.build(
            run_id=run_id,
            status=status,
            rows=rows,
            errored=errored,
            extra={
                "kind": "dream",
                "started": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "finished": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
                if status == "final"
                else None,
                "wall_seconds": round(time.time() - t0, 1),
                "dry_run": a.dry_run,
                "no_across": a.no_across,
                "no_now": a.no_now,
                "due": state["due"],
                "unfit": state["unfit"],
                "across_owed": state["across_owed"],
                "undone": state["undone"],
                "passes": state["passes"],
                "pages": [
                    {"page": r["source"], **{k: r.get(k) for k in dr.ROW_KEYS}} for r in rows
                ],
                "pages_left": left,
                "stopped": rec.get("stopped") or "",
                "claims": dict(claims),
                "unsupported_new_claims": sum(r.get("unsupported_new_claims") or 0 for r in rows),
                "notes_on_history": progress.get("notes") or {},
                "across": across,
                "model_calls": sum(per_node.values()),
                "model_calls_by_node": per_node,
                "tokens": rw.usage(run_dir / "engine") if run_dir else {},
                "wiki_weaver_version": resolve_version(__version__),
            },
        )
        if status != "final":
            return {**data, "verdict": None, "outcome": "in progress", "reason": "", "warnings": []}
        verdict = state["verdict"] or dream_verdict(rows, errored, left, across)
        data["verdict"] = "errored" if errored else verdict
        data["outcome"] = DREAM_OUTCOME[data["verdict"]]
        data["reason"] = _dream_reason(data)
        data["warnings"] = [*warnings, *_dream_warnings(data)]
        return data

    def save(data: dict) -> None:
        """The run's record, and the copy that travels (.wiki/runs/ does not)."""
        if run_dir is not None:
            rs.write(run_dir / "result.json", data)
            rs.write(corpus / dr.LAST_REL, data)

    def done(code: int | None = None) -> int:
        data = record("final")
        data["exit_code"] = code = DREAM_EXIT[data["verdict"]] if code is None else code
        save(data)
        keys = ("run_id", "verdict", "outcome", "reason", "counts", "model_calls", "wall_seconds")
        print(json.dumps({k: data.get(k) for k in keys}))
        return code

    def stop(code: int | None = None) -> int:
        """End the run before it touched the wiki, for what ``errored`` says."""
        for e in errored:
            print(f"wiki-weaver: {e['reason']}", file=sys.stderr)
        return done(code)

    def undo(name: str) -> int:
        """--undo: refused (dr.Refused) before the wiki is touched, or done in one commit."""
        dr.undone(corpus, name)
        scaffold(corpus)
        commit_pending(corpus, "chore: snapshot before dream --undo")
        paths = dr.undo(corpus, name)
        line = f"**Dream undone**: {name} says again what it said before its last dream."
        rw.append_log(corpus, f"## {rw.today()} \u00b7 {run_id}\n\n{line}")
        _commit_paths(corpus, [*paths, "log.md"], f"dream: undo {name}")
        state.update(verdict="undone", undone=name)
        return done()

    try:
        run_id, run_dir = new_run_dir(wiki_runs(corpus), "dream")
        last = rw.jread(corpus / dr.LAST_REL, {})
        if isinstance(last, dict) and last.get("status") == "in_progress":
            dead = (
                f"the previous dream ({last.get('run_id')}) did not finish: it was stopped before "
                "it could record an end. Without .git and .wiki/work/ from that run, a page it "
                "was writing cannot be told apart from the owner's edits"
            )
            warnings.append(dead)
            print(f"wiki-weaver: {dead}", file=sys.stderr)
        problems = _preflight(corpus)
        if a.dry_run or a.undo is not None:  # no model: the engine and its key are not needed
            problems = [p for p in problems if "dot-runner" not in p and "API_KEY" not in p]
        elif gone := dr.missing_instructions():
            problems.append(f"broken install: data/dream/ lacks {', '.join(gone)}")
        if problems:
            errored += [{"kind": "preflight", "reason": f"preflight: {p}"} for p in problems]
            return stop()
        ok, msg = recover(corpus)
        if not ok:
            errored.append({"kind": "recovery", "reason": f"{msg}; not starting"})
            return stop()
        if msg:
            print(f"wiki-weaver: {msg}", file=sys.stderr)
            warnings.append(f"recovered what a run that died left: {msg}")
        # Every refusal is decided before the run touches the wiki, as reweave's are.
        try:
            if a.undo is not None:
                return undo(dr.page_name(a.undo))
            why = ""
            if missing := rw.missing_index_pages(corpus):
                why = (
                    f"index.md links to {len(missing)} page(s) not in this wiki "
                    f"({', '.join(missing[:5])}): dream needs the whole wiki, not the pages one "
                    "job carries"
                )
            elif (n := dr.size(rw.lens_text(corpus))) > dr.CONTEXT_MAX:
                why = (
                    f"lens.md is {n:,} characters: every step reads it whole beside the pages, so "
                    f"dream takes one of at most {dr.CONTEXT_MAX:,}"
                )
            if why:
                errored.append({"kind": "preflight", "reason": why})
                return stop()
            due, state["unfit"] = dr.due_pages(corpus, (a.pages or "").split(","), a.all)
            owed = not a.no_across and bool(dr.read_state(corpus).get("across_due"))
        except dr.Refused as e:
            errored.append({"kind": "usage", "reason": str(e)})
            return stop(rs.EXIT_USAGE)
        # A page dreamed makes the step across the pages owed (dream_steps.step_page_commit).
        state.update(due=due[: a.max_pages], across_owed=owed or bool(due and not a.no_across))
        if (due or owed) and (left_out := dr.corrections_shown(corpus)[1]):
            warnings.append(
                f"{len(left_out)} of the owner's corrections do not fit beside the lens, and no "
                f"model step is given them: {', '.join(left_out)}"
            )
            print(f"wiki-weaver: {warnings[-1]}", file=sys.stderr)
        if a.dry_run:
            for d in state["due"]:
                print(f"{d['page']}: {d['why']}")
            if len(due) > len(state["due"]):
                print(f"and {len(due) - len(state['due'])} more, over --max-pages {a.max_pages}")
        if a.dry_run or not (due or owed):
            state["verdict"] = "planned" if due or owed else "empty"
            return done()
        scaffold(corpus)
        commit_pending(corpus, "chore: snapshot before dream")
        state["touched"] = True
        params = {
            "run_dir": str(run_dir),
            "pages": a.pages or "-",
            "all": "1" if a.all else "0",
            "max_pages": str(a.max_pages or "-"),
            "no_across": "1" if a.no_across else "0",
            "no_now": "1" if a.no_now else "0",
            "cap": str(dr.PAGES_PER_PASS),
        }
        # One pass is one engine run (the engine bounds its steps); the run makes passes, on one
        # run dir, until dr_record says that no work is left or that the last pass did none.
        while True:
            save(record("in_progress"))
            (run_dir / "record.json").unlink(missing_ok=True)  # the last pass's: stale from here
            state["passes"] += 1
            engine_dir = run_dir / "engine" / f"pass-{state['passes']:02d}"
            rc = run_graph(
                "dream",
                corpus,
                params,
                engine_dir,
                log_file=run_dir / "engine.log",
                own_group=True,
            )
            trace = _trace(engine_dir)
            if rc != 0 or any(
                t.get("status") != "success" for t in trace if t.get("node_id") == "stop"
            ):
                why = _stop_reason(run_dir, engine_dir, trace, rc, dr.MODEL_STEPS)
                logs = f"logs: .wiki/runs/{run_id}/engine.log"
                errored.append({"kind": "engine", "reason": f"engine stopped: {why} ({logs})"})
                break
            rec = rw.jread(run_dir / "record.json", {}) or {}
            if not rec.get("more"):
                break
            print(
                f"wiki-weaver: pass {state['passes']} done, {len(rec['pages_left'])} page(s) "
                "left: starting another",
                file=sys.stderr,
            )
        _recover_after(corpus, errored, warnings)
        return done()
    except BaseException as exc:
        with contextlib.suppress(ValueError):  # finish the cleanup; the caller restores them
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            signal.signal(signal.SIGINT, signal.SIG_IGN)
        why = "SIGTERM" if isinstance(exc, Terminated) else f"{type(exc).__name__}: {exc}"
        errored.append({"kind": "interrupted", "reason": f"dream interrupted: {why}"})
        if state["touched"]:
            _recover_after(corpus, errored, warnings)
        if run_dir is not None:
            done(rs.EXIT_ERRORED)
        if isinstance(exc, Exception):
            print(f"wiki-weaver: {exc}", file=sys.stderr)
            return rs.EXIT_ERRORED
        raise


def cmd_ask(a: argparse.Namespace) -> int:
    corpus = Path(a.wiki).expanduser().resolve()
    if not corpus.is_dir():
        die(f"{corpus} is not a directory")
    ask_dir = corpus / ".wiki" / "ask" / stamp()
    ask_dir.mkdir(parents=True)
    (ask_dir / "question.txt").write_text(a.question.strip() + "\n")
    fmt = "json" if a.json_out else "text"
    rc = run_graph("ask", corpus, {"ask_dir": str(ask_dir), "fmt": fmt}, ask_dir / "engine")
    out = ask_dir / "out.txt"
    if rc != 0 or not out.exists():
        die(f"ask failed (engine exit {rc}); logs in {ask_dir}")
    sys.stdout.write(out.read_text())
    return 0


def _keep_warnings(wiki: Path) -> list[str]:
    """Pages with history volumes whose lens type keeps no sections: `lint` and `doctor`
    warn about them, and never fail on them."""
    return [
        f"{p}: has history files but its type declares no Keep sections"
        for p in history_without_keep(wiki, page_types(wiki))
    ]


def cmd_lint(a: argparse.Namespace) -> int:
    """Run the deterministic page checks over the whole wiki. No model."""
    corpus = Path(a.wiki).expanduser().resolve()
    if not corpus.is_dir():
        print(f"wiki-weaver: wiki dir not found: {corpus}", file=sys.stderr)
        return rs.EXIT_ERRORED
    errs, pages = ck.lint_errors(corpus)
    kinds: dict[str, int] = {}
    for e in errs:
        kinds[ck.check_kind(e)] = kinds.get(ck.check_kind(e), 0) + 1
    cites = sum(len(ck.CITE_RE.findall(p.read_text(encoding="utf-8"))) for p in pages)
    for e in errs[:50]:
        print(e)
    warns = _keep_warnings(corpus)  # warnings only: the exit code stays the errors' own
    for w in warns[:50]:
        print(f"warning: {w}")
    summary = {
        "pages": len(pages),
        "citations": cites,
        "errors": len(errs),
        "by_check": kinds,
        "warnings": len(warns),
    }
    print(json.dumps(summary))
    return 0 if not errs else 1


def _budget(text: str) -> tuple[str, int]:
    """`--budget TYPE=N`: a page type, as the lens or a page's frontmatter names it, and its
    record budget in characters."""
    kind, sep, n = text.partition("=")
    if not (sep and kind.strip() and n.strip().isdigit() and int(n) > 0):
        raise argparse.ArgumentTypeError(f"expected TYPE=N with N > 0, got {text!r}")
    return kind.strip(), int(n)


def cmd_rollover(a: argparse.Namespace) -> int:
    """Move the oldest dated entries of every over-budget page into history volumes, under
    the ingest lock. No model. Prints the JSON report."""
    corpus = Path(a.wiki).expanduser().resolve()
    if not corpus.is_dir():
        print(f"wiki-weaver: wiki dir not found: {corpus}", file=sys.stderr)
        return rs.EXIT_ERRORED
    trust_corpus(corpus)
    lock = pidlock.lock_path(corpus)
    if not pidlock.acquire(lock):
        print(
            f"wiki-weaver: an ingest holds {corpus} (PID {pidlock.holder(lock)}); not rolling over",
            file=sys.stderr,
        )
        return rs.EXIT_LOCKED
    prev = signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(SystemExit(1)))
    try:
        if (wiki_work(corpus) / "journal.json").exists():
            print(
                "wiki-weaver: .wiki/work/journal.json exists - an ingest was interrupted; "
                "`wiki-weaver ingest` recovers it first",
                file=sys.stderr,
            )
            return rs.EXIT_ERRORED
        report = roll_wiki(corpus, dry_run=a.dry_run, overrides=dict(a.budget))
    except (ConservationError, OSError, RuntimeError) as e:
        print(f"wiki-weaver: rollover stopped: {e}", file=sys.stderr)
        return rs.EXIT_ERRORED
    finally:
        signal.signal(signal.SIGTERM, prev)
        pidlock.release(lock)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return rs.EXIT_OK


def cmd_feedback(a: argparse.Namespace) -> int:
    corpus = Path(a.wiki).expanduser().resolve()
    if not corpus.is_dir():
        die(f"{corpus} is not a directory")
    row = {"ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "text": a.text, "why": a.why}
    if a.page:
        row["page"] = a.page
    log = feedback_log(corpus)
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"wiki-weaver: feedback recorded in {log}")
    return 0


def cmd_dashboard(a: argparse.Namespace) -> int:
    corpus = Path(a.corpus).expanduser().resolve()
    if not corpus.is_dir():
        die(f"{corpus} is not a directory")
    out = build_dashboard(corpus, Path(a.out), a.group_by, a.group_link_template, a.theme)
    print(f"wiki-weaver: dashboard written to {out}")
    return 0


def cmd_doctor(a: argparse.Namespace) -> int:
    ok = True

    def report(good: bool, msg: str) -> None:
        nonlocal ok
        ok = ok and good
        print(f"[{'ok' if good else 'FAIL'}] {msg}")

    report(True, f"wiki-weaver {resolve_version(__version__)}")
    exe = shutil.which("dot-runner")
    report(bool(exe), f"dot-runner on PATH: {exe or 'not found'}")
    if exe:
        r = subprocess.run([exe, "doctor"], capture_output=True, text=True, check=False)
        report(r.returncode == 0, "dot-runner doctor")
    report(bool(shutil.which("git")), "git on PATH")
    report(bool(os.environ.get("ANTHROPIC_API_KEY")), "ANTHROPIC_API_KEY set")
    try:
        report(True, f"graphs: {pipeline_dir()}")
    except SystemExit:
        report(False, "graphs: pipeline/*.dot not found")
    if a.wiki:
        w = Path(a.wiki).expanduser()
        report(lens_path(w).exists(), f"{w}/lens.md present")
        report(wiki_inbox(w).is_dir(), f"{w}/_inbox present")
        report(wiki_ledger(w).parent.is_dir(), f"{w}/.wiki present")
        print(f"     pages: {len(page_files(w))}")
        for warning in _keep_warnings(w):
            print(f"[warn] {warning}")  # a warning: doctor's verdict is unchanged
    return 0 if ok else 1


def cmd_update(a: argparse.Namespace) -> int:
    print(f"wiki-weaver {resolve_version(__version__)}")
    if not a.check:
        print("wiki-weaver: update is not wired in V4 Stage 1; nothing fetched")
    return 0


# ---------------------------------------------------------------- parser


class _VersionAction(argparse.Action):
    def __init__(self, option_strings, dest=argparse.SUPPRESS, **kwargs) -> None:
        kwargs.setdefault("nargs", 0)
        kwargs.setdefault("help", "show program's version number and exit")
        super().__init__(option_strings, dest, **kwargs)

    def __call__(self, parser, namespace, values, option_string=None) -> None:
        print(f"wiki-weaver {resolve_version(__version__)}")
        parser.exit()


def _positive_int(text: str) -> int:
    """--limit: a positive count (contract clause 10: an invalid --limit is exit 2)."""
    try:
        n = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {text!r}") from None
    if n <= 0:
        raise argparse.ArgumentTypeError(f"must be 1 or more, got {n}")
    return n


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="wiki-weaver", description="WikiWeaver V4")
    p.add_argument("--version", action=_VersionAction)
    sub = p.add_subparsers(dest="command")

    s = sub.add_parser("doctor", help="environment diagnostics")
    s.add_argument("--wiki", default=None, help="also check this wiki's layout")
    s.set_defaults(func=cmd_doctor)

    s = sub.add_parser("init", help="scaffold a wiki and seed its lens")
    s.add_argument("wiki_dir")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--purpose", default=None, metavar="TEXT", help="draft lens.md from this")
    g.add_argument("--plain", action="store_true", help="default lens, no model")
    s.add_argument("--no-sample-inbox", action="store_true", help=argparse.SUPPRESS)
    s.set_defaults(func=cmd_init)

    s = sub.add_parser(
        "ingest",
        help="integrate _inbox/ sources",
        description=(
            "Integrate _inbox/ sources. Do not modify the corpus while an ingest is running: "
            "an edit made during a run is indistinguishable from writer output and will be "
            "reverted."
        ),
    )
    s.add_argument("--wiki", default=".", help="wiki directory (default: .)")
    s.add_argument("--source", default=None, help="ingest one source (also retries a held one)")
    s.add_argument(
        "--max-cycles",
        type=int,
        default=None,
        help="accepted for V1 compatibility; V4 rewrites at most once",
    )
    s.add_argument("--keep-going", action="store_true", help=argparse.SUPPRESS)
    s.add_argument("--limit", type=_positive_int, default=None, help=argparse.SUPPRESS)
    s.set_defaults(func=cmd_ingest)

    s = sub.add_parser(
        "reweave",
        help="bring the existing wiki in line with its lens and standing corrections",
        description=(
            "Plan what a changed lens.md or a new or changed standing correction "
            "(lens/corrections/) calls for on the existing pages, then build and edit pages from "
            "what the wiki already holds, verified like any write, under the ingest lock. "
            "Writes .wiki/reweave/plan.md; --dry-run stops there. A run applies only a plan "
            "made by an earlier --dry-run (or plans and applies in one go with --yes)."
        ),
    )
    s.add_argument("--wiki", default=".", help="wiki directory (default: .)")
    s.add_argument(
        "--dry-run",
        action="store_true",
        help="plan and write .wiki/reweave/plan.md; change no page",
    )
    s.add_argument(
        "--sources", action="store_true", help="also gather matching lines from raw _sources/"
    )
    s.add_argument(
        "--replan",
        action="store_true",
        help="discard a pending plan and plan again (with --dry-run, or --yes)",
    )
    s.add_argument(
        "--yes",
        action="store_true",
        help="plan and apply in one run, unreviewed (without it a run applies only a plan "
        "made by an earlier --dry-run)",
    )
    s.add_argument(
        "--mark-applied",
        action="store_true",
        help="record the current lens and corrections as applied; no model, no page change",
    )
    s.add_argument(
        "--previous-lens",
        default=None,
        metavar="FILE",
        help="diff the lens against FILE instead of the last applied lens",
    )
    s.set_defaults(func=cmd_reweave)

    s = sub.add_parser(
        "dream",
        help="look back over the wiki and rewrite what hindsight changes on its pages",
        description=(
            "For each page that changed since its last dream: write its Turning points (how its "
            "subject came to be where it is) and its Current state again, from its whole record, "
            "and keep the old Current state unless the new one loses nothing and gains something. "
            "Then read what the pages say of each other: links are added, everything else is "
            "proposed in .wiki/dream/proposals.md. Runs under the ingest lock; ingest never "
            "starts it. Do not modify the wiki while it runs."
        ),
    )
    s.add_argument("--wiki", default=".", help="wiki directory (default: .)")
    s.add_argument(
        "--dry-run", action="store_true", help="list the pages that are due, and why; no model"
    )
    s.add_argument("--pages", default=None, metavar="A,B", help="these pages, changed or not")
    s.add_argument("--all", action="store_true", help="every page, changed or not")
    s.add_argument(
        "--max-pages",
        type=_positive_int,
        default=None,
        metavar="N",
        help="at most N pages, those never dreamed or longest since first",
    )
    s.add_argument(
        "--no-across", action="store_true", help="skip the step that reads the pages together"
    )
    s.add_argument(
        "--no-now", action="store_true", help="write Turning points only; no Current state"
    )
    s.add_argument(
        "--undo",
        default=None,
        metavar="PAGE",
        help="put back what PAGE's two sections said before its last dream; no model",
    )
    s.set_defaults(func=cmd_dream)

    s = sub.add_parser("ask", help="answer a question from the wiki")
    s.add_argument("question")
    s.add_argument("--wiki", default=".", help="wiki directory (default: .)")
    s.add_argument(
        "--json", dest="json_out", action="store_true", help="{answer, pages_used, refused}"
    )
    s.set_defaults(func=cmd_ask)

    s = sub.add_parser("build-dashboard", help="write a minimal HTML page list")
    s.add_argument("corpus")
    s.add_argument("--out", required=True, metavar="PATH")
    s.add_argument("--theme", default=None, metavar="PATH")
    s.add_argument("--group-by", dest="group_by", default="type", metavar="FIELD")
    s.add_argument("--group-link-template", dest="group_link_template", default=None, metavar="T")
    s.add_argument("--skip-index", action="store_true", help=argparse.SUPPRESS)
    s.set_defaults(func=cmd_dashboard)

    s = sub.add_parser("lint", help="run the deterministic checks over every page")
    s.add_argument("--wiki", default=".", help="wiki directory (default: .)")
    s.set_defaults(func=cmd_lint)

    s = sub.add_parser(
        "rollover", help="move old dated entries of over-budget pages into history/ volumes"
    )
    s.add_argument("--wiki", default=".", help="wiki directory (default: .)")
    s.add_argument("--dry-run", action="store_true", help="report what would move; write nothing")
    s.add_argument(
        "--budget",
        action="append",
        default=[],
        type=_budget,
        metavar="TYPE=N",
        help="record budget in characters for a page type (repeatable)",
    )
    s.set_defaults(func=cmd_rollover)

    s = sub.add_parser("feedback", help="record feedback with a why")
    s.add_argument("--wiki", default=".", help="wiki directory (default: .)")
    s.add_argument("text")
    s.add_argument("--why", required=True)
    s.add_argument("--page", default=None)
    s.set_defaults(func=cmd_feedback)

    s = sub.add_parser("update", help="print the installed version (Stage 1: no fetch)")
    s.add_argument("--check", action="store_true")
    s.add_argument("--dry-run", dest="check", action="store_true", help=argparse.SUPPRESS)
    s.set_defaults(func=cmd_update)
    return p


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    a = parser.parse_args(argv)
    if not getattr(a, "func", None):
        parser.print_help()
        raise SystemExit(2)
    raise SystemExit(a.func(a))


if __name__ == "__main__":
    main()

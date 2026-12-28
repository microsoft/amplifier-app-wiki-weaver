"""`--version` names the commit WikiWeaver came from, wherever it is installed."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
STAMP = "2026.01.02-abc1234"
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]


def git(repo: Path, *args: str) -> str:
    r = subprocess.run([*GIT, *args], cwd=repo, capture_output=True, text=True, check=True)
    return r.stdout.strip()


def commit_all(repo: Path) -> str:
    """Make `repo` a git repository with one commit; returns that commit in --version's form."""
    git(repo, "init", "-q")
    git(repo, "add", "-A", "-f")
    git(repo, "commit", "-q", "--allow-empty", "-m", "one")
    return git(repo, "log", "-1", "--format=%cd-%h", "--date=format:%Y.%m.%d")


def install(parent: Path, stamp: str | None) -> Path:
    """A copy of the package under `parent`, as an install leaves it."""
    pkg = parent / "wiki_weaver"
    shutil.copytree(
        ROOT / "wiki_weaver", pkg, ignore=shutil.ignore_patterns("__pycache__", "_build_info.txt")
    )
    if stamp:
        (pkg / "_build_info.txt").write_text(stamp + "\n")
    return pkg


def reported(parent: Path, cwd: Path) -> str:
    code = (
        f"import sys; sys.path.insert(0, {str(parent)!r}); "
        "from wiki_weaver.version import resolve_version; print(resolve_version('9.9'))"
    )
    r = subprocess.run(
        [sys.executable, "-I", "-c", code], cwd=cwd, capture_output=True, text=True, check=True
    )
    return r.stdout.strip()


@pytest.mark.parametrize("where", [".venv/lib/python3.12/site-packages", "vendor"])
def test_installed_inside_another_repository(tmp_path, where):
    other = tmp_path / "other"
    site = other / where
    site.mkdir(parents=True)
    install(site, STAMP)
    theirs = commit_all(other)
    assert theirs != STAMP
    assert reported(site, other) == STAMP


def test_without_a_stamp_it_says_unknown_rather_than_the_other_commit(tmp_path):
    other = tmp_path / "other"
    (other / "vendor").mkdir(parents=True)
    install(other / "vendor", None)
    commit_all(other)
    assert reported(other / "vendor", other) == "0000.00.00-unknown (9.9)"


def test_a_source_checkout_reports_its_own_commit_over_an_old_stamp(tmp_path):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    install(checkout, STAMP)
    assert reported(checkout, tmp_path) == STAMP  # not a repository yet
    ours = commit_all(checkout)
    assert reported(checkout, tmp_path) == ours

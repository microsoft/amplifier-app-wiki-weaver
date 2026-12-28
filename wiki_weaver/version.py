"""`--version` string: ``YYYY.MM.DD-<short sha>`` of the commit this install came from."""

from __future__ import annotations

import subprocess
from pathlib import Path

_PKG = Path(__file__).resolve().parent
_BUILD_INFO = _PKG / "_build_info.txt"


def _git(*args: str) -> str:
    """One git command's output in the package's folder; empty when git cannot answer."""
    try:
        r = subprocess.run(
            ["git", *args], cwd=_PKG, capture_output=True, text=True, timeout=5, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def _in_own_checkout() -> bool:
    """Whether the package sits at the top of its own git checkout. An install inside another
    project (its .venv, a vendored copy) is in that project's repository, not ours."""
    top = _git("rev-parse", "--show-toplevel")
    return bool(top) and Path(top).resolve() == _PKG.parent


def resolve_version(fallback: str) -> str:
    """The checkout's latest commit when run from source, else the stamp baked into the wheel."""
    if _in_own_checkout():
        commit = _git("log", "-1", "--format=%cd-%h", "--date=format:%Y.%m.%d")
        if commit:
            return commit
    if _BUILD_INFO.is_file():
        return _BUILD_INFO.read_text(encoding="utf-8").strip()
    return f"0000.00.00-unknown ({fallback})"

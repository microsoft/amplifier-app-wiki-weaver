"""Bake `YYYY.MM.DD-<short sha>` into the wheel so `--version` works without git."""

import subprocess
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class CustomBuildHook(BuildHookInterface):
    def _git(self, *args):
        r = subprocess.run(
            ["git", *args], cwd=self.root, capture_output=True, text=True, check=False
        )
        return r.stdout.strip() if r.returncode == 0 else ""

    def initialize(self, version, build_data):
        # Source unpacked inside another repository must not be stamped with that one's commit.
        top = self._git("rev-parse", "--show-toplevel")
        if not top or Path(top).resolve() != Path(self.root).resolve():
            return
        commit = self._git("log", "-1", "--format=%cd-%h", "--date=format:%Y.%m.%d")
        if commit:
            info = Path(self.root) / "wiki_weaver" / "_build_info.txt"
            info.write_text(commit + "\n")
            build_data.setdefault("force_include", {})[str(info)] = "wiki_weaver/_build_info.txt"

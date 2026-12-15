"""A stand-in for the dot-runner engine, for tests: walks a pipeline graph the way the engine
routes it, runs each parallelogram's command, and hands each box node to a fake model.

    walk(graph, corpus, params, boxes) -> [(node, last line or outcome), ...]

Routing: from a node, the first edge whose condition holds (`context.tool.last_line=X`,
`outcome=success|fail`, joined by `&&`), else its edge with no condition. A box node's outcome
is what its fake returns. Run as a script it is a fake `dot-runner run <graph> --cwd . ...`:
the fake models come from the module named by WW_FAKE_MODELS (functions named after the box
nodes, each taking the corpus path and returning True for success), and one trace row per node
goes to <logs-root>/trace.jsonl, as the CLI counts model calls from it.

Two hooks let a test stop the engine at a node, as a kill or a broken step would:
WW_FAKE_PAUSE_AT=<node> writes the file WW_FAKE_PAUSE_MARK names and sleeps before the node
runs (the test kills the run meanwhile); WW_FAKE_FAIL_AT=<node> fails the node without running it.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from dotparse import edges, nodes


def _holds(cond: str, last: str, outcome: str) -> bool:
    for clause in cond.split("&&"):
        key, _, want = clause.strip().partition("=")
        have = last if key.strip() == "context.tool.last_line" else outcome
        if key.strip() not in ("context.tool.last_line", "outcome") or have != want.strip():
            return False
    return True


def walk(
    graph: Path,
    corpus: Path,
    params: dict[str, str],
    boxes: dict[str, Callable[[Path], bool]],
    max_steps: int = 2000,
    trace: Path | None = None,
) -> list[tuple[str, str]]:
    ns, es = nodes(graph), edges(graph)
    cur, trail = "start", []
    for _ in range(max_steps):
        if cur == "done":
            return trail
        attrs = ns.get(cur, {})
        last, outcome = "", "success"
        if cur == os.environ.get("WW_FAKE_PAUSE_AT"):
            Path(os.environ["WW_FAKE_PAUSE_MARK"]).write_text(cur)
            time.sleep(120)
        if cur == os.environ.get("WW_FAKE_FAIL_AT"):
            outcome = "fail"
        elif attrs.get("shape") == "parallelogram":
            env = dict(os.environ)
            for k in (attrs.get("tool_env") or "").split(","):
                if k.strip():
                    env[k.strip().upper()] = params.get(k.strip(), "")
            r = subprocess.run(
                ["/bin/sh", "-c", attrs["tool_command"]],
                cwd=corpus,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            last = (r.stdout.strip().splitlines() or [""])[-1]
            outcome = "success" if r.returncode == 0 else "fail"
            if r.returncode != 0:
                sys.stderr.write(f"[{cur}] {r.stderr}")
        elif attrs.get("shape") == "box":
            outcome = "success" if boxes[cur](corpus) else "fail"
        trail.append((cur, last or outcome))
        if trace is not None and cur not in ("start",):
            with trace.open("a") as f:
                f.write(json.dumps({"node_id": cur, "status": outcome}) + "\n")
        out = [(t, a) for s, t, a in es if s == cur]
        nxt = next(
            (t for t, a in out if a.get("condition") and _holds(a["condition"], last, outcome)),
            None,
        )
        if nxt is None:
            nxt = next((t for t, a in out if not a.get("condition")), None)
        if nxt is None:
            raise RuntimeError(f"no edge from {cur} for last={last!r} outcome={outcome}")
        cur = nxt
    raise RuntimeError(f"more than {max_steps} steps")


def main(argv: list[str]) -> int:
    """`dot-runner run <graph> --cwd . --logs-root <dir> --on-human-gate x --param k=v ...`"""
    assert argv[0] == "run", argv
    graph, params, logs = Path(argv[1]), {}, None
    i = 2
    while i < len(argv):
        if argv[i] == "--param":
            k, _, v = argv[i + 1].partition("=")
            params[k] = v
        elif argv[i] == "--logs-root":
            logs = Path(argv[i + 1])
        i += 2 if argv[i].startswith("--") else 1
    spec = importlib.util.spec_from_file_location("fake_models", os.environ["WW_FAKE_MODELS"])
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    boxes = {n: getattr(mod, n) for n, a in nodes(graph).items() if a.get("shape") == "box"}
    trace = None
    if logs is not None:
        logs.mkdir(parents=True, exist_ok=True)
        trace = logs / "trace.jsonl"
    trail = walk(graph, Path.cwd(), params, boxes, trace=trace)
    failed = any(n == "stop" for n, _ in trail)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

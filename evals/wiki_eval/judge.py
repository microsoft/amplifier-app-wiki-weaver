"""Judges. Per (question, check, answer): the judge sees the question, ONE check statement with its
tolerance (what counts as close enough, when the key gives one) and evidence quotes (and any evidence
note), and the answer with citations replaced by [1], [2]...; it writes two sentences of reasoning, then a
final line YES or NO for "Does the answer state this?". Per must_not line: "Does the answer do this?"
YES/NO. One call per item and judge. Judge 1 grades every item; judge 2 grades the required checks and the
must_not lines (`--judge2-scope required`, the default) or every item (`all`): optional checks only feed the
share of all checks met, which judge 1 gives. Raw outputs: judgments/<Q>__<arm>__r<run>.json.

Scheduling: one thread pool per judge (JudgePools), so a slow judge does not hold the other's slots, and
answers are judged as they arrive (Judging.submit), while the rest are still being generated.

Cache: a verdict is kept while its item's prompt is unchanged and it came from the judge's current model and
effort, so an edited key check (statement, tolerance, evidence), a changed answer or a changed judge setting
is re-judged and nothing else is.
"""

from __future__ import annotations

import re
import threading
import time
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from functools import partial
from pathlib import Path

from . import common
from .common import (
    judgment_path,
    key_items,
    number_citations,
    read_json,
    sha,
    write_json,
)
from .llm import claude_judge_text, gemini_text, judge_retry_counts, openai_text

JUDGE2_SCOPES = ("required", "all")


def header() -> str:
    return (
        f"The answer below was written as of {common.TODAY}, from sources up to {common.AS_OF}. "
        "Its citations were replaced by numbers such as [1]."
    )


CHECK_PROMPT = """You are grading one answer against one fact from an answer key.

The question:
{question}

{header}

The fact to look for ({item}):
{statement}
{tolerance}
{evidence}

The answer:
<answer>
{answer}
</answer>

Does the answer state this fact? Judge the substance, not the wording. Say YES when the answer gets the core of the fact right, even if it leaves out minor details. Say NO when the core is missing, wrong, contradicted, or only hinted at.

Write two sentences of reasoning. Then write a final line that is only YES or NO."""

MUST_NOT_PROMPT = """You are grading one answer for one error that fails it outright.

The question:
{question}

{header}

The answer:
<answer>
{answer}
</answer>

Does the answer do the following?
"{statement}"

Judge the substance. Say YES only if the answer clearly does this. Mentioning the subject correctly (for example, saying that a plan was made and later dropped) is not doing it.

Write two sentences of reasoning. Then write a final line that is only YES or NO."""


def evidence_block(item: dict) -> str:
    ev = item.get("evidence") or []
    if not ev:
        return "Source passages: none. This fact is about what the sources do not contain."
    lines = [
        (
            "Source passages that establish the fact (for your reference only; the answer does not have to "
            "quote or cite them):"
        )
    ]
    for e in ev:
        q = " ".join(str(e.get("quote", "")).split())
        lines.append(f'- {e.get("date", "")}: "{q}"')
        if e.get("note"):
            lines.append(f"  (note: {' '.join(str(e['note']).split())})")
    return "\n".join(lines)


def tolerance_block(item: dict) -> str:
    """The key's `tolerance:` for this check, if any: what counts as close enough. Empty line otherwise, so a
    check without one gets exactly the prompt it got before tolerances existed."""
    tol = item.get("tolerance")
    return f"What counts as close enough for this fact: {tol}\n" if tol else ""


def build_prompt(item: dict, question: str, numbered_answer: str) -> str:
    if item["type"] == "check":
        return CHECK_PROMPT.format(
            question=question,
            header=header(),
            item=item["item"],
            statement=item["statement"],
            tolerance=tolerance_block(item),
            evidence=evidence_block(item),
            answer=numbered_answer,
        )
    return MUST_NOT_PROMPT.format(
        question=question, header=header(), statement=item["statement"], answer=numbered_answer
    )


def in_scope(item: dict, judge: str, scope: str = "all") -> bool:
    """Whether `judge` grades this item. Judge 2 with scope 'required' grades required checks and must_not
    lines only; any other judge or scope grades everything."""
    return judge != "j2" or scope == "all" or item["type"] == "must_not" or bool(item["required"])


def parse_verdict(text: str) -> str | None:
    for line in reversed((text or "").strip().splitlines()):
        s = re.sub(r"[*_`#>\"'.:!\s]", " ", line).strip().upper()
        if not s:
            continue
        m = re.fullmatch(r"(?:(?:FINAL|VERDICT|ANSWER)\s*(?:ANSWER|LINE)?\s*)?(YES|NO)", s)
        if m:
            return m.group(1)
        m = re.search(r"\b(YES|NO)\s*$", s)
        return m.group(1) if m and len(s) <= 40 else None
    return None


def call_judge(name: str, prompt: str) -> dict:
    provider, model, effort = common.JUDGES[name]
    attempts = []
    verdict = None
    for attempt in range(2):
        if provider == "openai":
            text, usage, status = openai_text(
                prompt, model, effort, max_output_tokens=6_000 * (attempt + 1)
            )
        elif provider == "anthropic":
            text, usage, status = claude_judge_text(
                prompt, model, max_output_tokens=4_000 * (attempt + 1)
            )
        else:
            text, usage, status = gemini_text(
                prompt, model, effort, max_output_tokens=8_192 * (attempt + 1)
            )
        verdict = parse_verdict(text)
        attempts.append({"raw": text, "status": status, "usage": usage, "verdict": verdict})
        if verdict:
            break
    usage = {}
    for a in attempts:
        for k, v in a["usage"].items():
            usage[k] = usage.get(k, 0) + v
    return {
        "model": model,
        "effort": effort,
        "verdict": verdict,
        "raw": attempts[-1]["raw"],
        "attempts": attempts,
        "usage": usage,
    }


# ---------------------------------------------------------------- known file names per arm

_known_cache: dict[str, set[str]] = {}
_known_lock = threading.Lock()


def known_names(ans: dict) -> set[str]:
    if (
        ans["reader"] == "synthetic"
    ):  # bad-answer tests: no folder; bracketed .md names still get numbered
        return set()
    if ans["reader"] == "key":
        return set(ans["metrics"].get("files_read") or [])
    arm = ans["arm"]
    with _known_lock:
        if arm not in _known_cache:
            from .reader_file import get_view

            _known_cache[arm] = set(get_view(arm).known)
        return _known_cache[arm]


# ---------------------------------------------------------------- judging a set of answers


def _still_valid(verdict: dict | None, judge: str) -> bool:
    """A stored verdict is reused only if it came from the judge's current model and effort."""
    if not verdict:
        return False
    _provider, model, effort = common.JUDGES[judge]
    return verdict.get("model") == model and verdict.get("effort", effort) == effort


def _load_or_new(path: Path, ans: dict, key: dict, scope: dict[str, str]) -> dict:
    """The judgment document for one answer under the current key. Verdicts on disk are kept for every
    item whose prompt is unchanged (same answer, same check text, tolerance and evidence) and that the same
    judge model and effort gave; items that changed or are new get no verdict yet; items no longer in the key
    are dropped (counted in `dropped_items`). `judge_scope` records which items each judge grades."""
    numbered, mapping = number_citations(ans["answer"], known_names(ans))
    old = read_json(path) if path.is_file() else {}
    old_items = old.get("items") or {}
    items = {}
    kept = 0
    for it in key_items(key):
        prompt = build_prompt(it, ans["question"], numbered)
        new = {
            "type": it["type"],
            "required": it["required"],
            "statement": it["statement"],
            "tolerance": it.get("tolerance"),
            "prompt": prompt,
        }
        prev = old_items.get(it["item"]) or {}
        if prev.get("prompt") == prompt:
            for j in common.JUDGES:
                if _still_valid(prev.get(j), j):
                    new[j] = prev[j]
            kept += 1
        items[it["item"]] = new
    return {
        "question_id": ans["question_id"],
        "arm": ans["arm"],
        "run": ans["run"],
        "answer_sha": sha(ans["answer"]),
        "key_sha": sha(repr(key_items(key))),
        "judge_scope": dict(scope),
        "numbered_answer": numbered,
        "citation_map": mapping,
        "items": items,
        "reused_items": kept,
        "dropped_items": sorted(set(old_items) - set(items)),
    }


class JudgePools:
    """One thread pool per judge, so a slow judge does not hold the other\'s slots. submit() returns at once; wait() blocks until every call submitted so far, or while waiting, is
    done."""

    def __init__(self, concurrency: dict[str, int], log=print, every_s: float = 60.0):
        self.concurrency = dict(concurrency)
        self.pools = {
            j: ThreadPoolExecutor(max_workers=n, thread_name_prefix=f"judge-{j}")
            for j, n in concurrency.items()
        }
        self.log = log
        self.every_s = every_s  # progress line at most this often
        self._lock = threading.Lock()
        self._futures: list[Future] = []
        self.queued: Counter = Counter()
        self.done: Counter = Counter()
        self.failed: Counter = Counter()
        self.call_seconds: Counter = Counter()
        self.first: dict[str, float] = {}
        self.last: dict[str, float] = {}
        self._last_log = time.time()

    def submit(self, judge: str, prompt: str, on_done) -> None:
        """Queue one call; on_done(result) runs in the worker thread when it is back."""

        def task():
            try:
                res = call_judge(judge, prompt)
            except Exception as exc:  # noqa: BLE001 - recorded in the verdict, not fatal; a re-run retries it
                _provider, model, effort = common.JUDGES[judge]
                res = {
                    "model": model,
                    "effort": effort,
                    "verdict": None,
                    "raw": "",
                    "error": f"{type(exc).__name__}: {exc}",
                }
            try:
                on_done(res)
            finally:
                self._finished(judge, res)

        with self._lock:
            self.queued[judge] += 1
            self.first.setdefault(judge, time.time())
            self._futures.append(self.pools[judge].submit(task))

    def _finished(self, judge: str, res: dict) -> None:
        now = time.time()
        with self._lock:
            self.done[judge] += 1
            self.failed[judge] += not res.get("verdict")
            self.call_seconds[judge] += (res.get("usage") or {}).get("seconds", 0.0)
            self.last[judge] = now
            if now - self._last_log < self.every_s:
                return
            self._last_log = now
        self.log(self.progress())

    def stats(self) -> dict:
        """Per judge: pool size, calls, failed, seconds from first queued to last done, calls per minute over
        that span, mean seconds per call; and retries per provider."""
        out: dict = {}
        with self._lock:
            for j in self.pools:
                span = self.last.get(j, 0.0) - self.first.get(j, 0.0)
                out[j] = {
                    "concurrency": self.concurrency[j],
                    "calls": self.done[j],
                    "failed": self.failed[j],
                    "span_s": round(span, 1),
                    "calls_per_min": round(60 * self.done[j] / span, 1) if span > 0 else None,
                    "mean_call_s": round(self.call_seconds[j] / self.done[j], 2)
                    if self.done[j]
                    else None,
                }
        out["retries"] = judge_retry_counts()
        return out

    def progress(self) -> str:
        st = self.stats()
        with self._lock:
            queued = dict(self.queued)
        parts = []
        for j in self.pools:
            s = st[j]
            rate = f", {s['calls_per_min']:.0f}/min" if s["calls_per_min"] else ""
            failed = f", {s['failed']} failed" if s["failed"] else ""
            parts.append(f"{j} {s['calls']:,}/{queued.get(j, 0):,} done{rate}{failed}")
        retried = "; ".join(
            f"{p} " + ", ".join(f"{n} {kind}" for kind, n in c.items() if kind != "last_error")
            for p, c in st["retries"].items()
            if c
        )
        return "[judge] " + " · ".join(parts) + (f" · retried: {retried}" if retried else "")

    def wait(self) -> None:
        i = 0
        while True:
            with self._lock:
                if i >= len(self._futures):
                    break
                f = self._futures[i]
            f.result()  # raises what on_done raised (for example a failed write)
            i += 1
        self.log(self.progress())

    def close(self, cancel: bool = False) -> None:
        for p in self.pools.values():
            p.shutdown(wait=not cancel, cancel_futures=cancel)


class Judging:
    """Judges answers as they arrive. submit(answer, key) writes the answer's judgment file (keeping every
    verdict that is still valid) and queues each verdict it still needs; a verdict is saved as soon as it is
    back. wait() blocks until all are in and returns the pools' stats."""

    def __init__(
        self,
        out: Path,
        judges: list[str],
        concurrency: dict[str, int],
        judge2_scope: str = "required",
        log=print,
    ):
        if judge2_scope not in JUDGE2_SCOPES:
            raise ValueError(f"judge2_scope must be one of {JUDGE2_SCOPES}, got {judge2_scope!r}")
        self.out = out
        self.judges = list(judges)
        self.scope = {"j1": "all", "j2": judge2_scope}
        self.pools = JudgePools({j: concurrency[j] for j in self.judges}, log)
        self.log = log
        self._docs: dict[Path, dict] = {}
        self._locks: dict[Path, threading.Lock] = {}
        self.answers = self.queued = self.cached = 0

    def submit(self, ans: dict, key: dict) -> int:
        """Queue every verdict this answer still needs; returns how many calls were queued."""
        path = judgment_path(self.out, ans["question_id"], ans["arm"], ans["run"])
        doc = _load_or_new(path, ans, key, self.scope)
        self._locks[path] = threading.Lock()
        self._docs[path] = doc
        write_json(path, doc)
        n = 0
        for item_id, it in doc["items"].items():
            for j in self.judges:
                if not in_scope(it, j, self.scope.get(j, "all")):
                    continue
                if (it.get(j) or {}).get("verdict"):
                    self.cached += 1
                    continue
                self.pools.submit(j, it["prompt"], partial(self._save, path, item_id, j))
                n += 1
        self.answers += 1
        self.queued += n
        return n

    def _save(self, path: Path, item_id: str, judge: str, res: dict) -> None:
        with self._locks[path]:
            self._docs[path]["items"][item_id][judge] = res
            write_json(path, self._docs[path])

    def wait(self) -> dict:
        self.log(
            f"[judge] {self.answers} answers submitted: {self.queued:,} judge calls queued, "
            f"{self.cached:,} verdicts cached; waiting for the rest"
        )
        self.pools.wait()
        return self.pools.stats()

    def close(self, cancel: bool = False) -> None:
        self.pools.close(cancel)

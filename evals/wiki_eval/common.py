"""The suite being run (questions, keys, arms, models, limits, prices) and shared helpers.

`load_suite(path)` reads a suite.yaml and sets this module's upper-case names; the other modules read
them as `common.X`. One process runs one suite. The format is described in evals/README.md.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import unicodedata
from pathlib import Path

import yaml

NAME = ""
SUBJECT = ""  # completes "You answer questions about ..." in the readers' prompt
TODAY = ""
AS_OF = ""
SOURCES = Path()  # the raw sources every key quotes from
KEYS_DIR = Path()
QUESTIONS_FILE = Path()
ANSWER_MODEL = ""
THINKING: dict | None = None  # sent to the answering model as `thinking`; None sends nothing
JUDGES: dict[str, tuple[str, str, str]] = {}  # name -> (provider, model, effort)
JUDGE_CONCURRENCY = {"j1": 16, "j2": 16}
PRICES: dict[str, dict] = {}  # model -> USD per million tokens; a model with no entry costs 0
ANSWER_CHARS = 2_500
FILE_LIMITS: dict[str, int] = {}
ARMS: dict[str, dict] = {}
DEFAULT_ARMS: list[str] = []
COMPARE: list[str] = []

DEFAULT_LIMITS = {
    "tool_calls": 20,
    "chars": 120_000,  # all tool output plus the front door
    "read_call_chars": 20_000,  # one read() returns at most this
    "front_door_file_chars": 25_000,  # each front-door file at most this; the reader pages on
    "front_door_line_chars": 400,  # front door only: longer lines are shortened
}
PROVIDERS = ("openai", "gemini", "anthropic")
READERS = ("file", "key")


class SuiteError(ValueError):
    """The suite file cannot be used; the message says what to fix."""


def _need(d: dict, key: str, where: str):
    if d.get(key) in (None, "", [], {}):
        raise SuiteError(f"{where}: missing `{key}`")
    return d[key]


def load_suite(path: str | Path) -> None:
    global NAME, SUBJECT, TODAY, AS_OF, SOURCES, KEYS_DIR, QUESTIONS_FILE, ANSWER_MODEL, THINKING
    global JUDGES, PRICES, ANSWER_CHARS, FILE_LIMITS, ARMS, DEFAULT_ARMS, COMPARE
    path = Path(path).resolve()
    if not path.is_file():
        raise SuiteError(f"no suite file at {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    base = path.parent

    def at(value) -> Path:
        return (base / os.path.expandvars(str(value))).expanduser().resolve()

    where = path.name
    NAME = str(_need(data, "name", where))
    SUBJECT = str(data.get("subject") or "the material in the files")
    TODAY = str(_need(data, "today", where))
    AS_OF = str(data.get("as_of") or TODAY)
    SOURCES = at(_need(data, "sources", where))
    KEYS_DIR = at(data.get("keys") or "keys")
    QUESTIONS_FILE = at(data.get("questions") or "questions.yaml")

    models = _need(data, "models", where)
    answer = _need(models, "answer", f"{where} models")
    ANSWER_MODEL = str(_need(answer, "model", f"{where} models.answer"))
    THINKING = answer.get("thinking")
    JUDGES = {}
    for name, j in _need(models, "judges", f"{where} models").items():
        if name not in ("j1", "j2"):
            raise SuiteError(f"{where}: judges are named j1 and j2, got {name!r}")
        provider = _need(j, "provider", f"{where} judge {name}")
        if provider not in PROVIDERS:
            raise SuiteError(
                f"{where} judge {name}: provider must be one of {', '.join(PROVIDERS)}"
            )
        JUDGES[name] = (
            provider,
            str(_need(j, "model", f"{where} judge {name}")),
            j.get("effort", "low"),
        )
    if "j1" not in JUDGES:
        raise SuiteError(f"{where}: judge j1 decides pass or fail, so it is required")
    PRICES = {
        m: {"in": 0.0, "out": 0.0, "cache_read": 0.0, "cache_write": 0.0, **p}
        for m, p in (models.get("prices") or {}).items()
    }

    limits = dict(data.get("limits") or {})
    ANSWER_CHARS = int(limits.pop("answer_chars", 2_500))
    unknown = set(limits) - set(DEFAULT_LIMITS)
    if unknown:
        raise SuiteError(f"{where}: unknown limits {sorted(unknown)}")
    FILE_LIMITS = {**DEFAULT_LIMITS, **{k: int(v) for k, v in limits.items()}}

    ARMS = {}
    for name, a in _need(data, "arms", where).items():
        spot = f"{where} arm {name}"
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+-]*", str(name)):
            raise SuiteError(f"{spot}: use letters, digits, '.', '+' and '-' in arm names")
        reader = a.get("reader", "file")
        if reader not in READERS:
            raise SuiteError(f"{spot}: reader must be one of {', '.join(READERS)}")
        arm = {"reader": reader, "label": a.get("label") or name}
        if reader == "file":
            root = at(_need(a, "root", spot))
            if not root.is_dir():
                raise SuiteError(f"{spot}: no folder at {root}")
            overlay = {rel: at(src) for rel, src in (a.get("overlay") or {}).items()}
            for src in overlay.values():
                if not src.is_file():
                    raise SuiteError(f"{spot}: no overlay file at {src}")
            arm.update(
                root=root,
                include=list(_need(a, "include", spot)),
                exclude=list(a.get("exclude") or []),
                overlay=overlay,
                front_door=list(a.get("front_door") or []),
            )
        ARMS[str(name)] = arm
    DEFAULT_ARMS = [str(a) for a in data.get("default_arms") or ARMS]
    COMPARE = [str(a) for a in data.get("compare") or []]
    for a in [*DEFAULT_ARMS, *COMPARE]:
        if a not in ARMS:
            raise SuiteError(f"{where}: default_arms or compare names an unknown arm {a!r}")
    if not SOURCES.is_dir():
        raise SuiteError(f"{where}: no sources folder at {SOURCES}")


def key_arms() -> list[str]:
    """The arms that answer from the key's own passages (the ceiling)."""
    return [a for a, c in ARMS.items() if c["reader"] == "key"]


# ---------------------------------------------------------------- questions and keys


def load_questions() -> dict[str, dict]:
    qs = yaml.safe_load(QUESTIONS_FILE.read_text(encoding="utf-8"))["questions"]
    return {str(q["id"]): q for q in qs}


def load_key(qid: str) -> dict:
    return yaml.safe_load((KEYS_DIR / f"{qid}.yaml").read_text(encoding="utf-8"))


def tolerance_text(tol) -> str | None:
    """A check's optional `tolerance:` (what counts as close enough), flattened to one line."""
    if tol is None or tol == "" or tol == [] or tol == {}:
        return None
    if isinstance(tol, dict):
        tol = "; ".join(f"{k}: {v}" for k, v in tol.items())
    elif isinstance(tol, (list, tuple)):
        tol = "; ".join(str(t) for t in tol)
    return " ".join(str(tol).split())


def key_items(key: dict) -> list[dict]:
    """Everything a judge grades for one question: every check, then every must_not line."""
    items = []
    for c in key.get("checks") or []:
        items.append(
            {
                "item": c["id"],
                "type": "check",
                "required": bool(c.get("required")),
                "kind": c.get("kind"),
                "statement": " ".join(str(c["statement"]).split()),
                "tolerance": tolerance_text(c.get("tolerance")),
                "evidence": c.get("evidence") or [],
            }
        )
    for i, m in enumerate(key.get("must_not") or [], 1):
        items.append(
            {
                "item": f"must_not.{i}",
                "type": "must_not",
                "required": True,
                "statement": " ".join(str(m).split()),
                "evidence": [],
            }
        )
    return items


def required_to_pass(key: dict | None) -> int | None:
    """How many required checks an answer must meet to pass (with no must_not line hit): N from the key's
    top-level `pass_rule: {min_required: N}`, or None for "all of them" (no rule, or no key). Raises
    ValueError for a rule that is not exactly {min_required: N} with 1 <= N <= the key's required checks, so a
    run with a mistyped rule stops before anything is spent."""
    rule = (key or {}).get("pass_rule")
    if rule is None:
        return None
    n_req = sum(1 for c in key.get("checks") or [] if c.get("required"))
    n = rule.get("min_required") if isinstance(rule, dict) else None
    if (
        not isinstance(rule, dict)
        or set(rule) != {"min_required"}
        or type(n) is not int
        or not 1 <= n <= n_req
    ):
        raise ValueError(
            f"key {key.get('id')}: pass_rule must be {{min_required: N}} with 1 <= N <= {n_req} "
            f"(its required checks); got {rule!r}"
        )
    return n


# ---------------------------------------------------------------- text helpers


def norm(s: str) -> str:
    """The normalisation used to match a quote to its source (keys.py and the key reader)."""
    s = unicodedata.normalize("NFKC", s)
    s = (
        s.replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
    )
    s = s.replace("\u2014", "-").replace("\u2013", "-")
    return re.sub(r"\s+", " ", s).strip()


def norm_with_map(s: str) -> tuple[str, list[int]]:
    """norm() applied per character, with a map from normalised index to original index."""
    out: list[str] = []
    idx: list[int] = []
    prev_space = True
    for i, ch in enumerate(s):
        t = unicodedata.normalize("NFKC", ch)
        t = (
            t.replace("\u2019", "'")
            .replace("\u2018", "'")
            .replace("\u201c", '"')
            .replace("\u201d", '"')
        )
        t = t.replace("\u2014", "-").replace("\u2013", "-")
        for c in t:
            if c.isspace():
                if prev_space:
                    continue
                out.append(" ")
                idx.append(i)
                prev_space = True
            else:
                out.append(c)
                idx.append(i)
                prev_space = False
    return "".join(out), idx


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- citations

_OPENERS = "[(`\n\"'<|;,"  # characters that can start a citation span


def _clean(cand: str) -> str:
    cand = cand.strip().strip("`*_ ")
    return re.sub(r"^(?:see|cf\.|source:|from|in|also)\s+", "", cand, flags=re.IGNORECASE)


def _is_known(cand: str, known: set[str], known_lower: set[str]) -> bool:
    if cand in known or cand.lower() in known_lower:
        return True
    head, _, base = cand.rpartition("/")
    return (
        bool(head)
        and (base in known or base.lower() in known_lower)
        and not re.search(r"[\[\]\s;,()]", head)
    )


def find_citations(text: str, known: set[str]) -> list[dict]:
    """Find file citations in an answer.

    A citation is a span ending in `.md`. For each `.md`, walk back over opener characters (and, for
    prose mentions, word boundaries) and keep the longest span that names a known file (rel path,
    or basename; case-insensitive). When none is known and the span sits in square brackets,
    it is reported as an unknown citation; an unknown .md name in prose is ignored.
    Returns [{start, end, text, known}].
    """
    known_lower = {k.lower() for k in known}
    found: list[dict] = []
    for m in re.finditer(r"\.md\b", text):
        end = m.end()
        best = None
        nearest = None
        last_word = None
        j = m.start()
        lo = max(0, end - 400)
        while j > lo:
            j -= 1
            ch = text[j]
            if ch in _OPENERS or ch.isspace():
                cand = _clean(text[j + 1 : end])
                if not cand:
                    continue
                if ch.isspace() and last_word is None and ch != "\n":
                    last_word = (j + 1, cand)
                if ch in _OPENERS and nearest is None:
                    nearest = (j + 1, cand, ch)
                if _is_known(cand, known, known_lower):
                    best = (j + 1, cand)
                if ch == "\n":
                    break
        # An unknown name counts as a citation only inside square brackets; a .md path mentioned in prose
        # (for example "updating agents.md") is not a citation.
        if best is None and (nearest is None or nearest[2] != "[" or len(nearest[1].split()) > 12):
            continue
        start, cand = best or (nearest[0], nearest[1])
        # move start to where the cleaned candidate begins
        k = text.find(cand, start, end + 1)
        found.append(
            {"start": k if k >= 0 else start, "end": end, "text": cand, "known": best is not None}
        )
    out: list[dict] = []
    for f in found:
        if out and f["start"] < out[-1]["end"]:
            continue
        out.append(f)
    return out


def number_citations(text: str, known: set[str]) -> tuple[str, dict[str, int]]:
    """Replace every cited file with [n] (same file, same n). Bracket groups that hold only
    citations collapse to [1][2]; the judge never sees file names."""
    cits = find_citations(text, known)
    if not cits:
        return text, {}
    numbers: dict[str, int] = {}
    for c in cits:
        key = c["text"].split("/")[-1].lower()
        numbers.setdefault(key, len(numbers) + 1)
    # replace from the end so offsets stay valid
    res = text
    for c in reversed(cits):
        n = numbers[c["text"].split("/")[-1].lower()]
        res = res[: c["start"]] + f"#CITE{n}#" + res[c["end"] :]

    # collapse bracket groups made only of citations and separators
    def collapse(m: re.Match) -> str:
        inner = m.group(1)
        nums = re.findall(r"#CITE(\d+)#", inner)
        rest = re.sub(r"#CITE\d+#", "", inner)
        if nums and re.fullmatch(r"[\s;,|&]*(?:(?:and|see|also|s\d+)[\s;,:]*)*", rest):
            return "".join(f"[{n}]" for n in nums)
        return "[" + re.sub(r"#CITE(\d+)#", r"[\1]", inner) + "]"

    res = re.sub(
        r"\[((?:[^\[\]\n]|\[[^\[\]\n]*\])*?#CITE\d+#(?:[^\[\]\n]|\[[^\[\]\n]*\])*)\]", collapse, res
    )
    res = re.sub(r"`?#CITE(\d+)#`?", r"[\1]", res)
    return res, numbers


_CITE_GROUP = re.compile(r"\[(?:[^\[\]\n]|\[[^\[\]\n]*\])*?\.md(?:[^\[\]\n]|\[[^\[\]\n]*\])*\]")


def content_len(text: str) -> int:
    """Answer length with every cited file name counted as '[n]', so long file names are free."""
    return len(_CITE_GROUP.sub("[n]", text or ""))


def uncited_sentences(text: str) -> int:
    """Rough count of substantive sentences with no citation (code check, not a judgment)."""
    n = 0
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        for s in re.split(r"(?<=[.!?])\s+(?=[A-Z])", line):
            s = s.strip()
            if len(s.split()) < 6:
                continue
            if "[" not in s and ".md" not in s:
                n += 1
    return n


# ---------------------------------------------------------------- io


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, path)


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def answer_path(out: Path, qid: str, arm: str, run: int) -> Path:
    return out / "answers" / f"{qid}__{arm}__r{run}.json"


def judgment_path(out: Path, qid: str, arm: str, run: int) -> Path:
    return out / "judgments" / f"{qid}__{arm}__r{run}.json"

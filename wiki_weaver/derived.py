"""The two sections of a page that are derived from its record and are no part of it:
`## Current state`, the roll-up, and `## Turning points`, which `wiki-weaver dream` writes.
Where they go on a page, and taking them off and putting them on with every other byte as it
was. Pure text in, text out; ingest and dream read pages this one way.

The order on a page: its title, Current state, the sections its type keeps (the lens's `Keep`
lines), Turning points, the record, `## History`. Sections are cut as `sections.pieces` cuts
them: a heading inside a code fence is text.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from . import checks as ck
from .rollover import _blank_line_after, _ends_line
from .sections import pieces
from .sources import FRONTMATTER_RE

Kind = Callable[[str], bool]


def split(text: str) -> tuple[str, list[str]]:
    """Page ``text`` as (its frontmatter as written, its section pieces)."""
    m = FRONTMATTER_RE.match(text)
    head = text[: m.end()] if m else ""
    return head, pieces(text[len(head) :])


def _section(text: str, kind: Kind) -> str:
    return "".join(p for p in split(text)[1] if kind(p))


def current_state(text: str) -> str:
    """The page's `## Current state` section as written, heading included; "" without one."""
    return _section(text, ck.is_current_state)


def turning_points(text: str) -> str:
    """The page's `## Turning points` section as written, heading included; "" without one."""
    return _section(text, ck.is_turning_points)


def without(text: str, *kinds: Kind) -> str:
    """Page ``text`` without the sections of ``kinds`` (both derived sections when none is
    named), every other byte kept."""
    kinds = kinds or (ck.is_current_state, ck.is_turning_points)
    head, segs = split(text)
    return head + "".join(p for p in segs if not any(kind(p) for kind in kinds))


def put(
    text: str, *, state: str | None = None, story: str | None = None, kept: Iterable[str] = ()
) -> str:
    """Page ``text`` with its Current state set to ``state`` and its Turning points to
    ``story``, each a whole section: None leaves one as it is, "" takes it off. Current state
    stays where it stands, or goes before the first `## ` section; Turning points go after it
    and after the sections named in ``kept`` that follow it. No other byte changes, but for the
    line end a page's last line needs when it had none."""
    head, segs = split(text)
    if story is not None:  # off first, so that what is put back meets the page as it was
        segs = [p for p in segs if not ck.is_turning_points(p)]
    if state is not None:
        have = [i for i, p in enumerate(segs) if ck.is_current_state(p)]
        segs = [p for i, p in enumerate(segs) if i not in have]
        _insert(segs, have[0] if have else _first(segs), state)
    if story is not None:
        _insert(segs, _after_state(segs, {ck._name_key(k) for k in kept}), story)
    return head + "".join(segs)


def _first(segs: list[str]) -> int:
    """Where the page's first `## ` section is, or its end."""
    return next((i for i, p in enumerate(segs) if p.startswith("## ")), len(segs))


def _after_state(segs: list[str], kept: set[str]) -> int:
    """Where Turning points go: after Current state, and after the kept sections there."""
    state = next((i for i, p in enumerate(segs) if ck.is_current_state(p)), None)
    at = _first(segs) if state is None else state + 1
    while at < len(segs) and ck.piece_key(segs[at]) in kept:
        at += 1
    return at


def _insert(segs: list[str], at: int, section: str) -> None:
    """Put ``section`` in at ``at``, a blank line after it when another section follows. The
    piece before it only gets a line end it lacks - and, being derived too, a Current state a
    blank line."""
    if not section:
        return
    if at < len(segs):
        section = _blank_line_after(section)
    if at and segs[at - 1]:
        segs[at - 1] = (
            _blank_line_after(segs[at - 1])
            if ck.is_current_state(segs[at - 1])
            else _ends_line(segs[at - 1])
        )
    segs.insert(at, section)

# Corpus Package Contract — v1 (DRAFT)

**Who builds against this:** the weaver resolver, which ships the corpus into Resolve
and back for both the Team Pulse wiki pipeline and RepoWeaver's repo pipelines;
RepoWeaver, a separate app that drives WikiWeaver from its own CLI and its own Resolve
pipelines — it writes the inbox and reads the done signal, the failed folder and the
ledger; future upstream apps (a conversation weaver); and the answering agent, which
reads the pages. The kit is `tests/test_contract_corpus.py`, one test per assert.

## What it looks like

One directory holds a wiki and everything it needs. It travels whole — as a tarball
under a resolver, as a folder on disk locally — under the names callers already use.

```
_inbox/                      pending sources (markdown, frontmatter optional)
_sources/<name>              retained raw source; appearing here = ingested
.wiki/failed/<name>          held source; reason in the ledger
.wiki/skipped/<name>         skipped source (e.g. empty); reason in the ledger
.wiki/source-versions/s<id>.md   prior text of an edited source; old citations resolve here
.wiki/.processed.jsonl       ledger, one JSON object per line
.wiki/runs/ingest-<ts>/result.json    outcome of one run (does not travel)
.wiki/runs/reweave-<ts>/result.json   outcome of one reweave (does not travel)
.wiki/runs/dream-<ts>/result.json     outcome of one dream (does not travel)
.wiki/last-run.json  .wiki/last-reweave.json  .wiki/last-dream.json   the latest of each,
                             which travel
.wiki/reweave/               the baseline (applied.json, lens.applied.md), recorded by the first
                             ingest, and a reweave plan (plan.json, plan.md)
.wiki/dream/                 what a dream keeps: state.json, notes/, previous/, proposals.md
                             and .json
lens.md   lens/corrections/   feedback/log.jsonl
index.md  log.md  source-<name>.md  <topic>.md
```

## Purpose

Several systems read and write the same directory without talking to each other. If
a name moves or a signal changes meaning, an upstream app silently re-sends work, misfiles a
failure, or loses a correction in transit. This contract fixes the layout and what
each part means, so any caller can swap the engine underneath without noticing.

## Core (the teeth)

1. **All state a later run needs lives in the corpus directory.** Broken looks like a
   job that works on one machine and forgets its history in a fresh container.
2. **`_inbox/` takes markdown, and frontmatter is optional.** Date, title and kind fall
   back to header lines and the filename. Upstream apps write here; ingest drains it.
3. **`_sources/<name>`, under the original filename, means ingested.** It holds the most
   recently ingested version of that file, byte-for-byte as it arrived. When a source is
   edited and re-dropped, this copy is replaced and the prior text is kept at
   `.wiki/source-versions/s<id>.md`, so older citations still resolve.
4. **A held source moves to `.wiki/failed/<name>`, and the ledger says why.** A
   caller retries or reports it; the resolver sees it as `counts.failed` (clause 6),
   and the file itself travels.
5. **The ledger is `.wiki/.processed.jsonl`, keyed on content.** Each line is a JSON
   object carrying `source`, `hash`, `status`, `reason` and `converged` (true or
   false). A source is done only when a line for it has `converged` true; the next run
   reads that across a tarball round-trip. An edited file under an old name has a new
   hash and is read again.
6. **One ingest invocation writes one `.wiki/runs/ingest-<ts>/result.json`, aggregated
   over the whole run.** It carries `total`, `converged`, and `counts` with `failed`,
   `blocked` and `errored`; `total` excludes skipped sources. The resolver reads only
   the newest file, and for repository pipelines it ignores the exit code — this file
   is the only evidence of what happened.
7. **The lens and its learning travel with the wiki.** `lens.md` sits at the root;
   standing corrections live in `lens/corrections/`, each with its reason; raw
   feedback lives in `feedback/log.jsonl`, each entry with a why.
8. **Pages live at the root.** Each page has frontmatter `title`, `type`, `sources`
   and `last_updated`; per-source summaries are `source-*.md`; `index.md` has one line
   per page (title, date range, one-sentence summary); `log.md` records what was
   ingested, what changed, and what was skipped and why.
9. **Upstream-app policy at `.wiki/policy/schema.md` or `policy/schema.md` is read if
   present** and folded into the lens, so an upstream app's page types reach the writer.
10. **Pages, `_sources/`, the ledger, `.wiki/failed/`, `.wiki/source-versions/`, the lens,
    corrections, feedback, `.wiki/last-run.json`, `.wiki/reweave/`, `.wiki/last-reweave.json`,
    `.wiki/dream/` and `.wiki/last-dream.json` round-trip; `.wiki/runs`, `.wiki/snapshots`,
    `.wiki/work`, `.wiki/ingest.lock` and every `.git` do not.**
    `.wiki/last-run.json` is the latest ingest's final `result.json`, copied out of
    `.wiki/runs/` so the run record survives the trip; `.wiki/last-reweave.json` is the same
    for `reweave`. `.wiki/reweave/` is what the wiki was last brought in line with (the
    baseline: the applied lens and corrections, in `applied.json` and `lens.applied.md`) and a
    plan under review. `ingest` records the baseline of a wiki that has none, in a commit of its
    own before it weaves anything, and never changes one that exists. **Send `.wiki/reweave/`
    with every job.** An ingest job without it takes the lens it carries as the baseline, so a
    lens edited between two jobs is never flagged, and the baseline it returns replaces the one
    you had; `lens_tracking_started` true on job after job (cli-surface clause 13) is that
    symptom. Without a baseline `reweave` stops (exit 2). A `reweave` job that may create pages
    needs `_sources/`: without the sources' text its create items are refused. `ingest` and
    `reweave` remove the lock file on every exit; `reweave` also reverts the item in flight
    before it exits, when an error or SIGTERM stops it, so the package it returns carries no
    half-written item (only a kill that cannot be caught, SIGKILL, can leave one; such a run
    leaves `.wiki/last-reweave.json` at `status: in_progress`, its record since its engine
    started, so ship back only a corpus whose `last-reweave.json` is `final`). `dream` does the
    same with the page in flight and `.wiki/last-dream.json`. `.wiki/dream/` is what it keeps
    between runs: what each page was when it was last dreamed, the notes on each history file,
    and what a page said before, which `dream --undo` puts back. A job without it loses
    nothing on a page, but every page is due again, every history file is read again, and
    nothing can be undone.
    The corpus may carry its own git for page history, but that history does not
    survive Resolve; `init` re-initializes git when `.git` is absent. `.wiki/work/` is a run's
    scratch: on a laptop, scratch left behind means a run died and the next run stops; inside
    Resolve there is no `.git` to recover against, so scratch must not travel.

11. **A standing correction is one markdown file in `lens/corrections/`, in the light
    format:** lines starting `What's wrong:`, `Fix:` and `Why:`, and optionally `Pages:` (page
    files, comma-separated) and `Scope:` (free text, e.g. "person pages"), matched
    case-insensitively at line start; a label's text runs to the next label or a blank line,
    and other lines are notes. A file with no labels is free-form and read whole; a correction
    with no why is flagged, not refused. Every later brief and writer reads it, and `reweave`
    applies it to the pages that exist. Removing a correction undoes nothing.

## What v1 deliberately does NOT freeze

- The inside of `lens.md` — promoted when anything other than WikiWeaver edits it (for
  example, proposed lens edits; lens-changes backlog 14).
- The inside of `.wiki/reweave/` — state for `reweave`, not for callers; it travels whole.
- The inside of `.wiki/dream/` — state for `dream`, not for callers; it travels whole. A
  person reads `proposals.md`.
- The citation syntax inside page bodies — promoted when a reader outside WikiWeaver
  parses citations rather than following them by eye.
- Other `result.json` keys and ledger fields — promoted when a caller reads one.
- The name of the reading guide that travels with the wiki for the answering agent —
  promoted when an agent outside this repository loads it by path.
- Page quality, coverage and ingest time — never promoted here; judged by feedback.

## Conformance kit asserts

- After ingesting a one-file fixture: `_sources/<name>` is byte-identical to the
  input, and `_inbox/<name>` no longer exists. A fixture with no frontmatter passes too.
- Every ledger line parses as JSON with keys `source`, `hash`, `status`, `reason` and a
  boolean `converged`; the one-fixture ingest leaves a line with `converged` true.
- Re-ingesting an edited file under the same name adds a ledger line with a new `hash`.
- A fixture forced to hold lands in `.wiki/failed/<name>` with a non-empty `reason`.
- That file, moved back into `_inbox/`, is ingested on the next run (anything not
  converged is eligible).
- A clean one-fixture ingest yields `total == converged == 1` and `counts.failed ==
  counts.blocked == counts.errored == 0` in the newest `result.json`.
- `lens.md` and `index.md` exist at the root; every page other than `index.md` and
  `log.md` has the four frontmatter keys in clause 8.
- Tar with the clause-10 exclusions, untar elsewhere: `init` exits 0, `.git` exists
  again, and ingesting the unchanged inbox adds no ledger lines.
- `.wiki/last-reweave.json` is git-ignored and `.wiki/reweave/` is not (both travel); the same
  holds for `.wiki/last-dream.json` and `.wiki/dream/`.
- An ingest of a wiki with no `.wiki/reweave/` leaves `applied.json` and `lens.applied.md`
  there, committed; after the round trip, the next ingest leaves both byte-identical.
- A light-format correction parses into its labelled parts; a file with no labels is taken
  whole.

## Reserved / open questions (NOT frozen)

- Whether an empty (0-byte) source counts as skipped (left out of `total`) or failed.
  Proposed: empty is skipped, oversized is failed.

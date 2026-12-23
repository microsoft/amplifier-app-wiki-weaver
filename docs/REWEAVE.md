# Reweave

Bring an existing wiki in line with an edited lens or a new standing correction,
without regenerating it from scratch. The first real use: a lens edit naming the
full 18-person team produced exactly 8 new person pages for the people who were
missing, edited the team-list remark off the pages that carried it, and left
every history file, source file and ledger row byte-identical.

**Audience:** an operator running `wiki-weaver reweave` (locally or as a Resolve
job) and a future maintainer reading the engine code.

---

## When to use it

- The lens changed and you want the wiki to reflect the change. Example: a page
  type gained a section, or the team list grew.
- A standing correction was added (`lens/corrections/*.md`) and you want it
  applied to existing pages. Example: a stale remark appears on many pages.
- In both cases the wiki already has pages and sources; you do not want to
  re-ingest. Reweave reads what the wiki already holds and writes only the
  pages the change touches.

---

## How to run it

### 1. Establish a baseline

A wiki that has pages but no reweave state needs a baseline first:

```
wiki-weaver reweave --wiki ./corpus --mark-applied
```

This records the current `lens.md` and `lens/corrections/` as applied, writes
`.wiki/reweave/applied.json` and `lens.applied.md`, and exits 0. No model call,
no page change. `--mark-applied` takes no other reweave flag.

An empty wiki (no pages) records its lens automatically and exits 3.

### 2. Make your change

Edit `lens.md`, or add a file to `lens/corrections/`. Then plan:

```
wiki-weaver reweave --wiki ./corpus --dry-run
```

This compares the lens and corrections to the last-applied state, calls the
model once per planner that has triggers, and writes the plan to
`.wiki/reweave/plan.json` and `.wiki/reweave/plan.md`. It commits these two
files and exits 0. No page is changed.

Read `plan.md`. It lists every item (create or edit), its trigger, what it will
do, and why. You can set an item's status to `skipped` in `plan.json` to
exclude it; a skipped item is never applied.

### 3. Apply the reviewed plan

```
wiki-weaver reweave --wiki ./corpus
```

This applies the plan the earlier `--dry-run` wrote. It refuses to run without
a reviewed plan (exit 2).

### One-step (plan and apply, unreviewed)

```
wiki-weaver reweave --wiki ./corpus --yes
```

Plans and applies in one run. Skips the review step.

### Discard a plan and replan

```
wiki-weaver reweave --wiki ./corpus --dry-run --replan
```

`--replan` discards the pending plan and plans again. It requires either
`--dry-run` (plan for review) or `--yes` (plan and apply).

### Other flags

- `--sources` passes source text to the builder (without it, quotes are
  checked against the wiki's own citations).
- `--previous-lens FILE` names the lens the wiki was built under, when
  `--mark-applied` was not run and there is no `.wiki/reweave/` state.

---

## How it works

```
lens.md + lens/corrections/ vs .wiki/reweave/ (last applied)
  -> detect (code, per planner) -> plan (MODEL, one call per planner)
     -> plan check (code) -> plan.json + plan.md         [--dry-run stops here]
  -> per item: gather (code) -> build | edit (MODEL) -> verify (code)
       -> commit page, index line, log entry, history note
       | once more with findings | hold
  -> lint delta (code) -> record applied (code) -> result.json
```

### Planners

Planners are pluggable (`Planner`, `PLANNERS` in `wiki_weaver/reweave.py`). A
planner detects what changed since the last applied state, gives the plan model
its instructions (a file in `wiki_weaver/data/reweave/`), and checks the items
it gets back. Shipped planners:

- **`lens`**: compares `lens.md` to `lens.applied.md` by sha256. Produces
  `create` items for pages the new lens calls for that the wiki lacks, and
  `edit` items for text the lens change makes wrong.
- **`corrections`**: compares `lens/corrections/*.md` to the applied set. Each
  new or changed correction file is a trigger.

Not built yet: feedback-driven and scheduled ("dreaming") planners.

### Plan items

| Kind | Meaning |
|---|---|
| `create` | A page the lens calls for that the wiki lacks. Carries `slug`, `type`, `title`, `because` (the lens line, verbatim), `patterns` (regexes), `notes`. |
| `edit` | Text on existing pages that a lens change or correction makes wrong. Carries `trigger`, `instruction`, `patterns`, optional `pages` bound. Split into parts of at most 40 pages and 150,000 characters of matched text; each part is its own item. |

An edit item matching more than 200 pages is refused as too broad.

### Build and verify

For a **create**, the engine gathers material from the wiki in date order
(`material.txt`, one `# YYYY-MM` heading per month), builds the page from
it, and verifies: every body line of a new page must carry a cited source
reference; cited files must exist in `_sources/`; quotes must appear in the
source's text; lint must introduce no new errors; and the page must cite
material from every month holding at least 10% of its references (sent back
once, then reported). A create item in a job without `_sources/` is refused
(its quotes could not be checked).

For an **edit**, the editor reads the matching lines and writes a replacement
or a keep (`{page, line, keep, why}`) for each. A matching line left without
a decision goes back to the editor once, then is listed as undecided. An edit
may shrink a page by at most 15% or 500 characters (whichever is more) and
grow it by at most 10% or 800 characters. A replacement that gives a line new
words needs a citation on that line.

An item that fails verification gets one more attempt with the findings. A
second failure reverts its writes and marks it `failed`; other items go on.

### Apply, journal and recovery

Reweave takes `.wiki/ingest.lock` for its entire run, so it cannot run during
an ingest (exit 75 if the lock is held). Every page write is journalled: on an
engine stop, an error or SIGTERM the CLI stops the engine's process group and
recovers the item in flight from its journal before it exits, so the corpus
carries no half-written item.

Each applied item commits: the page, an `index.md` line (for creates), a
`log.md` entry, and a history note in `lens/corrections/`. The lens and
corrections are marked applied only when every item is `applied` or `skipped`.

---

## Guarantees

- **Never edits `history/` or `_sources/`.** Both are treated as immutable.
- **Per-item failure leaves no mess.** A failed item's writes are reverted;
  other items proceed.
- **Idempotent.** A re-run after a complete apply exits 3 (nothing to do).
- **Refused runs make no commit.** A plan that cannot be applied (corrupt,
  stale, wrong statuses, paths outside the wiki) exits 2 and changes nothing.
  Refusals are decided before the run touches the wiki.
- **Near-duplicate pages refused.** A create whose slug or title shares a
  name token with an existing page is flagged by plan check.
- **New pages only when a lens line calls for one.** A create item carries the
  lens line (`because`) that asks for it.

---

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Plan applied and recorded (`baseline_advanced` true); or a plan written by `--dry-run`; or the baseline marked by `--mark-applied`. |
| 1 | Infrastructure error, preflight failure, a wiki that is not whole (index.md links to pages not on disk), an engine stop, or an interruption (the item in flight is reverted first). |
| 2 | Usage error, no baseline, or a plan that cannot be applied (corrupt JSON, stale, invalid statuses, paths outside the wiki). Nothing applied, nothing planned in its place. |
| 3 | Nothing to do: the wiki is in line with its lens and corrections. |
| 4 | Blocked: new lint errors since the plan was made hold the baseline until they are fixed. A re-run compares against the same baseline findings. |
| 5 | Items attempted, none applied. |
| 6 | Partial: some items applied, others failed or left pending. The baseline holds. |
| 75 | Another run holds `.wiki/ingest.lock`. |

*Source: `wiki_weaver/result.py` exit constants, `wiki_weaver/cli.py`
`REWEAVE_EXIT` map, `contracts/cli-surface.v1.md` reweave clause.*

## `result.json` and `last-reweave.json`

Each run writes `.wiki/runs/reweave-<ts>/result.json` and copies it to
`.wiki/last-reweave.json` (which travels with the corpus; `.wiki/runs/` does
not). Key fields:

| Field | Meaning |
|---|---|
| `outcome` | `applied`, `partial`, `failed`, `blocked`, `errored`, `nothing to do`, `planned`, `marked` |
| `reason` | One sentence: why the run ended as it did. |
| `warnings[]` | What a person should look at, though the run did what it could. |
| `exit_code` | The exit code the CLI returned. |
| `failed[]` | Items that failed, with `source` and `reason`. |
| `baseline_advanced` | `true` only when the plan is fully applied and recorded. |

**Gate on `last-reweave.json`, not on the exit code.** The wiki is in line
with its lens only when `status` is `final`, `outcome` is `applied`,
`baseline_advanced` is `true`, and `failed[]` is empty.

`last-reweave.json` holds `status: "in_progress"` (with `verdict` null and
`outcome` `"in progress"`) from the moment the engine starts until the run
ends. A lingering `in_progress` means a run never finished (killed outright
before it could record an end).

---

## Correction file format

A standing correction is one markdown file in `lens/corrections/`, in a light
format:

```
What's wrong: <the error, as a reader sees it>
Fix: <what the pages should say, or stop saying>
Why: <reason; who decided, when>
Pages: <optional: page files, comma-separated>
Scope: <optional: free text, e.g. "person pages", "source pages from October">
```

Labels are matched case-insensitively at line start. A label's text runs to the
next label or a blank line; other lines are notes. A file with no labels is
taken as free-form and read whole. A correction with no `Why:` is flagged, not
refused. A correction's `Pages:` bounds its edit items at plan time and on load.

Every later brief and writer reads standing corrections, so they stay short.
Removing a correction undoes nothing on the pages.

*Source: `contracts/corpus-package.v1.md` clause 11,
`design/plans/2026-12-04-reweave-design.md` §3.2.*

---

## State files

| Path | Purpose |
|---|---|
| `.wiki/reweave/applied.json` | Lens sha the wiki is in line with; each applied correction's sha; one row per completed plan. |
| `.wiki/reweave/lens.applied.md` | The lens text the wiki was last brought in line with. |
| `.wiki/reweave/plan.json` | The pending plan (version 2: carries its lint baseline). |
| `.wiki/reweave/plan.md` | Human-readable rendering of the plan. |
| `.wiki/last-reweave.json` | The latest run's `result.json` (travels with the corpus). |
| `log.md` | Each applied item appends a dated entry. |

`.wiki/reweave/` travels with the corpus. Without it, the next reweave stops
(exit 2) until `--mark-applied`.

---

## Known limits

1. **A page-type lens change only reaches new pages and pages new sources
   touch.** The planner puts a structure-only change under `no_change`; no edit
   item can add a heading. Existing pages get the new structure when they are
   next rebuilt or when a source touching them is ingested.
2. **Not built yet: feedback-driven and scheduled ("dreaming") triggers.**
   These are later planners on the same pluggable core (§12 of the design doc).
3. **An edit over more than 200 pages is refused.** A wiki-wide correction
   needs several items or scopes.
4. **Builder variance.** Two builds from the same inputs can differ in which
   older facts the builder includes, particularly on pages whose material spans
   many months.

---

## Code pointers

| What | Where |
|---|---|
| Core logic, planners, plan items | `wiki_weaver/reweave.py` |
| Pipeline steps (journal, commit, route) | `wiki_weaver/reweave_steps.py` |
| CLI verb and result assembly | `wiki_weaver/cli.py` `cmd_reweave`, `_reweave_locked` |
| Exit codes | `wiki_weaver/result.py` |
| Planner instructions | `wiki_weaver/data/reweave/*.md` |
| Pipeline graph | `pipeline/reweave.dot` |
| Contracts | `contracts/cli-surface.v1.md` (reweave clause), `contracts/corpus-package.v1.md` (clause 10, 11) |
| Design doc | `design/plans/2026-12-04-reweave-design.md` (read "Changes 2026-12-07" at top) |
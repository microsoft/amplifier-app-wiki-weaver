# Reweave

Every wiki follows a lens (`lens.md`): a document that says what pages to write
and how to write them. Corrections (`lens/corrections/*.md`) are standing fixes
that every new page follows. When you change the lens or add a correction, new
pages pick it up right away, but pages already written stay as they were.
Reweave brings those old pages in line with the change, without re-ingesting
any sources.

It works only from what the wiki already holds. It never touches your source
files or history files. When it is done, the wiki reads as though the lens had
always said what it says now.

## How the cycle works

You edit the lens (or add a correction), then ingest notices and tells you a
reweave is suggested. You run the reweave, and the wiki is back in line.

```mermaid
flowchart LR
    A["Edit lens or<br>add correction"] --> B["Run ingest"]
    B --> C["Ingest says:<br>reweave suggested"]
    C --> D["Run reweave"]
    D --> E["Wiki is in line<br>(new lens recorded)"]
    E -.->|"next lens change"| A
```

A single reweave run makes one plan, then works through it in batches of up to
25 items. Each page is built or edited, then checked, then saved. Only when
every item is done does it record the new lens as the one the wiki follows.

```mermaid
flowchart LR
    P["Make the plan<br>(once)"] --> B["Build or edit<br>a page"]
    B --> C["Check it"]
    C --> S["Save the page"]
    S -.->|"more items left"| B
    S --> R["All done:<br>record the new lens"]
```

## Lens edits and corrections

Reweave responds to two kinds of change:

| Change | Use it to | Example |
|---|---|---|
| Edit `lens.md` | Change what the wiki covers | Add the full team list, so every team member gets a page |
| Add a correction | Fix one specific mistake | "The wiki says Alex Kim and Alex Park are the same person. They are not." |

A correction is a short file in `lens/corrections/`:

```
What's wrong: Some pages treat Alex Kim and Alex Park as one person.
Fix: They are different people. Keep their work apart.
Why: Confirmed by the team lead.
Pages: (optional) the pages to fix
```

Ingest reads every correction each time it writes, so new pages follow it. But
pages already written keep the mistake until you run a reweave. One reweave
finds the mistake wherever it appears on existing pages and fixes it, with a
citation for each change. The full format is in
[Correction file format](#correction-file-format).

## Running a reweave

### In Resolve

In Resolve, a reweave is **one job** (`verb: reweave`). It plans the work and
applies it in the same run, with no review step. The plan it applied comes back
with the wiki as `reweave_plan.md`.

If a job ends `partial`, run another -- it plans what is left. If it ends
`blocked`, fix the new lint errors first (the result lists them as `lint_new`),
then run again. Don't just retry: the next job would treat those errors as old.
Keep the wiki from before the job so you can go back if needed.

### At the command line

Preview first, then apply:

```
# 1. See what the reweave would do (no pages are changed)
wiki-weaver reweave --wiki ./corpus --dry-run

# 2. Read .wiki/reweave/plan.md -- skip items by setting status to "skipped" in plan.json

# 3. Apply the reviewed plan
wiki-weaver reweave --wiki ./corpus
```

Or plan and apply in one step (no review):

```
wiki-weaver reweave --wiki ./corpus --yes
```

To discard a pending plan and start over, add `--replan`:

```
wiki-weaver reweave --wiki ./corpus --dry-run --replan
```

## What it will and won't do

**Will:**

- Create pages the lens now calls for that the wiki does not have yet.
- Edit lines on existing pages that the lens change or correction makes wrong.
- Check that every new line is cited, that quotes appear in sources, and that
  no new lint errors are introduced.
- Record the new lens as the baseline once everything is applied.

**Won't:**

- Touch `history/` or `_sources/` -- both are treated as read-only.
- Re-ingest sources. It works only from the wiki's existing pages and
  citations.
- Run while an ingest is in progress. It stops at once with exit 75 instead of
  waiting, so run it between ingests.
- Rewrite or reshape pages. It adds pages and fixes lines; it does not add or
  remove headings, and it does not rewrite a page around a new emphasis. Each
  edit is small: a page may shrink by at most 15% (or 500 characters) and grow
  by at most 10% (or 800 characters).
  - If the lens changes how pages are laid out, existing pages pick it up only
    when new sources about them are ingested.
  - If the lens changes the wiki's mission or focus, reweave fixes lines the
    change makes wrong and adds pages it calls for, but pages keep their
    existing emphasis. For a full reframe, rebuild the wiki.

## If something goes wrong

- **Undo:** keep the wiki from before the reweave. Restore it to go back.
  You can also add a correction to reverse a specific change.
- **Blocked (exit 4):** new lint errors appeared (listed as `lint_new` in the
  result). Fix them first, then run again.
- **Partial (exit 6):** some items were applied, others failed. Run again --
  the next run picks up where this one left off.
- **Nothing happened (exit 3):** the wiki is already in line. There is nothing
  to do.
- **Cost:** each new page costs roughly $1.30 and takes about 5 minutes. A run
  stops after 4 batches (100 items, about $130) as a cost guard. To allow more,
  raise `MAX_PASSES` in `wiki_weaver/reweave.py` and redeploy.

## Glossary

| Term | Meaning |
|---|---|
| Baseline | The saved copy of the lens and corrections that the wiki is currently in line with (stored in `.wiki/reweave/`). |
| Plan | The list of pages to create or edit, produced by comparing the current lens with the baseline. |
| Item | One entry in the plan: either a page to create or a set of lines to edit. |
| Pass (batch) | Up to 25 items worked in one go. A reweave makes as many passes as it needs, up to 4 (the cost guard). |

---

## Reference

Everything below is the full reference for operators and maintainers.

---

### When to use it

- The lens changed and you want the wiki to reflect the change. Example: a page
  type gained a section, or the team list grew.
- A standing correction was added (`lens/corrections/*.md`) and you want it
  applied to existing pages. Example: a stale remark appears on many pages.
- In both cases the wiki already has pages and sources; you do not want to
  re-ingest. Reweave reads what the wiki already holds and writes only the
  pages the change touches.

`wiki-weaver ingest` tells you when either has happened: its result says
`reweave_suggested`.

---

### How ingest tracks the lens

Ingest starts tracking the lens, you edit the lens, ingest says a reweave is
suggested, and you plan it, read the plan and apply it.

#### Ingest starts tracking

There is nothing to set up. The first `wiki-weaver ingest` of a wiki saves the
`lens.md` and `lens/corrections/` it finds as the **baseline** (the saved copy
of the lens the wiki is in line with). It writes them to `.wiki/reweave/`
(`applied.json` and `lens.applied.md`), commits that, and says
`lens_tracking_started: true` in its result. No model call.

- **A new wiki** gets its baseline just before its first source is woven. Until
  then, edit the lens as you like.
- **An existing wiki** gets it at its next ingest, even one with nothing to
  ingest. **Let that ingest run before you change anything.** A lens edit or a
  correction it finds already there is taken as applied: it is never flagged, and
  `reweave` says there is nothing to do. To plan one anyway, name the old lens
  with `--previous-lens` (below), or edit the correction file so that it counts as
  changed.
- **Ingest never changes a baseline that exists.** Only a fully applied plan or
  `--mark-applied` does.
- **A refused ingest records nothing** (no lens, no API key, a failed recovery,
  an unknown `--source`). One that gets past that and then holds its sources,
  fails or is stopped keeps the baseline it recorded.

#### Make your change

Edit `lens.md`, or add or change a file in `lens/corrections/`.

#### Ingest says a reweave is suggested

Every ingest from then on reports this in its `result.json`, in
`.wiki/last-run.json`, and on stderr:

```json
"lens_tracking_started": false,
"reweave_suggested": true,
"reweave_reasons": [
  "lens.md changed since the wiki was last brought in line",
  "new correction: 2026-12-28 silence.md"
]
```

The third kind of reason is `changed correction: <file>`. Removing a correction
is not a reason, because it undoes nothing. The comparison is by sha256: no model
call, no cost, and no effect on the run's verdict or exit code.

This is advice. You can run `reweave` without waiting for an ingest: it finds the
same changes itself.

---

### Command-line reference

#### Plan it (preview)

```
wiki-weaver reweave --wiki ./corpus --dry-run
```

This compares the lens and corrections to the baseline, calls the model once per
planner that has triggers, and writes the plan to `.wiki/reweave/plan.json` and
`.wiki/reweave/plan.md`. It commits these two files and exits 0. No page is
changed.

Read `plan.md`. It lists every item (create or edit), its trigger, what it will
do, and why. You can set an item's status to `skipped` in `plan.json` to
exclude it; a skipped item is never applied. An ingest in between leaves the plan
as it is.

#### Apply the reviewed plan

```
wiki-weaver reweave --wiki ./corpus
```

This applies the plan the earlier `--dry-run` wrote. It refuses to run without
a reviewed plan (exit 2). When every item is applied or skipped and lint finds
no new error, the baseline moves to the new lens and corrections, and ingest
stops suggesting a reweave.

One run finishes the plan, however long it is: see [Long plans](#long-plans).

#### One step (plan and apply without review)

```
wiki-weaver reweave --wiki ./corpus --yes
```

Plans and applies in one run. Skips the review step. If a plan is already
pending, `--yes` applies that one as it stands; add `--replan` to plan fresh.

#### Discard a plan and replan

```
wiki-weaver reweave --wiki ./corpus --dry-run --replan
```

`--replan` discards the pending plan and plans again. It requires either
`--dry-run` (plan for review) or `--yes` (plan and apply).

#### In Resolve (full details)

In Resolve a reweave is **one job that plans and applies**. The weaver resolver
runs:

```
wiki-weaver reweave --wiki <corpus> --yes --replan
```

- **There is no review step.** The plan the run applied comes back with the wiki,
  as `.wiki/reweave/plan.md` and as an output file, `reweave_plan.md`.
- **`--replan` makes every job plan from scratch.** A plan already in the corpus,
  such as one from a `--dry-run`, is discarded, along with any `skipped` in it.
- **One job applies the whole plan,** however long: see [Long plans](#long-plans).
  Run no ingest on the same wiki until it ends.
- **If a job ends `partial`, run another.** It plans what is left. If it ends
  `blocked`, fix the lint errors first: the discarded plan held the list of new
  ones, so the next job takes them as old.
- **Keep the wiki from before the job,** to go back to if you do not like the
  result.

Reviewing first (`--dry-run`, then apply) remains an option at the command line.

#### Long plans

A run works through its plan in **passes** (batches) of at most 25 items,
because the engine limits the steps of one pipeline run. While items are left
it starts the next pass on its own, on the same plan and under the same lock,
and never plans again. It ends when:

- **every item has been tried** -- the normal end;
- **a pass applied nothing** -- when all items in a pass failed, the next ones
  would most likely fail too, and each costs up to two model calls;
- **it has made 4 passes** (100 items, roughly $130) -- a cost guard so a
  broken run cannot spend without limit. To allow more for a deliberately large
  lens change, raise `MAX_PASSES` in `wiki_weaver/reweave.py` and redeploy.

The last two can leave items `pending`. `warnings[]` then says how many and why,
and the baseline holds. After the ceiling, run again (or raise `MAX_PASSES`
first). After a pass that applied nothing, fix the cause first: the next run
starts with the same items.

An item is tried once per run: one that fails waits for the next run, whichever
pass it was in. An engine stop or an interruption ends the run in any pass, as
described in [Apply, journal and recovery](#apply-journal-and-recovery).

**A long plan takes proportionally longer:** about $1.30 and 5 minutes per new
page, as an order of magnitude. Thirty new pages take about two and a half
hours and $40. Until it ends the wiki is locked, so an ingest of it exits 75.

#### Set the baseline by hand

```
wiki-weaver reweave --wiki ./corpus --mark-applied
```

A manual override; the normal flow does not need it. It records the current
`lens.md` and `lens/corrections/` as applied, whether or not the pages match
them. Use it after making the change on the pages by hand, or to dismiss a
suggestion you will not act on. It discards a pending plan, makes no model call,
changes no page, and exits 0. `--mark-applied` takes no other reweave flag.

`reweave` on an empty wiki (no pages) does the same by itself and exits 3.

#### Other flags

- `--sources` passes source text to the builder (without it, quotes are
  checked against the wiki's own citations).
- `--previous-lens FILE` compares the lens with FILE instead of the baseline.
  Use it for a lens edited before tracking started; FILE is the lens the wiki was
  built under.

---

### How it works inside

```
lens.md + lens/corrections/ vs .wiki/reweave/ (baseline)
  -> detect (code, per planner) -> plan (MODEL, one call per planner)
     -> plan check (code) -> plan.json + plan.md         [--dry-run stops here]
  -> per item: gather (code) -> build | edit (MODEL) -> verify (code)
       -> commit page, index line, log entry, history note
       | once more with findings | hold
  -> lint delta (code) -> record applied (code)     [another pass while items are left]
  -> result.json
```

#### Planners

Planners are pluggable (`Planner`, `PLANNERS` in `wiki_weaver/reweave.py`). A
planner detects what changed since the baseline, gives the plan model its
instructions (a file in `wiki_weaver/data/reweave/`), and checks the items it
gets back. Shipped planners:

- **`lens`**: compares `lens.md` to the saved copy by sha256. Produces `create`
  items for pages the new lens calls for that the wiki lacks, and `edit` items
  for text the lens change makes wrong.
- **`corrections`**: compares `lens/corrections/*.md` to the applied set. Each
  new or changed correction file is a trigger.

Not built yet: feedback-driven and scheduled ("dreaming") planners.

#### Plan items

| Kind | Meaning |
|---|---|
| `create` | A page the lens calls for that the wiki lacks. Carries `slug`, `type`, `title`, `because` (the lens line, verbatim), `patterns` (regexes), `notes`. |
| `edit` | Text on existing pages that a lens change or correction makes wrong. Carries `trigger`, `instruction`, `patterns`, optional `pages` bound. Split into parts of at most 40 pages and 150,000 characters of matched text; each part is its own item. |

An edit item matching more than 200 pages is refused as too broad.

#### Build and verify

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

#### Apply, journal and recovery

Reweave takes `.wiki/ingest.lock` for its entire run, so it cannot run during
an ingest (exit 75 if the lock is held). Every page write is journalled: on an
engine stop, an error, or SIGTERM the CLI stops the engine's process group and
recovers the item in flight from its journal before it exits, so the wiki
carries no half-written item.

Each applied item commits: the page, an `index.md` line (for creates), a
`log.md` entry, and a history note in `lens/corrections/`. The lens and
corrections are marked applied only when every item is `applied` or `skipped`.

---

### Guarantees

- **Never edits `history/` or `_sources/`.** Both are treated as read-only.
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

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Plan applied and recorded (`baseline_advanced` true); or a plan written by `--dry-run`; or the baseline marked by `--mark-applied`. |
| 1 | Infrastructure error, preflight failure, a wiki that is not whole (index.md links to pages not on disk), an engine stop, or an interruption (the item in flight is reverted first). |
| 2 | Usage error, no baseline (run an ingest first, or `--mark-applied`), or a plan that cannot be applied (corrupt JSON, stale, invalid statuses, paths outside the wiki). Nothing applied, nothing planned in its place. |
| 3 | Nothing to do: the wiki is in line with its lens and corrections. |
| 4 | Blocked: new lint errors since the plan was made hold the baseline until they are fixed. A re-run compares against the same baseline findings. |
| 5 | Items attempted, none applied. |
| 6 | Partial: some items applied, others failed or left pending. The baseline holds. |
| 75 | Another run holds `.wiki/ingest.lock`. |

*Source: `wiki_weaver/result.py` exit constants, `wiki_weaver/cli.py`
`REWEAVE_EXIT` map, `contracts/cli-surface.v1.md` reweave clause.*

### Result files

Each run writes `.wiki/runs/reweave-<ts>/result.json` and copies it to
`.wiki/last-reweave.json` (which travels with the wiki; `.wiki/runs/` does
not). Key fields:

| Field | Meaning |
|---|---|
| `outcome` | `applied`, `partial`, `failed`, `blocked`, `errored`, `nothing to do`, `planned`, `marked` |
| `reason` | One sentence: why the run ended as it did. |
| `warnings[]` | What a person should look at, though the run did what it could. |
| `exit_code` | The exit code the CLI returned. |
| `items` | The plan's items by status: `applied`, `failed`, `skipped`, `pending`, and how many plan check `dropped`. |
| `passes` | How many passes the run made: 1 for a `--dry-run`, 0 when nothing had to run. |
| `failed[]` | Items that failed, with `source` and `reason`. |
| `baseline_advanced` | `true` only when the plan is fully applied and recorded. |

There is one record per run, however many passes it made: `counts`, `sources[]`,
`failed[]`, `model_calls` and `tokens` cover them all.

**Gate on `last-reweave.json`, not on the exit code.** The wiki is in line
with its lens only when `status` is `final`, `outcome` is `applied`,
`baseline_advanced` is `true`, and `failed[]` is empty.

`last-reweave.json` holds `status: "in_progress"` (with `verdict` null and
`outcome` `"in progress"`) from the moment the engine starts until the run
ends. Each new pass brings its counts up to date. A lingering `in_progress`
means a run never finished (killed before it could record an end).

---

### Correction file format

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
refused. A correction's `Pages:` limits its edit items at plan time and on load.

Every later brief and writer reads standing corrections, so they stay short.
Removing a correction undoes nothing on the pages.

*Source: `contracts/corpus-package.v1.md` clause 11,
`design/plans/2026-12-04-reweave-design.md` section 3.2.*

---

### State files

| Path | Purpose |
|---|---|
| `.wiki/reweave/applied.json` | Baseline: the lens sha the wiki is in line with and each applied correction's sha, with one history row per baseline recorded (`ingest-start`, `mark-applied`) or plan completed (`plan`). |
| `.wiki/reweave/lens.applied.md` | Baseline: the lens text the wiki was last brought in line with. |
| `.wiki/reweave/plan.json` | The pending plan (version 2: carries its lint baseline). |
| `.wiki/reweave/plan.md` | Human-readable rendering of the plan. |
| `.wiki/last-reweave.json` | The latest run's `result.json` (travels with the wiki). |
| `log.md` | Each applied item appends a dated entry. |

`.wiki/reweave/` travels with the wiki. **Send it with every job.** An ingest job
that arrives without it starts tracking again from the lens it carries, so a lens
edited between two jobs is never flagged. If job after job says
`lens_tracking_started: true`, this is why. A reweave without it stops (exit 2).

---

### Known limits

1. **A page-type lens change only reaches new pages and pages new sources
   touch.** The planner puts a structure-only change under `no_change`; no edit
   item can add a heading. Existing pages get the new structure when they are
   next rebuilt or when a source touching them is ingested.
2. **Not built yet: feedback-driven and scheduled ("dreaming") triggers.**
   These are later planners on the same pluggable core (section 12 of the design
   doc).
3. **An edit over more than 200 pages is refused.** A wiki-wide correction
   needs several items or scopes.
4. **Builder variance.** Two builds from the same inputs can differ in which
   older facts the builder includes, particularly on pages whose material spans
   many months.
5. **A new wiki can be flagged with nothing to do.** If its first ingest held
   every source, no page was built, but the baseline was recorded. Edit the lens
   after that and ingest suggests a reweave. `--mark-applied` clears it.

---

### Code pointers

| What | Where |
|---|---|
| Core logic, planners, plan items | `wiki_weaver/reweave.py` |
| Pipeline steps (journal, commit, route) | `wiki_weaver/reweave_steps.py` |
| CLI verb and result assembly | `wiki_weaver/cli.py` `cmd_reweave`, `_reweave_locked` |
| Passes: the loop, when it ends, the limits | `wiki_weaver/cli.py` `_reweave_locked`, `_left_for_another_pass`; `wiki_weaver/reweave.py` `MAX_ITEMS_PER_RUN`, `MAX_PASSES`, `items_left` |
| Ingest's baseline and suggestion | `wiki_weaver/cli.py` `_start_lens_tracking`, `_lens_changes`; `wiki_weaver/reweave.py` `mark_applied`, `changed_since_baseline` |
| Exit codes | `wiki_weaver/result.py` |
| Planner instructions | `wiki_weaver/data/reweave/*.md` |
| Pipeline graph | `pipeline/reweave.dot` |
| Contracts | `contracts/cli-surface.v1.md` (clause 13, reweave clause), `contracts/corpus-package.v1.md` (clause 10, 11) |
| Design doc | `design/plans/2026-12-04-reweave-design.md` (read "Changes 2026-12-07" at top) |
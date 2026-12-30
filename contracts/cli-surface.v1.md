# CLI Surface Contract — v1 (DRAFT)

**Who builds against this:** the weaver resolver, which runs `wiki-weaver` in Resolve
for both the Team Pulse wiki pipeline (it reads the exit code and cross-checks it) and
RepoWeaver's repo pipelines (it ignores the exit code); RepoWeaver, a separate app that
drives WikiWeaver from its own CLI and its own Resolve pipelines and imports the path
helpers on load; and Team Pulse's ask path, which reads `ask --json`. The kit is
`tests/test_contract_cli.py` in this repository, one test per assert.

## What it looks like

A caller sees one command and a handful of verbs, and never learns what runs underneath.

```
$ wiki-weaver --version
wiki-weaver 2026.10.02-1a2b3c4
$ wiki-weaver init ./corpus --plain
$ wiki-weaver ingest --wiki ./corpus --max-cycles 4 --limit 10
$ wiki-weaver ask "Who owns the release checklist?" --wiki ./corpus --json
{"answer": "…", "pages_used": ["release-process.md"], "refused": false}
```

## Purpose

Team Pulse and RepoWeaver were written against this surface. If a verb, flag, output
shape or exit code moves, they break in someone else's job, often silently. This
contract fixes what callers touch so the engine can change freely underneath.

## Core (the teeth)

1. **One command, `wiki-weaver`, with the verbs `doctor`, `init`, `ingest`, `ask`,
   `build-dashboard` and `update`, plus `--version`.** Renaming one breaks callers.
2. **These flags are accepted with these meanings:** `init <dir> --plain`;
   `ingest --wiki <dir>`, `--max-cycles <n>`, `--limit <n>`, and `--source <file>` to
   retry one source; `ask <question> --wiki <dir> --json`; `build-dashboard <corpus>
   --out <file> --group-by <field> --group-link-template <t> --theme <path>`.
   RepoWeaver passes every one of them.
3. **`ask --json` prints exactly one JSON object on stdout:** `answer` (text),
   `pages_used` (a list of page names) and `refused` (true or false). Anything else on
   stdout breaks the caller's parse.
4. **`--version` prints `wiki-weaver YYYY.MM.DD-<sha>` and exits 0.** The sha is 7 to
   40 hex characters. Callers record it to tie an output to the build that made it.
5. **`init` on an existing wiki leaves it intact.** The resolver runs `init` on every
   job; a wiki that `init` rewrites is a wiki lost every run.
6. **`init` with neither `--purpose` nor `--plain`, run non-interactively, behaves as
   `--plain`.** The resolver runs `init` in a container with nobody to interview. A plain
   init still runs the engine for scaffolding, and needs provider credentials when the
   engine is present.
7. **`wiki_weaver.lib` exports five path helpers:** `wiki_inbox`, `wiki_sources`,
   `wiki_failed`, `wiki_ledger`, `wiki_dashboard`, returning `_inbox`, `_sources`,
   `.wiki/failed`, `.wiki/.processed.jsonl` and `.wiki/dashboard` under the corpus.
   RepoWeaver imports them on load, so a missing one fails every RepoWeaver command,
   `doctor` included. Importing them needs no API key and no model runtime.
8. **One `ingest` invocation writes exactly one `.wiki/runs/ingest-<ts>/` directory
   holding one aggregate `result.json`, however many internal passes it takes.** The
   resolver reads only the newest file; a second directory per run hides the outcome.
9. **`--limit <n>` caps how many sources one invocation ingests; `--max-cycles <n>` is
   accepted, recorded in `result.json`, and changes nothing.** It was the old
   per-source retry budget. RepoWeaver passes about 4; reading it as a source cap would
   silently ingest four sources a run.
10. **`ingest` exit codes mean one thing each:** 0 — at least one source converged and
    none blocked or errored; 1 — infrastructure error, missing wiki directory, or failed
    preflight; 2 — usage error, including an invalid `--limit`; 3 — nothing to do
    (empty inbox or only already-ingested duplicates); 4 — gate-blocked; 5 — sources
    attempted, none converged; 75 — another ingest already holds this wiki, try later.
    *Evidence: `wiki_weaver/run_result.py:112-125` (0/1/3/4/5 and the verdict map);
    `wiki_weaver/lib.py:1095` (missing directory → 1); `wiki_weaver/cli.py:90`
    (preflight → 1); `wiki_weaver/cli.py:124` (invalid `--limit` → 2);
    `wiki_weaver/cli.py:133` with `wiki_weaver/schedule.py:38` (lock held → 75).*
11. **The command reads and writes only the corpus directory it is pointed at,** so a
    resolver can ship the wiki in and out as a tarball.
12. **`result.json` says what ran and why anything did not.** It carries
    `wiki_weaver_version` (the `--version` string), `status`, `verdict`, `counts`;
    `failed[]` entries with `source`, `reason`, a `failure_kind` from one closed set
    (`oversized`, `oversized_context`, `empty_source`, `checks_failed`, `model_timeout`,
    `model_auth_error`, `model_provider_error`, `model_connection_error`,
    `model_step_failed`, `unknown`) and `errors[]`, the full list behind `reason` — every
    check finding for a `checks_failed` hold, the single cause otherwise — capped at 50
    entries, while `reason` stays a short summary (`checks failed twice: a; b; c (+3
    more)`); and `errored[]` entries, which are run-level, not sources, with `kind`
    (`preflight`, `recovery`, `usage`, `engine`, `interrupted`) and `reason`. A model
    step's `reason` carries the provider's cause, e.g.
    `write: model step failed — HTTP 401 authentication`; `model_step_failed` means the
    engine recorded no usable cause. While a run is in progress the same file (status
    `in_progress`) is rewritten after every source — counts, `failed[]`, `sources[]` — not
    only when a batch ends. This record reaches Resolve's completion payload verbatim, and
    the engine's logs do not leave the container.
13. **`result.json` says when a `reweave` is suggested, and that never changes how the run is
    judged.** Every ingest result, `.wiki/last-run.json` included, carries three fields:
    - `reweave_suggested` (true or false): `lens.md`, or a file in `lens/corrections/`, is not
      what it was when the wiki was last brought in line (the baseline in `.wiki/reweave/`,
      corpus-package clause 10). It is compared by sha256, with no model call, and is true on
      every ingest until a `reweave` plan is fully applied, `reweave --mark-applied` is run,
      or the change is taken back.
    - `reweave_reasons` (a list of strings, empty when that is false): `lens.md changed since
      the wiki was last brought in line`, `new correction: <file>`, `changed correction:
      <file>`. A removed correction is no reason: removing one undoes nothing.
    - `lens_tracking_started` (true or false): the wiki had no baseline and this run recorded
      one, the lens and corrections as they are now. `reweave_suggested` is then false.

    `verdict`, `counts`, `errored[]`, `failed[]` and the exit code are the same with or without
    them. A refused run records no baseline; one refused at `preflight` or `recovery` compares
    nothing either, so it says false. In Resolve, the weaver resolver passes all three on in its
    `resolver:completed` payload (from amplifier-resolver-weaver's reweave change); they are also
    in `.wiki/last-run.json` in the returned corpus.

## What v1 deliberately does NOT freeze

- The `feedback` verb and its flags — promoted when an upstream app or Team Pulse calls it.
- The `reweave` verb — promoted, as one clause, when Team Pulse's job calls it. Today:
  `reweave --wiki <dir> [--dry-run] [--yes] [--sources] [--replan] [--mark-applied]
  [--previous-lens FILE]`; it holds the ingest lock. A run applies only the plan an earlier
  `--dry-run` wrote to `.wiki/reweave/plan.json`, as reviewed (an item set to `skipped` is
  never applied); `--yes` plans and applies in one run; `--replan`, with `--dry-run` or
  `--yes`, discards a pending plan. A `plan.json` that does not parse or validate (a status
  other than pending, applied, failed or skipped; a path outside the wiki), a plan made for
  another lens or other corrections, or a run with no plan to apply stops with exit 2 and
  changes nothing; nothing is ever planned in a plan's place without `--replan`. A create item
  in a job without `_sources/` is refused (its quotes could not be checked; edits that add no
  quote go on). One run finishes the plan, however long it is: it works in passes of at most 25
  items, on the one plan and under the one lock, and starts the next by itself. Unless it is
  stopped, it leaves items pending only when a pass applies nothing or after `MAX_PASSES` (4) passes, a cost guard of 100 items that maintainers can raise. A long
  plan takes proportionally longer: about $1.30 and 5 minutes per new page, as an order of
  magnitude. Exit codes: 0 the plan is applied and recorded (the baseline advanced), a plan
  written by `--dry-run`, or the baseline marked; 1 infrastructure, preflight, a wiki that is
  not whole, an engine stop or an interruption (the item in flight is reverted first); 2 usage,
  no baseline (an `ingest` records one, or `--mark-applied` by hand), or a plan that cannot be
  applied; 3 nothing to do; 4 blocked: new lint errors
  since the plan was made hold the baseline until they are fixed (a re-run compares against
  the same findings); 5 items attempted, none applied; 6 partial: some items applied, others
  failed or left pending, the baseline holds; 75 locked. One
  `.wiki/runs/reweave-<ts>/result.json` per invocation in clause 12's shape plus
  `kind: "reweave"`, `outcome` (`applied`, `partial`, `failed`, `blocked`, `errored`,
  `nothing to do`, `planned`, `marked`), `reason` (one sentence; for `errored`,
  `errored[0].reason`), `warnings[]`, `exit_code`, `trigger`, `plan_id`, `items`, `passes`,
  `pages_created`, `pages_edited`, `history_notes`, `baseline_advanced` and `lint` (a lint
  hold is the run's one `blocked[]` entry, kind `lint`, its `reason` naming the first new
  error; an `engine` entry in `errored[]` names the step that stopped and why), copied to
  `.wiki/last-reweave.json`, which holds the run's record at `status: in_progress` (`verdict`
  null) from the moment its engine starts until the run ends, its counts brought up to date by
  each new pass. The record is the whole run's, over all its passes. A caller gates on that file,
  not on the exit code: the wiki is in line with its lens only when `status` is `final`,
  `outcome` is `applied` (`baseline_advanced` true) and `failed[]` is empty. `ingest-*`
  results and `last-run.json` are unchanged by it. In Resolve the weaver resolver runs
  `reweave --wiki <dir> --yes --replan`: one job that plans and applies, with no review.
- The `dream` verb — promoted, as one clause, when a caller outside this repository runs it.
  Today: `dream --wiki <dir> [--dry-run] [--pages A,B] [--all] [--max-pages N] [--no-across]
  [--no-now] [--undo PAGE]`; it holds the ingest lock. No other verb runs it, and no `ingest`
  result suggests it. It writes two sections of a page, `## Current state` and `## Turning
  points`, a summary beside each history file the page lists, and the sources those sections
  cite in its frontmatter; never `history/`, `_sources/`, `lens.md`, `lens/corrections/` or
  the ledger. A page is due when it, or its list of history files, changed since its last
  dream; `--dry-run` lists those pages and calls no model. `--pages` takes the pages named and
  `--all` every page, changed or not. `--undo` puts back what one page's two sections said
  before its last dream, with no model call, and is refused once either changed since. It
  needs the whole wiki: one whose index.md links to pages not on disk stops with exit 1, as
  does one whose lens.md is over 60,000 bytes. Exit
  codes: 0 all that was due is done (also when a page keeps its old Current state), a dry run
  that found work, or an undo; 1 infrastructure, preflight, an engine stop or an interruption
  (the page in flight is put back first); 2 usage, a page that cannot be dreamed, or an undo
  that is refused; 3 nothing due; 5 nothing that was tried got done; 6 partial: some pages
  dreamed, others held or not reached, and still due; 75 locked. It never exits 4. One
  `.wiki/runs/dream-<ts>/result.json` per invocation in clause 12's shape plus `kind:
  "dream"`, `outcome` (`dreamed`, `partial`, `failed`, `errored`, `nothing to do`, `planned`,
  `undone`), `reason` (one sentence; for `errored`, `errored[0].reason`), `warnings[]`,
  `exit_code`, `due[]` (`page`, `why`), `passes`, `pages[]` (each with `story`: `written`,
  `none` or `held`; `now`: `replaced`, `kept_old` or `held`; and why), `pages_left[]`,
  `claims` (the old claims by status), `notes_on_history`, `across`, `model_calls` and
  `model_calls_by_node`, copied to `.wiki/last-dream.json`, which holds the run's record at
  `status: in_progress` (`verdict` null) from the moment its engine starts until the run ends.
  `ingest-*` results and `last-run.json` are unchanged by it.
- Other verbs (`lint`, `migrate`, `schedule`, `supervise`) and unlisted flags —
  promoted when a caller outside this repository uses one.
- Human-readable stdout and stderr — never promoted; parse `--json` and files.
- Running the graph directly in Resolve — promoted, as its own contract, when Resolve hosts it.
- Answer quality and how long a verb takes — never promoted here; judged by feedback.

## Conformance kit asserts

- `--help` lists each clause-1 verb and exits 0; `<verb> --help` names its clause-2 flags.
- `--version` prints a line matching `^wiki-weaver \d{4}\.\d{2}\.\d{2}-[0-9a-f]{7,40}$`; exit 0.
- With no API key set, importing the five helpers exits 0, and each returns its
  clause-7 path for a sample directory.
- `ask --json` on a fixture prints one object with exactly `answer` (string),
  `pages_used` (list of strings) and `refused` (boolean).
- Every file in a populated fixture is byte-identical before and after `init` on it.
- `init <dir>` with no flags and stdin not a terminal exits 0 without prompting.
- One `ingest` adds exactly one `.wiki/runs/ingest-*/` directory holding `result.json`.
- `ingest --max-cycles 4 --limit 1` over two fixtures ingests exactly one source,
  and the newest `result.json` records the value 4.
- An unknown flag exits 2; `ingest` on an empty inbox exits 3; on a missing directory, 1.
- `ingest` exits 75 while another ingest holds the same wiki.
- A held source's `failed[]` entry carries `errors[]` (at most 50) and `reason` summarizes
  it; the in-progress `result.json` counts move after each source, not each batch.
- The first `ingest` of a wiki with no baseline says `lens_tracking_started` true; once
  `lens.md` changes, each `ingest` says `reweave_suggested` true and why, with the same exit
  code and `verdict` as before; a refused `ingest` carries all three fields, false or empty.

## Reserved / open questions (NOT frozen)

- An empty inbox returns 3; callers testing zero vs non-zero read that as failure.
  Intended? — for the platform owner.
- Whether `update` still runs inside Resolve jobs, or only on a person's machine.

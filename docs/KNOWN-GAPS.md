# Known gaps after the reweave work

Known gaps left after the reweave work, recorded here because this repo does not
use GitHub Issues. None causes data loss. Fix them in one batch: every merge to
`v4` is a release that needs a coordinated Team Pulse pin bump (see
[Releasing changes on v4](../CONTRIBUTING.md#releasing-changes-on-v4)). File and
line references are to `v4` at `2dbc657`.

Not yet exercised: a reweave inside hosted Resolve; `partial`, `blocked`, `failed` and killed
reweave runs with real models; multi-pass runs at the real 25-item pass size with real models.

---

## 1. Ingest: a refused `--source` run still scaffolds the folder and commits pending changes

### What happens

`wiki-weaver ingest --wiki DIR --source NAME`, where NAME is in neither `_inbox/` nor `.wiki/failed/`, exits 1 with a `usage` error, but only after it has scaffolded the folder and committed whatever was uncommitted.

Reproduced:

- A built wiki with an uncommitted edit to one page: the refused run committed that edit as `chore: scaffold wiki`.
- A folder holding only `lens.md`: the refused run created `.git`, `.gitignore`, `.wiki/`, `READING.md`, `_inbox/`, `_sources/`, `feedback/` and `lens/`, and committed.

### Cause

In `_ingest_locked` (`wiki_weaver/cli.py`), `scaffold` (line 536) and `commit_pending` (line 537) run before the `--source` check (lines 549-556). `scaffold` itself ends with a `commit_pending` (line 238), so moving only line 537 is not enough. Preflight and recovery refusals (lines 521-533) already return before both.

### Expected

A refused run leaves the wiki as it was, apart from its run record. The docs and contract only promise that a refused ingest records no lens baseline, so this is a consistency gap with `reweave`, not a contract breach.

### Suggested fix

Follow `reweave` (`cli.py` lines 1013-1057): decide every refusal with read-only checks first, and only then call `scaffold` and `commit_pending`. For ingest, move the `--source` check above line 536; it only tests whether a file exists, so it does not need the scaffold. Add a test that a refused run leaves HEAD and `git status` unchanged.

Generated with Amplifier

---

## 2. Ingest: an interrupted run does not stop the engine's process group

### What happens

When SIGTERM reaches the `wiki-weaver ingest` process alone (for example `kill <pid>`, or a job runner that signals only the main process), just the direct engine process (`dot-runner`) is killed. Processes it started can keep running and writing to the wiki after `ingest` has removed its lock and written its final result.

Reproduced with a stand-in `dot-runner` that starts a long-running child: after SIGTERM, `ingest` exited 1 and the child was still running. Under the same test `reweave` exited 1 and the child was gone. Not tested with the real engine; the kill it gets from `ingest` is SIGKILL, which it cannot pass on.

### Where

- Ingest: `cmd_ingest` turns SIGTERM into `SystemExit` (`cli.py:448`). `_ingest_locked` calls `run_graph` without `own_group` (`cli.py:575`), which takes the `subprocess.run` branch (`cli.py:123-131`). On an exception that kills only the direct child.
- Reweave: calls `run_graph(..., own_group=True)` (`cli.py:1115-1122`). The engine starts in its own session, and on any interruption `stop_group` sends SIGTERM to the whole group, then SIGKILL after 5 seconds (`cli.py:132-167`).

Related: after an interruption `ingest` does not run recovery before exiting (`cli.py:613-621`), while `reweave` does (`cli.py:1146-1155`). The half-done source is reverted only by the next run's recovery, which needs `.git` and `.wiki/work/` to still be there.

### Suggested fix

Pass `own_group=True` for ingest, ignore further signals during cleanup as `reweave` does, and run `recover` before releasing the lock. With its own group the engine no longer gets Ctrl-C from the terminal; `run_graph` already stops the group on `KeyboardInterrupt`, which should be covered by a test.

Generated with Amplifier

---

## 3. Reweave: minor items left from code review

### 1. Model steps can write to ignored paths unnoticed

- What: model steps are checked with `git status`, which skips ignored paths. A file a model writes to `_inbox/` stays, and the next ingest takes it in as a source. Writes outside the wiki folder are not seen at all. Ingest's checks use the same function.
- Where: `take_stray` (`reweave.py:1612-1631`) and the plan step (`reweave_steps.py:252-256`) use `changed_paths` (`steps.py:108`). Ignore list: `cli.py:49-59`.
- Suggested fix: snapshot `_inbox/` before each model step and compare after, or limit model file tools to `.wiki/work/`.
- Risk: stray or injected text becomes a source and gets cited on pages.

### 2. A new page is not tied to a quoted lens line

- What: each create item must quote, in `because`, the lens line that calls for the page, but any substring of `lens.md` passes. `"because": "people"` is accepted.
- Where: `check_create` (`reweave.py:721-723`).
- Suggested fix: require the quote to fall within one lens line and to be at least a few words long.
- Risk: the planner can justify a page nobody asked for. A reviewed `--dry-run` shows the quote in `plan.md`; `--yes` does not stop for review.

### 3. `result.json` does not say what was discarded, dropped or skipped

- What: `--mark-applied` deletes a pending plan, including a partly applied one, and `result.json` then has empty `notes`, `warnings` and `items`; `plan.md` still reads as pending. (`--replan` does add a note.) In other runs, dropped and skipped items appear only as counts, with reasons only in `.wiki/reweave/plan.md`. Separately, running again with `--previous-lens` writes a second history note into `lens/corrections/`, which the docs do not mention.
- Where: `mark_applied` (`reweave.py:235-260`); the `--mark-applied` branch (`cli.py:1074-1079`) compared with the `--replan` note (`cli.py:1073`); `plan_counts` (`reweave.py:1136`); history notes are deduplicated only within one plan (`reweave_steps.py:558-566`).
- Suggested fix: note the discarded plan and its counts, mark `plan.md` as discarded, list dropped and skipped items with reasons in `result.json`, and document the `--previous-lens` behaviour.
- Risk: a caller that reads only `result.json` cannot tell that planned work was thrown away.

### 4. Patterns from the planner run with no time limit

- What: patterns are rejected if they do not compile or match the empty string, then run with Python `re`, which has no timeout. `(a+)+$` is accepted, and its time on a non-matching line grows about four times for every two characters (0.7 s at 25 characters).
- Where: `compile_patterns` (`reweave.py:576`).
- Suggested fix: match with a deadline (the `regex` package's `timeout`, a new dependency, or a child process), or reject nested quantifiers.
- Risk: the run hangs while holding the wiki's lock, which also blocks ingest.

### 5. A hand-edited `plan.json` with an unknown page type passes validation

- What: loading checks that `type`, `type_key` and `fm_type` are one line of text, not that they name a page type. An unknown `type` fails at commit with `AttributeError`, exit 1 instead of 2, after the build model call has been paid for, and does so again on every re-run until the file is fixed or `--replan` is used. An unknown `fm_type` is accepted: it is written into the new page's frontmatter and the run exits 0.
- Where: `_create_problems` (`reweave.py:1043-1059`); the crash is at `reweave_steps.py:577`.
- Suggested fix: on load, require `type` to resolve against the current lens and derive `type_key` and `fm_type` from it, or reject values that disagree.
- Risk: only after a hand edit, but `plan.json` is meant to be edited by hand.

### 6. Text reads and writes without `encoding=`

- What: these calls on the reweave path use the locale's encoding. `reweave.py` and `reweave_steps.py` already pass it.
- Where, in `steps.py`: `jread` (line 72), `jlines` (line 86), `git` (lines 90-92), `journal` (line 250). In `cli.py`: `git` (lines 171-173), `scaffold` reading and appending `.gitignore` (lines 220, 223), `recover` (lines 247-253), `_engine_git_fatal` (lines 335, 340).
- Suggested fix: add `encoding="utf-8"`, and `errors="replace"` on subprocess output.
- Risk: none with a UTF-8 locale. Elsewhere (for example Windows), non-ASCII text can be garbled or raise `UnicodeDecodeError`; `jlines` is the clearest case, since its rows are written as UTF-8.

Generated with Amplifier

---

## 4. Reweave: a line the editor decides not to fix leaves no trace in the result

### What happens

In an end-to-end run with real models, an edit step noticed a line that contradicted the new lens, left it, and noted "not fixed, out of scope" in its step notes. The run reported success, `warnings[]` was empty and the lens baseline advanced, so nothing suggests looking again: the stale line stays.

Reproduced with a stand-in model: an editor that keeps a matching line with the reason "not fixed, out of scope" gives exit 0, `converged`, `warnings: []`, and the reason appears in no file of the wiki (including `log.md`, `plan.md` and the result) and not in the CLI output.

### Why

- The edit step reports only through `.wiki/work/edits.json`: replacements and keeps (`pipeline/reweave.dot:61`, `read_edits` at `reweave.py:1651`). There is no entry for "this is wrong but I am not changing it", for example on a line outside the item's patterns, which the editor may not change. Other model text stays in the engine logs, which do not travel with the wiki.
- The `why` of a keep entry is dropped: `split_keeps` (`reweave.py:1668-1689`) keeps page and line numbers, and the result reports a count.
- `_reweave_warnings` (`cli.py:788-817`) covers skipped replacements, undecided lines, months not cited and pending items only.

### Suggested fix

- Add an entry type to `edits.json` for text the editor sees as wrong but leaves (page, line, reason), and describe it in `data/reweave/edit.md`.
- Copy those entries into the item result, `log.md` and `warnings[]`.
- Keep the `why` of keep entries in `plan.md`.

A separate entry type avoids turning every ordinary keep into a warning.

Generated with Amplifier

---

## 5. Reweave: new pages get few inbound links

### What happens

Pages that reweave creates are listed in `index.md`, but few existing pages link to them. In an end-to-end run that added 8 pages about people, after a further ingest one of them was linked from 1 page and another from 2. That ingest's source had messages from both people; it changed neither page, and its summary page named neither (whether it should have was not judged). An earlier run looked similar.

### Why

- The commit step adds an index line for a new page and no other links (`reweave_steps.py:569-581`).
- The planner's edit items are for text the change makes wrong or out of date (`data/reweave/plan-lens.md`), not for linking, although the editor may add a link without a citation (`data/reweave/edit.md`).
- The ingest writer is told that links must point to files that exist (`pipeline/ingest.dot:67`), not to link subjects that have a page.
- `lint` has no check for pages with few or no inbound links.

### Suggested fix (either)

- An optional link pass after creates, with no model call: on each live page, link the first mention of a new page's full title, outside frontmatter, headings, citations and existing links. Matching full titles only avoids linking a different person with the same first name.
- A hint to the planner and the ingest writer (or a line in the lens) to link the first mention of any subject that has its own page.

Impact: a reader or agent following links from related pages does not reach the new page; `index.md` and a text search still do.

Generated with Amplifier

---

## 6. Releases: every merge to `v4` changes the production build, and a downstream build pin then blocks

### What happens

- Hosted Resolve builds the V4 engine from the tip of the `v4` branch; production is promoted daily at 06:00 UTC.
- The build string is the commit date and short hash of HEAD (`build_hook.py:21`, `wiki_weaver/version.py:30-38`), so every commit changes it, documentation included. A revert is a new commit, so it is a new build, not a return to the old one.
- Team Pulse pins one exact build string and rejects results from any other. Its V4 queue then stays blocked until the pin is moved and the blocked job is cleared.

So any merge to `v4` stops that consumer unless a pin change is coordinated with it. The repository has no tags or releases a consumer could follow instead. PR #69 (merged, `87bee04`) documents the current behaviour in [CONTRIBUTING.md](../CONTRIBUTING.md#releasing-changes-on-v4).

Note on the string: `wiki-weaver --version` prints `wiki-weaver YYYY.MM.DD-<sha>`, while the engine's `result.json` field `wiki_weaver_version` holds the same value without the `wiki-weaver ` prefix (`tests/test_contract_cli.py:237-238`). Do not copy that field into a pin that expects the full line.

### Asked for (any one helps)

1. A release process here: batch changes, announce before merging, and move the pin together with the merge.
2. Tolerance in the consumer: accept a short list of builds, or alert on a new build instead of blocking and rely on the content checks.
3. Build hosted workers from a chosen tag or commit, not the branch tip.

Generated with Amplifier

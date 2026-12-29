# Reweave — Results

Reweave matches the quality of a hand-built fix, automatically and with every
citation checked. On the full 60-question eval, a wiki fixed by reweave scored
0.754 (pages + sources, judge 1) against 0.758 for the hand-built fix, and
0.758 against 0.752 on pages only. The unfixed wiki scored 0.719 (pages +
sources): the people fix raised it by about 4 points of required-check
share whether done by hand or by reweave, and on the five person questions it
went from 0.833 to 1.000. The final engine passed a full acceptance run
(A-run10) on 2026-12-23.

---

## What was tested

The test case: a lens edit naming the full 18-person team, applied to a wiki
that had person pages for only 10 of them. Reweave planned and built 8 new
person pages and edited the stale team-list remark off existing pages, without
re-ingesting any source.

**Acceptance (A-run9b)** ran on engine `c1829a2` (branch `feat/reweave-review-fixes`,
incorporating all Critical and Important code-review findings). Fresh unpack of
the batch-38 corpus archive (3,095 files, sha256 verified); `--mark-applied`
with the original lens; the team-line lens edit; `--dry-run`, plan reviewed,
then apply.

| Step | Wall time | Model calls | Cost |
|---|---|---|---|
| `--mark-applied` | 3 s | 0 | $0 |
| `--dry-run` | 332 s | 1 | $0.77 |
| apply | 2,781 s | 11 (8 build, 3 edit) | $9.61 |
| re-run | 0.1 s | 0 | $0 |
| **total** | ~52 min | 12 | **$10.38** |

*Source: `assessment/reweave-acceptance/REPORT.md`, section "Review fixes
2026-12-15", subsection "A-run9b".*

---

## What it showed

### Correctness (A-run9b)

| Check | Result |
|---|---|
| Items | 11/11 applied, exit 0, outcome `applied`, `failed[]` empty, `baseline_advanced` true |
| New pages | Exactly the 8 expected person pages, no duplicates |
| Integrity | `history/`, `_sources/`, ledger: 1,680 of 1,680 files byte-identical to the archive |
| Lint | 1,411 pages, 15,962 citations, 0 errors (27 warnings) |
| Citations on new pages | 0 uncited lines, 0 integrity errors |
| Edits | 87 of 91 planned pages changed (98 replacements); 96 distinct citations on changed lines all kept, each verbatim in `_sources/` |
| Re-run | Exit 3, no commit, tree clean (idempotent) |
| Corrupt `plan.json` | Exit 2, no model call, no page changed, the file named in `reason`; but the refused run still committed the broken plan (review item M9, fixed since: see A-run10) |
| SIGTERM mid-item | Exit 1, item in flight recovered, tree clean, no engine process left |

*Source: `assessment/reweave-acceptance/REPORT.md`, section "Review fixes
2026-12-15", subsection "A-run9b".*

### Eval quality (60-question eval, parity pass build 1)

*Corrected 2026-12-28: these scores first covered 61 questions. One was a placeholder that
readers were never properly asked, so it was removed and the scores recalculated. The
conclusion is the same.*

The eval scores a wiki by asking 60 questions (each graded ×3 runs), counting
the share of required checks the answers meet. "Pages + sources" means the
answering agent reads both the wiki pages and the retained source files;
"pages only" reads only the pages. Judge 1 is the primary judge.

Arms starting with F read pages + sources; arms starting with C read pages
only.

| Arm | Description | Req. share j1 |
|---|---|---|
| F | Unfixed V4 wiki (no person pages for 8 people), pages + sources | 0.719 |
| FP | Hand-built people fix, pages + sources | 0.758 |
| FR2 | Reweave build 1, pages + sources | 0.754 |
| CP | Hand-built people fix, pages only | 0.752 |
| CR2 | Reweave build 1, pages only | 0.758 |

**What this means.** Reweave and the hand-built fix score the same: 0.754
against 0.758 with pages + sources, 0.758 against 0.752 with pages only. Both
beat the unfixed wiki (0.719) by about 4 points. The gaps between reweave
and the hand-built fix are smaller than the gaps between two reweave builds
of the same change (the earlier build FR scored 0.726).

*Sources: F arm from `assessment/runs/full-2026-12-02/summary.csv`; CP and
FP from `assessment/runs/people-2026-12-03/summary.csv`; CR2 and FR2 from
`assessment/reweave-acceptance/parity-scores-build1.md`.*

### Impact: what the people fix changed

On the five person-sensitive questions (U9, U10, C5, K4, M8), all read with
pages + sources, the unfixed wiki met 0.833 of the required checks (judge 1).
The hand-built fix and reweave both met all of them (1.000). The gain came
from two questions that failed before and pass after:

| Question | Unfixed (F) | Hand-fixed (FP) | Reweave (FR2) |
|---|---|---|---|
| U9 | FFF (fail) | PPP (pass) | PPP (pass) |
| K4 | FFF (fail) | PPP (pass) | PPP (pass) |
| U10 | PPP (pass) | PPP (pass) | PPP (pass) |
| C5 | PFP (pass) | PPP (pass) | PPP (pass) |
| M8 | FPP (pass) | PFF (fail) | PPP (pass) |

Letters are the three runs, judge 1; a question passes on 2 of 3. U9 and K4
each ask about a team member who had no person page in the unfixed wiki. M8
is a trap question about silence remarks; both fixed arms met all its
required checks, and its pass/fail swings between runs.

*Sources: F from `assessment/runs/full-2026-12-02/summary.csv` (0.833 is
computed from the per-question rows, not stated in a report); FP and FR2 from
`assessment/reweave-acceptance/parity-scores-build1.md`.*

---

## Build-to-build variance

Two builds from the same inputs, same engine, same lens edit produce pages
that differ in size, citations and source coverage:

| Person page | Build 1 chars / citations | Build 2 chars / citations | Hand-built chars / citations |
|---|---|---|---|
| Person A | 26,990 / 129 | 28,477 / 153 | 11,789 / 55 |
| Person B | 21,594 / 108 | 12,987 / 64 | 18,034 / 75 |
| Person C | 5,094 / 21 | 4,714 / 19 | 3,729 / 13 |

In these builds reweave pages were mostly larger and more densely cited than
the hand-built ones. The final-engine run (A-run10) produced shorter pages
(about 104k characters and 555 citations across the 8 pages, against 145k and
692 in A-run9b). The variance between builds is comparable to the gap
between either build and the hand-built version.

*Source: `assessment/reweave-acceptance/parity-builds-compared.md`.*

---

## Correction test

A standing correction in light format ("silence remarks" on person pages)
removed 204 of 208 such remarks across 16 pages (the 4 remaining are about
conditional plans, not about anyone's silence). History files were
byte-identical. Cost: $2.16, two model calls. Re-run: exit 3.

*Source: `assessment/reweave-acceptance/REPORT.md`, section "B: a standing
correction".*

---

## Cost

| Run | Cost |
|---|---|
| A-run9b (the acceptance build, 8 creates + 3-part edit) | $10.38 |
| Build 1 of the same change (identical inputs, different run) | $26.25 |
| Correction test (silence remarks on person pages) | $2.16 |
| Full 61-question eval scoring (CR2/FR2 arms, 3 runs each) | $104.73 |
| A-run10 (final-engine build, 8 creates + 4-part edit) | $13.08 |
| One correction (the U9 gap; 1 edit item) | about $1.32 |

Build cost varies 2–3× across runs of the same plan. The model calls are
the dominant cost: 11 calls in A-run9b (8 creates, 3 edit parts), 12 in
A-run10 (8 creates, 4 edit parts). The dry-run planning call was $0.77 on
the 5.5 model generation (A-run9b) and $2.69 on 5.6 (A-run10).

*Sources: `assessment/reweave-acceptance/REPORT.md`, cost sections across
"Review fixes 2026-12-15" and "Parity pass 2026-12-08/09", and
`REPORT-run10.md`.*

---

## Limits

1. **U9 is builder variance.** In four builds, U9 passed only where the
   builder included one specific cross-project link in the Current state
   section. The planner's notes never pointed the builder at that material
   specifically; a correction is the intended fix. The parity-pass builds (CR2, FR2) both pass; the first
   reweave (CR, FR) and the page-type builds (CR4–CR5, FR4–FR5) each had
   at least one failure.
2. **A page-type structure change does not reach existing pages.** The
   planner classified it as `no_change` in every build. The 10 existing
   person pages were not edited.
3. **Silence remarks outside person pages are not addressed.** The
   correction test cleaned person pages only; topic hubs and source pages
   still carry them, and M8 (the silence-remark trap question) reads them
   there.
4. **Two stale source-page lines persist across builds** (a heading
   "Outside the lens team" and a disambiguation note), because the
   edit-plan patterns were narrower than the phrasings used. A correction
   fixes them. The parity pass addressed this for the main variants but
   the two edge cases remain.

---

## Acceptance on the final engine (A-run10)

The A-run9b checks were repeated on the final engine (`6a3fd48`, which adds the
M9 fix and the `in_progress` record; the runs report `2423251`, a docs-only
commit on top). Same archive, same lens edit, fresh unpack. **Every check
passed.**

| Check | A-run9b | A-run10 |
|---|---|---|
| Items | 11/11 applied | 12/12 applied, each on the first attempt |
| Apply | exit 0, `applied`, `failed[]` and `warnings[]` empty, `baseline_advanced` true | same |
| New pages | exactly the 8 person pages | exactly the 8 person pages, no duplicates |
| Integrity | 1,680/1,680 byte-identical | 1,680/1,680 byte-identical |
| Lint | 0 errors, 27 warnings | 0 errors, 27 warnings |
| Uncited lines on new pages | 0 | 0 |
| Re-run | exit 3, no commit | exit 3 twice, HEAD unchanged, tree clean |
| Corrupt `plan.json` | exit 2, but the broken plan was committed | exit 2, no commit, no file changed |
| SIGTERM mid-item | exit 1, recovered | exit 1, `errored[]` kind `interrupted`, recovered, tree clean, no process left |

The 12th item: the planner also marked a former team member as former on
their existing page, which the lens edit says; A-run9b's planner had judged
that line needed no change.

While the apply ran, every sample of `last-reweave.json` showed
`status: in_progress`; at the end it read `final` / `applied`. After the
SIGTERM it read `status: final`, `outcome: errored`, exit code 1. So
`in_progress` lingers only if the process is killed outright (SIGKILL, power
loss); callers should check `outcome`, not just `status`.

Cost: $13.08 for the build (dry run $2.69, apply $10.39), against $10.38 for
A-run9b. The model also moved from the 5.5 to the 5.6 generation between the
two runs.

Not checked on this engine: the full 60-question eval, SIGKILL, and a kill
after a page is placed.

### Person questions on the final engine, and a correction

The five person questions were re-asked on the A-run10 wiki (pages + sources,
3 runs, both judges). Four still pass. U9, which asks about one team member's
role, passed only 1 of 3 runs (judge 1: 10 of 12 required checks met, 0.944
across the five questions). The missed fact, a link between that person's
project and another platform, is on their page, but only at the end of a long
sentence, and two answers left it out. This is not new: across 8 reweave builds
evaluated so far, U9 passed every run in only 2. The lens deliberately does not
describe roles or how people's work connects (roles change), so whether the
builder puts this link up front is down to chance.

A correction is the intended fix. One correction file (what's wrong, the fix,
why, `Pages:` naming the one page) produced a one-item plan; the apply added a
single cited sentence stating the link, and nothing else changed (history,
sources and ledger identical, lint 0 errors, re-run exit 3). U9 then passed 3
of 3 runs with both judges (12 of 12 required checks). Cost about $2.40
($1.32 reweave: dry run $0.36, apply $0.96; $1.09 eval). Caveat: the correction was written knowing which
check had failed, and only U9 was re-asked. A first
dry-run attempt failed in the model provider ("Invalid `signature` in
`thinking` block"), most likely an outdated provider module; an operator who
sees this should update the provider before running.

---

## Test summary

| Test | Engine | Result |
|---|---|---|
| Unit and integration tests | 6a3fd48 | 560 passed, 1 skipped; ruff clean |
| A-run10 (people fix from lens edit) | 6a3fd48 | 12/12 items, exit 0, 0 lint errors, 0 uncited lines, 1,680/1,680 integrity |
| Corrupt plan.json | 6a3fd48 | Exit 2, no commit, nothing changed |
| SIGTERM mid-item | 6a3fd48 | Exit 1, item recovered, tree clean |
| Re-run after apply | 6a3fd48 | Exit 3, no commit |
| Five person questions on the A-run10 wiki | 6a3fd48 | 4 of 5 pass; U9 1 of 3 runs (0.944 of required checks) |
| One correction for the U9 gap | 6a3fd48 | 1-item plan, 1 cited sentence added; U9 3 of 3 runs (12/12) |
| Ingest smoke test vs `v4` (4 new sources, one run each) | 1720bac | Matches `v4` on checks: 4/4 converged, exit 0, 0 failed checks, lint 0 errors, same 4 source pages and commit shape. The only difference traced to this code is `.gitignore` gaining `.wiki/last-reweave.json`; existing pages edited (13 vs 14), history volumes (2 vs 1) and cost ($6.99 vs $5.96) differ, consistent with model variance in one run each. Page quality not judged; failure paths not exercised |
| A-run9b (people fix from lens edit) | c1829a2 | 11/11 items, exit 0, 0 lint errors, 0 uncited lines, 1,680/1,680 integrity |
| Correction test (silence remarks) | 61ddf4f | 208 → 4 remarks, history identical, exit 3 on re-run |
| 60-question eval | 5dadea2 | pages + sources: reweave 0.754 vs hand-built 0.758; pages only: 0.758 vs 0.752 (j1) |

*Sources: `assessment/reweave-acceptance/REPORT.md`, `REPORT-run10.md`, and `assessment/ingest-smoke-2026-12-27/REPORT.md`.*

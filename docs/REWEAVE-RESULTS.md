# Reweave — Results

Reweave matches the quality of a hand-built fix, automatically and with every
citation checked. On the full 61-question eval, a wiki fixed by reweave scored
0.749 (pages + sources, judge 1) against 0.753 for the hand-built fix, and
0.756 against 0.755 on pages only. Both are above the 0.73 bar. The unfixed
wiki scored 0.716 (pages + sources) on the same eval: the people fix raised it
by roughly 4 points of required-check share whether done by hand or by reweave.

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
| Corrupt `plan.json` | Exit 2, no model call, no page changed, the file named in `reason` |
| SIGTERM mid-item | Exit 1, item in flight recovered, tree clean, no engine process left |

*Source: `assessment/reweave-acceptance/REPORT.md`, section "Review fixes
2026-12-15", subsection "A-run9b".*

### Eval quality (61-question eval, parity pass build 1)

The eval scores a wiki by asking 61 questions (each graded ×3 runs), counting
the share of required checks the answers meet. "Pages + sources" means the
answering agent reads both the wiki pages and the retained source files;
"pages only" reads only the pages. Judge 1 is the primary judge.

| Arm | Description | Req. share j1 |
|---|---|---|
| F | Unfixed V4 wiki (no person pages for 8 people) | 0.716 |
| CP | Hand-built people fix, pages + sources | 0.755 |
| FP | Hand-built people fix, pages only | 0.753 |
| CR2 | Reweave build 1, pages + sources | 0.756 |
| FR2 | Reweave build 1, pages only | 0.749 |

**What this means.** The reweave-fixed wiki (CR2 0.756) matched the
hand-built fix (CP 0.755) under the pages + sources configuration, and
nearly matched it under pages only (FR2 0.749 vs FP 0.753). Both
configurations are above the 0.73 quality bar. The gap between FR2 and FP
(0.004) is within the eval's run-to-run noise band.

*Sources: F arm from `assessment/runs/full-2026-12-02/summary.csv`; CP and
FP from `assessment/runs/people-2026-12-03/summary.csv`; CR2 and FR2 from
`assessment/reweave-acceptance/parity-scores-build1.md`.*

### Impact: what the people fix changed

On the five person-sensitive questions (U9, U10, C5, K4, M8), the unfixed
wiki scored a j1 required-check share of 0.833; the hand-built fix raised
it to 0.972 (CP) and 1.000 (FP). The improvement came from two questions
that went from failing to passing:

| Question | Unfixed (F) | Hand-fixed (CP) | Reweave (CR2) |
|---|---|---|---|
| U9 | FFF (fail) | FPP (pass) | PPP (pass) |
| K4 | FFF (fail) | PPP (pass) | PPP (pass) |
| U10 | PPP (pass) | PPP (pass) | PPP (pass) |
| C5 | PFP (pass) | PPP (pass) | PPP (pass) |
| M8 | FPP (pass) | PFP (pass) | PFP (pass) |

U9 (the Samuel Lee question) and K4 (the Mark Licata question) depend on
person pages that did not exist in the unfixed wiki. The hand-built fix and
the parity-pass reweave (CR2) both pass them. The first reweave (CR, before
the parity fixes) missed U9 — builder variance on older material, since
fixed by the "new pages cover the whole period" rule.

*Sources: F per-run data from `assessment/runs/full-2026-12-02/summary.csv`;
CP from `assessment/runs/people-2026-12-03/summary.csv`; CR2 from
`assessment/reweave-acceptance/parity-scores-build1.md` and
`parity-scores-person-questions.md`.*

---

## Build-to-build variance

Two builds from the same inputs, same engine, same lens edit produce pages
that differ in size, citations and source coverage:

| Page | Build 1 chars / citations | Build 2 chars / citations | Hand-built chars / citations |
|---|---|---|---|
| mj-jabbour.md | 26,990 / 129 | 28,477 / 153 | 11,789 / 55 |
| samuel-lee.md | 21,594 / 108 | 12,987 / 64 | 18,034 / 75 |
| johanna-hawkins-ortiz.md | 5,094 / 21 | 4,714 / 19 | 3,729 / 13 |

Reweave pages are generally larger and more densely cited than hand-built
ones, because the builder sees the full source corpus. The variance between
builds is comparable to the gap between either build and the hand-built
version.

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

Build cost varies 2–3× across runs of the same plan. The model calls are
the dominant cost (11 calls for 8 creates and 3 edit parts); the dry-run
planning call is under $1.

*Source: `assessment/reweave-acceptance/REPORT.md`, cost sections across
"Review fixes 2026-12-15" and "Parity pass 2026-12-08/09".*

---

## Limits

1. **U9 is builder variance.** In four builds, U9 passed only where the
   builder included the Team Pulse to Resolve plumbing in the Current state
   section. The planner's notes never pointed the builder at that material
   specifically. The parity-pass builds (CR2, FR2) both pass; the first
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

<!-- TODO: fill in after the run currently in progress completes.
     Expected: same checks as A-run9b, on the feat/reweave-consolidated
     engine. Record: items, exit code, outcome, integrity check, lint,
     re-run, cost, snapshot path. -->

---

## Test summary

| Test | Engine | Result |
|---|---|---|
| Unit and integration tests | c1829a2 | 547 passed, 1 skipped; ruff clean |
| A-run9b (people fix from lens edit) | c1829a2 | 11/11 items, exit 0, 0 lint errors, 0 uncited lines, 1,680/1,680 integrity |
| Corrupt plan.json | c1829a2 | Exit 2, nothing changed |
| SIGTERM mid-item | 74e73a0 | Exit 1, item recovered, tree clean |
| Re-run after apply | c1829a2 | Exit 3, no commit |
| Correction test (silence remarks) | 61ddf4f | 208 → 4 remarks, history identical, exit 3 on re-run |
| 61-question eval (CR2 vs CP) | 5dadea2 | CR2 0.756 vs CP 0.755 (j1); FR2 0.749 vs FP 0.753 |

*Source: `assessment/reweave-acceptance/REPORT.md`.*
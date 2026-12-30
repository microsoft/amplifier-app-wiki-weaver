# Dream

> **Experimental, and off by default.** Try it on a copy of a wiki first, and read the pages
> it writes before you rely on them. **On a page with a long history, most of what the wiki
> holds may not reach the model:** see limit 4 below.

`wiki-weaver dream` looks back over an existing wiki. Ingest updates a page one
source at a time, so no update knows what came later. A dream reads what the wiki
holds on a subject together, as much as fits, and writes what hindsight shows.

It runs only when you run it. No other verb starts it or suggests it, and it is
not a reweave planner.

---

## What it does

1. **Picks the pages that changed** since their last dream, or never had one.
2. **Takes notes on the history files.** Each file in `history/` is read once,
   ever. A note whose quote is not in the file is dropped. A one-line summary of
   the file goes beside its link in the page's `## History` list.
3. **Writes two sections of each page** from its record: the page's own entries,
   the notes on its history files, what other pages say about it, and the text of
   its most recent sources. A long record is cut to fit (limit 4).
   - `## Turning points`: how the subject came to be where it is, in at most 15
     dated and cited entries. A subject with none gets no section.
   - `## Current state`: where it stands now. The model writes it without seeing
     the old one, then compares the two claim by claim. If the new one lost a
     claim, or makes one it cannot support, it goes back, at most twice. It replaces the
     old one only when nothing is lost, every claim has support, and a reader
     gains something or an old claim no longer held. Otherwise the old one stays.
4. **Reads the pages together** and writes contradictions, links and missing
   pages to `.wiki/dream/proposals.md`. It adds the links, each as one line,
   `Related: [[page]] (how they relate)`: at most 5 on a page and 60 in a run.
   The rest are for a person to act on.

Each page is one commit, with an entry in `log.md`.

---

## What it never touches

- `history/`, `_sources/`, `lens.md`, `lens/corrections/` and the ledger.
- Source summary pages, and pages of a type whose lens says `Current state: none`
  or names a `Turning points` section of its own.
- The rest of a page. Before each write, code checks that every byte outside the
  two sections is as it was, with two exceptions: the summaries in the History
  list, and `sources:` in the frontmatter, which gains any source the new
  sections cite (`lint` asks for that). A page that fails this check, or would
  gain a lint error, is put back and held.

Ingest leaves Turning points alone in return. Its writer is not shown them, code
puts them back unchanged after a write, and roll-over neither counts nor moves
them.

---

## How to run it

```
wiki-weaver dream --wiki W --dry-run       # which pages are due, and why; no model call
wiki-weaver dream --wiki W --max-pages 3   # a few, to read before you do the rest
wiki-weaver dream --wiki W                 # every page that is due
```

| Flag | Meaning |
|---|---|
| `--dry-run` | List the pages that are due, and why. Changes nothing on any page. |
| `--pages a,b` | These pages and no others, changed or not. |
| `--all` | Every page, changed or not. |
| `--max-pages N` | At most N pages: those never dreamed first, then the longest since. |
| `--no-across` | Skip step 4. It stays owed, and the next run without this flag does it. |
| `--no-now` | Write Turning points only; leave Current state as it is. The page counts as dreamed. |
| `--undo PAGE` | Put back what the page said before its last dream. No model call. |

It needs the whole wiki (a job that carries only some of the pages is refused),
the engine and the API key that ingest needs, and the ingest lock. Do not change
the wiki while it runs.

**Model calls:** 3 a page when the first draft stands, at most 14 when every step has
to be asked again, and one or two for each group of pages in step 4. The first run also reads every
history file in the wiki, even with `--max-pages 1`: one call for each 100,000
characters or so, once ever. Notes run on Sonnet, the rest on Opus.

**A run that stops loses only the page it was on.** That page is put back and
stays due, and the next run goes on from there. A model step that fails holds its
page and the others go on; three failures in a row end the run.

---

## Undo

```
wiki-weaver dream --wiki W --undo ivo
```

This puts back the page's Current state and Turning points as they were before
its last dream. It goes back one dream, no further, and the summaries in the
History list stay. The page is then left alone until it next changes.

It refuses when either section changed since the dream, by an ingest or by hand,
because undoing would lose that change. The earlier text is in
`.wiki/dream/previous/<page>.md` for you to copy from.

---

## What it leaves behind

`.wiki/dream/` is committed and travels with the wiki. Without it, every page is
due again, every history file is read again, and nothing can be undone.

| File | What it holds |
|---|---|
| `.wiki/dream/state.json` | What each page was when it was last dreamed. |
| `.wiki/dream/notes/<file>.md` | The notes on one history file. |
| `.wiki/dream/previous/<page>.md` | What the two sections said before the last dream. |
| `.wiki/dream/proposals.md`, `.json` | What step 4 found, the last time it ran. |
| `.wiki/last-dream.json` | The record of the last run. It travels, but is not committed. |
| `.wiki/runs/dream-<ts>/` | The same record as `result.json`, each comparison under `compare/`, and the logs. It does not travel. |

In the record, `pages[]` says what became of each page, and why:

| Field | Values |
|---|---|
| `story` | `written`, `none` (the subject has no turning points), `held` (the page keeps those it had) |
| `now` | `replaced`, `kept_old`, `held` (no usable answer, so the old one stays) |

A page with one section `held` counts as dreamed and is not due again: name it with
`--pages` to have it tried once more. A page listed in `failed[]` was put back whole
and is still due.

The record also counts the old claims by status (`claims`), the model calls and the
wall time. `warnings[]` lists what a person should look at.

| Exit code | Meaning |
|---|---|
| 0 | Every page that was due is dreamed, whether or not its Current state was replaced. Also a dry run that found work, and an undo. |
| 1 | Infrastructure, preflight, a wiki that is not whole, an engine stop or an interruption. |
| 2 | Usage: flags that do not go together, a page that cannot be dreamed, an undo that is refused. |
| 3 | Nothing is due. |
| 5 | Nothing that was tried got done: every page was held, or step 4 failed. |
| 6 | Some were dreamed. Others were held or not reached, and are still due. |
| 75 | Another run holds the wiki. |

---

## Known limits

1. **It is experimental.** It has run with real models, but the automated tests use
   fake ones, so they do not show how good the sections are. Nothing checks that a
   quote in Turning points bears out its claim; only Current state gets that check.
   A first run reads every history file, so it can take long. Start with a few pages
   and read them.
2. **A changed lens or correction makes no page due.** Use `--pages` or `--all`.
3. **Notes are written once.** Later steps never see what they left out. To have
   a file read again, delete its notes; the next run that dreams a page reads it.
4. **A long record is cut to fit, and a large page can lose most of it.** A page's
   record is held to 100,000 characters, less when the lens is long. The page's own
   entries go in first, then the notes on its history, then what other pages say, and
   each month keeps an equal share. On a page with a long history the notes fill the
   room, so few or no lines from other pages get in. The run does not stop or warn:
   look at `record_cut` in the record, or at `log.md`, before you judge a dreamed page.
   A better design would let the model search the notes and history itself.
5. **The lens and your corrections share 60,000 characters.** A longer lens is
   refused. When the corrections do not fit beside it the oldest, by file name, are
   left out of every step; `warnings[]` names them, in a dry run too. All sizes are
   counted in bytes, so accented and non-Latin letters count for more than one.
6. **A subject is found by name:** its title, its file name, and `aliases` in its
   frontmatter. Lines that call it something else are missed.
7. **A large wiki is read in groups in step 4,** by page type. A contradiction
   between pages in different groups can be missed.
8. **Some links do not last.** On a page without Turning points the link sits
   under Current state, which ingest rewrites when a source next touches the page.
9. **Code checks that a quote is real, not that it bears out the claim.** That is
   the comparison's job, and the comparison is a model.
10. **In a job without `_sources/`,** pages are dreamed without source text, and
    only quotes the record already holds can be used.
11. **`## Turning points` is now the engine's own heading.** If your lens gives a
    page type a section of that name, its pages are not dreamed and ingest no
    longer adds to that section. Give yours another name.

---

## Code pointers

| What | Where |
|---|---|
| What is due, records, checks, writing a page, undo | `wiki_weaver/dream.py` |
| Pipeline steps (journal, commit, route) | `wiki_weaver/dream_steps.py` |
| Taking the two sections off a page and putting them on | `wiki_weaver/derived.py` |
| CLI verb, passes and the record | `wiki_weaver/cli.py` `cmd_dream`, `_dream_locked` |
| Pipeline graph | `pipeline/dream.dot` |
| The model's instructions | `wiki_weaver/data/dream/*.md` |
| Contracts | `contracts/cli-surface.v1.md` (what v1 does not freeze), `contracts/corpus-package.v1.md` (clause 10) |

# Evals

Does a wiki help someone answer questions, compared with searching the raw sources or using an
older version of the wiki? These evals ask the same questions of each, with the same model, tools
and limits, and grade the answers against keys written from the raw sources.

The folder holds the runner and a small made-up example. Real suites usually quote private
material, so keep them outside this repository and point the runner at them.

## Try the example

You need `uv`, and `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` and `GOOGLE_API_KEY` for the models the
example names. From the repository root:

```bash
# Check the suite and its keys. No model calls.
uv run python evals/eval.py check --suite evals/example/suite.yaml

# Answer, judge and score. Paid model calls: one run each cost about $1 in December 2026.
uv run --with-requirements evals/requirements.txt python evals/eval.py run \
  --suite evals/example/suite.yaml --out runs/example --runs 1

# Compare two arms. No model calls.
uv run python evals/eval.py compare --suite evals/example/suite.yaml --run runs/example
```

Open `runs/example/REVIEW.md` first, then `COMPARE.md`. (`runs/` is git-ignored.)

Expect every arm to pass nearly everything: five short sources are easy to search. The exception is
`COST`, a detail the wiki pages leave out on purpose, which the `pages` arm should fail. The example
shows that the runner works. It says nothing about whether a wiki helps.

## How it works

1. **Arms.** An arm is a set of files a reader may use: raw sources only, wiki pages only, or both.
   Every arm gets the same model, prompt, tools (list, search, read) and limits, so a difference
   between two arms comes from the files.
2. **Answers.** Each question is answered several times per arm (three by default), because the
   same reader can pass once and fail once.
3. **Judges.** A judge sees one fact from the key and one answer, and says whether the answer states
   it. Judge 1 decides pass or fail. Judge 2, from another model family, shows how far to trust it.
   Judges see numbers in place of file names.
4. **Pass or fail.** An answer passes when it states every required fact and commits none of the
   errors the key lists. An arm passes a question when most of its runs pass.

Two built-in tests check the grading itself:

- **Answers that must fail.** Each question is also graded on "I don't know." and on a confident,
  out-of-date answer. If either passes, the key or the judge is too lenient (`bad-answers.csv`).
- **The key arm.** It answers from the exact passages the key quotes, with no searching. If it fails
  a check, the check is unfair or unclear, whatever the wikis score (`key-gate.csv`).

## Write your own suite

Copy `example/` and edit it:

```
my-suite/
  suite.yaml        arms, models, dates and prices (the example's comments explain each)
  questions.yaml    id, scenario, question
  keys/<ID>.yaml    one key per question
```

A key looks like this:

```yaml
id: OWNER
question: Who owns the Ferry importer now, and who had it before?
pass_rule: {min_required: 2}    # optional; the default is every required check
checks:
- id: OWNER.1
  statement: Priya Nand owns the importer now.
  required: true                # optional facts are reported but never decide pass or fail
  tolerance: "'Priya' is enough."
  sources_needed: "1"           # 1; N = several, same period; T = several, across time; 0 = none
  evidence:
  - file: 2031-03-24 Ferry Chat.md
    quote: Priya is taking over the importer from him
    date: 2031-03-24
must_not:
- States that Tobias Lund is the current owner of the importer.
```

What makes a key fair:

- **Write it from the raw sources, never from a wiki.** Otherwise the wiki is graded against itself.
- **One fact per check.** A check that bundles three facts fails an answer that got two right.
- **Require only what the question asks.** Put dates, names and reasons it doesn't ask for in
  optional checks.
- **Say what counts as close enough** in `tolerance`, so wording doesn't fail a right answer.
- **Use `must_not` for real errors**, above all giving an old state as the current one.
- **Mix the questions.** Include some a search should win (a single number), some a wiki should win
  (how something changed over months), and some with a false premise.

Run `check` after every edit. It confirms that each quote is in its source, word for word.

Before a full run, run the key arm alone (`--arms key --runs 1`) and fix whatever it fails.

## Read the results

In this order:

1. **Did the run finish?** It exits 1 and prints `INCOMPLETE` when answers or verdicts are missing.
   Run the same command again to fill the gaps. Don't quote scores from an incomplete run.
2. **Can the grading be trusted?** In `REVIEW.md`, "Grader checks" should list no bad answers that
   passed and no checks the key arm missed. "Judge agreement" should be high. Fix the keys first if
   not; only the edited checks are judged again.
3. **Which questions changed?** `COMPARE.md` lists the questions only one arm passes. Read those
   answers. They say what to fix, and an average doesn't.
4. **What kind of question changed?** The table by sources needed shows whether the wiki helps where
   it should: on facts spread over several sources.
5. **What did it cost?** Compare tokens and characters read per answer. Dollar figures are estimates
   from the prices in the suite, and prompt caching moves them.

| File | What it holds |
|---|---|
| `REVIEW.md` | results, grader checks, judge agreement, cost, then every answer and verdict |
| `COMPARE.md` | two arms side by side, written by `compare` |
| `arm-totals.csv` | one row per arm |
| `summary.csv` | one row per question and arm, over its runs |
| `scores.csv` | one row per answer |
| `answers/`, `judgments/` | each answer with its tool log; each verdict with its prompt |

**How big a difference is real?**

- With one arm passing six questions the other fails, and none the other way, the sign test gives
  p = 0.03. Five to none gives 0.06. Below that, treat the counts as a tie and read the questions.
- An arm that passes 40 questions in one run and 37 in the next has not changed. Look at how many
  are marked unstable before reading anything into a small gap.
- If the two judges point different ways, report both.
- A result holds for one answering model, one snapshot of the wiki and these questions.

## Practical notes

- **Resuming.** Answers and verdicts are cached in `--out`. The same command continues a stopped run
  and pays only for what is missing. Use a new folder when the wiki, model or limits change: cached
  answers are not regenerated for you.
- **Cost.** It grows with questions × arms × runs, and judging usually costs more than answering. Try
  two or three questions first and look at the total in `REVIEW.md`.
- **Long runs.** Start them with `nohup ... &`. On macOS the runner keeps the machine awake, except
  with the lid closed on battery.
- **Other models.** Change `models` in the suite. Judges can be `openai`, `gemini` or `anthropic`; the
  answering model must be an Anthropic one. Choose judges from a different family than the reader.
  `j2` is optional.
- **Privacy.** `answers/` and `judgments/` contain text from your sources. Treat a run folder as
  privately as the sources themselves.

## Known limits

- The reader is a simple search-and-read loop. It stands in for whatever agent uses the wiki.
- Keys are checked for accurate quotes, not for good judgment. Have a person read them.
- The runner measures answers. For the wiki's structure, use `wiki-weaver lint`.

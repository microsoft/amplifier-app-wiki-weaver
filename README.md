# WikiWeaver

WikiWeaver turns a growing collection of text, such as meeting notes, chats, papers or your own notes, into a linked wiki
that AI agents can work from and people can read. You say what matters to you, and it keeps the pages up to date as you add
more.

This branch, `v4`, is the current version. `main` is still V1.

## Try it

This makes a small wiki from two made-up book club notes. It takes about 10 minutes, most of it waiting.

**You need** [uv](https://docs.astral.sh/uv/getting-started/installation/), git, and an Anthropic API key set as
`ANTHROPIC_API_KEY`. Your text is sent to Anthropic's API and each step uses paid model calls, so only add content you're
allowed to send there.

### 1. Install

```bash
uv tool install git+https://github.com/microsoft/amplifier-bundle-dot-runner
uv tool install git+https://github.com/microsoft/amplifier-app-wiki-weaver@v4
wiki-weaver doctor
```

`doctor` checks your setup. Every line should start with `[ok]`.

### 2. Create a wiki

Say what it's for in a sentence:

```bash
wiki-weaver init my-wiki --purpose "Track what our book club reads, what people thought, and what we decided to read next"
```

### 3. Add some text

Put text or markdown files in `my-wiki/_inbox/`. For this example:

```bash
cat > my-wiki/_inbox/2031-03-03-meeting.md <<'NOTE'
# Book club, March 3 2031

Ana, Ben and Chidi met. We finished The Harbour Clock. Ana loved the ending. Ben thought it was too long.
We decided to read Salt Roads next, because Chidi has three copies to lend.
NOTE

cat > my-wiki/_inbox/2031-03-17-meeting.md <<'NOTE'
# Book club, March 17 2031

Chidi could only find one copy of Salt Roads, so we switched to Paper Moons, which the library has.
We will read Salt Roads in May instead. Ben is hosting next time.
NOTE
```

Then turn them into pages. Each file takes a few minutes:

```bash
wiki-weaver ingest --wiki my-wiki
```

### 4. Ask a question

```bash
wiki-weaver ask "What are we reading next, and why did it change?" --wiki my-wiki
```

When we ran this, the answer began:

> The club is reading Paper Moons next. It replaced Salt Roads at the March 17, 2031 meeting because copies of Salt Roads were
> short and the library has Paper Moons

You can also open `my-wiki/index.md` and read the pages yourself, or point your own agent at the folder. `READING.md` tells
agents how to use the wiki.

To use your own material, start with two or three short files and check the pages before adding more.

## Make it yours

Three ideas do most of the work:

| Term | What it is | Where it lives |
|---|---|---|
| **Lens** | A short document that says what the wiki is for, what matters, and which pages to keep | `my-wiki/lens.md` |
| **Correction** | A short note that says what's wrong, the fix, and why | `my-wiki/lens/corrections/` |
| **Reweave** | Updates the pages you already have after you change the lens or add a correction | `wiki-weaver reweave` |

### Change what the wiki covers

`init` drafted a lens from your sentence. Open `my-wiki/lens.md` and edit it in plain English. The
[lens guide](docs/LENS-GUIDE.md) has two examples to copy, for a team and for a research topic.

### Fix a mistake

Don't edit the pages. Write a correction instead, so later updates follow it too. Save this as
`my-wiki/lens/corrections/harbour-clock.md`:

```
What's wrong: The wiki says Ben thought The Harbour Clock was too long.
Fix: It was Chidi who thought it was too long, not Ben.
Why: Ben and Chidi both confirmed it after the meeting.
```

### Update the pages you already have

New pages follow a changed lens or correction right away. Existing pages need a reweave. Preview it first:

```bash
wiki-weaver reweave --wiki my-wiki --dry-run
```

Read the plan in `my-wiki/.wiki/reweave/plan.md`, then apply it:

```bash
wiki-weaver reweave --wiki my-wiki
```

A small fix like this one takes about a minute. Each new page costs roughly $1.30 and takes about 5 minutes. Reweave adds pages
and fixes lines, but it doesn't change how existing pages are laid out. It can also leave an old summary in `index.md`, so check
there after a correction. The [reweave guide](docs/REWEAVE.md) covers the rest.

## If something goes wrong

- **`doctor` reports a problem:** check that `dot-runner` is installed and `ANTHROPIC_API_KEY` is set in the same terminal.
- **`wiki-weaver` isn't found after installing:** run `uv tool update-shell`, then open a new terminal.
- **A page you expected is missing:** say in the lens that it should exist, then run a reweave.
- **Anything else:** see [known gaps](docs/KNOWN-GAPS.md).

## Learn more

- [Lens guide](docs/LENS-GUIDE.md): how to write a good lens
- [Reweave guide](docs/REWEAVE.md): updating an existing wiki
- [Evals](evals/README.md): measure whether a wiki helps answer questions
- [Plan and design](docs/PLAN.md): why V4 works this way, what was built, and how it performed

**Contributing:** merging to `v4` is a production release. Read
[Releasing changes on v4](CONTRIBUTING.md#releasing-changes-on-v4) first.

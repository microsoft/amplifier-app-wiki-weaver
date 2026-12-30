# How to write a lens

For anyone setting up a WikiWeaver V4 wiki or changing what one covers.

A **lens** is a short document, `lens.md`, at the top of a wiki's folder. It tells WikiWeaver what the wiki is for, what
matters, and which pages to keep. WikiWeaver reads it every time it adds a source.

## Start here

1. Copy one of the examples below into `lens.md` and change it to fit your needs. Or edit the one `wiki-weaver init` drafted for you.
2. Add 5 to 10 real sources and read the pages it makes.
3. Fix the lens where the pages disappoint you, then try again on a fresh copy.
4. Only then add everything else. Changing a lens is cheap early and slower later.

## Example 1: a team

The team here is made up.

```markdown
# Lens

## Purpose
The status memory of the Harbor team. A reader should see where each project stands
without rereading every meeting.

## What matters
- What was decided, by whom, why, and whether it still holds.
- What each person is working on now.
- When something ships, say plainly whether people can use it today.
- Skip small talk and repeated status with nothing new.

## People
The team: Priya Raman, Tobias Lind, Alex Kim, Alex Park.
Alex Kim and Alex Park are different people. Use full names.
Learn roles from the sources. Do not assume them.

## Question shapes
- Where does <project> stand, and what is blocking it?
- What is <person> working on now?
- What did we decide about <topic>, and does it still hold?

## Page types
- **projects:** one page per project with activity over several weeks.
  Current state covers: what it is, who owns it, where it stands, what is blocked.
  Sections: Owners · Decisions · Blockers · Open questions
  Keep: Decision list — one line per decision, with its date and whether it still holds (covers: Decisions)
- **people:** one page per person on the team.
  Current state covers: what they work on now, what they have committed to.
  Sections: Current work · Commitments
- **decisions:** what was decided, when, by whom, and what it replaced.
  Current state: none

## Owner
Priya Raman
```

## Example 2: researching a topic

A lens doesn't have to be about a team. This one is for someone reading papers and articles about sleep.

```markdown
# Lens

## Purpose
A growing picture of what research says about sleep, for one curious reader who wants to
make better choices and know how strong the evidence is.

## What matters
- What each study found, how many people it covered, and how it was done.
- Where studies disagree, and what might explain it.
- When a newer study changes the picture, say what changed.
- Keep what the authors claim separate from what the data shows.
- Skip marketing, and advice with no source.

## People
Researchers only when their work comes up repeatedly. No pages for people mentioned once.

## Question shapes
- Does <habit> improve sleep, and how good is the evidence?
- What do studies disagree about on <topic>?
- What has changed since I last read about <topic>?

## Page types
- **topics:** one page per subject that comes up in several sources, such as caffeine or naps.
  Current state covers: the best current answer, how strong the evidence is, what is disputed.
  Sections: Findings · Disagreements · Open questions
- **studies:** one page per study that other sources keep referring to.
  Current state: none
  Sections: Method · Results · Limits

## Owner
The reader
```

The parts are the same as in the team example. What changed is what counts as important, and what deserves a page.

## How to think about it

A wiki is a bet on what people will ask later. WikiWeaver decides what to write down when a source arrives, before anyone
has asked a question. The lens is how you tell it what to bet on. These are our recommendations, not tested results:

- **Start from questions, not topics.** Write down ten questions people will really ask. If the lens wouldn't lead to a page
  that answers one, change the lens.
- **Say what deserves its own page.** Too few pages and things get buried. Too many and nothing is pulled together. "Comes
  up in several sources" is a good starting rule.
- **Say what to leave out.** A wiki that keeps everything is just a second copy of the sources.
- **Say how to handle change and disagreement.** Should an old answer be kept, marked as replaced, or dropped? When two
  sources conflict, should both be shown?
- **Describe what matters, and why, rather than many strict rules.** The AI handles cases you didn't think of better when it
  knows the goal.
- **Don't put facts in the lens that will go out of date,** such as who owns what. Let those come from the sources. Names are
  the exception, because they prevent mix-ups.
- **Set limits on sensitive topics.** Say what shouldn't be recorded about people, such as guesses about their performance.
- **Keep it to a page or two.** It is read with every source, and a long list of priorities is no priority at all.

## What each part does

| Part | What to write |
|---|---|
| **Purpose** | Who reads this wiki, and what they need from it. Two or three sentences |
| **What matters** | What to record, and what to skip |
| **People** | Everyone who should have a page, by full name. Point out names that are easy to confuse |
| **Question shapes** | The questions people will really ask |
| **Page types** | The kinds of page to keep. This part has a fixed format: see below |
| **Owner** | Who decides on changes to the lens |

Everything except **Page types** is ordinary writing. The AI reads it as instructions.

## The format for page types

The heading must be exactly `## Page types`. Each type is a bullet: a name, a colon, then a description. The lines under it are
indented, and all of them are optional:

| Line | What it does |
|---|---|
| `Current state covers:` | What the summary at the top of each page should say |
| `Current state: none` | These pages have no summary at the top |
| `Sections:` | The headings allowed on the page, separated by `·` or commas |
| `Sections pattern:` | Repeating dated headings, such as `Week of YYYY-MM-DD` |
| `Keep:` | A short list that always stays on the page, even when older entries move to history |
| `Keep current:` | The same, but for facts that change, so lines can be replaced |

`Keep` lines look like `Keep: Name — what one line holds`. Adding `(covers: Decisions)` means the list must account for
decisions that move to history.

**Start each type's name with a different word.** WikiWeaver matches types by their first word, so `project notes` would
replace `projects`. Use only letters, spaces and hyphens in the name.

**To check it was understood:** each ingest shows the page types it found when it starts. If one of yours is missing, look
for a wrong heading, a missing colon or a missing indent.

## Lessons from our own wiki

- **Name everyone.** Our team's lens first left out some people, so they had no page.
- **Use full names.** Answers mixed up people with similar names.
- **Describe projects by a rule, not only a list.** With a fixed list, new projects were folded into existing pages.
- **Ask for plain status.** V4 tends to hedge about things that are ready to use. A line like the one in the team example should
  help, but we haven't tested it.
- **Ask for reasons.** If you want to know why something was decided, say so.

## Changing a lens later

| You want to | Do this |
|---|---|
| Add people or pages, or fix lines that are now wrong | Edit `lens.md`, then run a **reweave** |
| Fix one specific mistake | Add a **correction** file, then run a reweave |
| Change page layout | Edit `lens.md`. Existing pages change only as new sources arrive |
| Change what the whole wiki is about | Edit `lens.md`, then rebuild the wiki |

**Before your first edit,** let one ingest run on the current version of WikiWeaver. It records the lens you have now, so
later edits can be noticed. An edit made before that is treated as already done.

How to run a reweave and write a correction: [REWEAVE.md](REWEAVE.md).

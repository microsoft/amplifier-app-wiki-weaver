## What the lens planner plans

The wiki was built under the earlier lens shown in the diff below. Plan what it needs so that it
reads as if it had been built under the lens as it is now, using only what it already holds.

- **create**: a page the lens now calls for that the wiki lacks, for example a page for a person
  the lens now names who has none, or pages of a type the lens adds. Quote the lens text that
  calls for it in `because`, exactly as lens.md has it, and title the page as the lens names its
  subject (the slug follows the title). Check the manifest first: a subject that already has a
  page, under a short or a different name, gets no new page.
- **edit**: text on existing pages that the change makes wrong or out of date, for example remarks
  written under the old lens that someone is outside the team or has no page. Where the same kind
  of text also stands in history/ volumes, which are never edited, add a `history_note`: a short
  standing correction (What's wrong / Fix / Why) telling later readers and writers that it is out
  of date.
- **no_change**: any part of the change that needs nothing on existing pages, with why.

The patterns you give decide what the builder and the editor are shown. For a create they find
the subject's lines anywhere in the wiki (full name, surname, a first name only where it cannot
mean anyone else). For an edit they find the text to change, and no more of the wiki than that.

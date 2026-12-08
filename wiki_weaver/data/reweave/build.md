- The page is a page of this wiki like any other: frontmatter (title, type, sources,
  last_updated), `# <title>`, then `## Current state (as of <date>)` first, a roll-up of where
  things stand, then the sections the lens names for this type, with dated entries, newest first.
  Follow the shape of the page named below. No `## History` section: code writes it when one is
  needed.
- Every claim comes from the material and carries a citation, `[s<id>: "five or more words
  copied exactly"]`. Reuse citations that stand on the wiki's pages, history volumes or source
  summaries, copied exactly (id and words). When `_sources/` is in the job, a quote must also
  appear verbatim in the source file its id names (`.wiki/work/sid-map.tsv`); check new ones
  with grep. Never link to a source summary page; cite.
- Say what the material says, with its dates and who said it; keep decided, proposed and open
  apart. Material written before the change behind this page may reflect the old lens: do not
  repeat what the change makes untrue (for example that this subject is outside the team or has
  no page).
- Link other pages as `[[slug]]` only where that page exists.
- Code sets `sources:` to the files you cite, `last_updated` and the Current state date; it then
  checks the page as ingest checks a write.
- Keep the page within {budget} characters, and short enough to take in at once.

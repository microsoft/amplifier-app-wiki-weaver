- The page is a page of this wiki like any other: frontmatter (title, type, sources,
  last_updated), `# <title>`, then `## Current state (as of <date>)` first, a roll-up of where
  things stand, then the sections the lens names for this type, with dated entries, newest first.
  Follow the shape of the page named below. No `## History` section: code writes it when one is
  needed.
- Cover the whole period the material holds, not only its latest weeks. Before writing, go
  through the material month by month, oldest first (material.txt is in that order; the
  Material section below gives each month's size and where most of its lines are), and note the
  subject's standing roles and responsibilities (what they own, lead, look after or are the
  contact for) and the long-running work that recurs across months.
- The Current state opens with those standing roles, responsibilities and long-running work,
  each cited from whichever month states it best (an older source is fine), then says where
  things stand now. The sections carry the main dated entries of every month the material
  covers: recent weeks may have more detail, but they do not crowd out earlier work that still
  defines the subject. Code sends back a page that cites nothing from months holding a large
  share of the material.
- Cover the topics the material comes from, too: the Material section lists its hubs (a page
  with the history volumes rolled off it), largest first. Say what the subject does in each of
  the larger ones, cited from those lines, and link the hub as `[[slug]]`. Code sends back a
  page that neither cites from nor links a hub supplying a large share of the material (the
  table marks those).
- Every claim comes from the material and carries a citation, `[s<id>: "five or more words
  copied exactly"]`. Reuse citations that stand on the wiki's pages, history volumes or source
  summaries, copied exactly (id and words). When `_sources/` is in the job, a quote must also
  appear verbatim in the source file its id names (`.wiki/work/sid-map.tsv`); check new ones
  with grep. Never link to a source summary page; cite.
- Every paragraph and every bullet carries at least one citation on its own line: the Current
  state roll-up too, and an entry that repeats what another section says (repeat the citation
  there; "see Current work" does not carry it). The one exception is a line that only links
  pages (`See [[a]], [[b]].`). Write no lead-in or scope line without one ("Where he stands:",
  "His own views; none is a team ruling."): put such a caveat inside a cited line. Leave out a
  claim the material gives no words to quote for. Code refuses a page with a paragraph or bullet
  that has no citation, and names those lines.
- Say what the material says, with its dates and who said it; keep decided, proposed and open
  apart. Material written before the change behind this page may reflect the old lens: do not
  repeat what the change makes untrue (for example that this subject is outside the team or has
  no page). Do not write about the lens or its lists themselves (that someone is, or is not, on
  the team list): say what the subject does.
- Link other pages as `[[slug]]` only where that page exists.
- Code sets `sources:` to the files you cite, `last_updated` and the Current state date; it then
  checks the page as ingest checks a write.
- Keep the page within {budget} characters, and short enough to take in at once.

- Each replacement names its page, an `old` span copied exactly from one of that page's lines
  shown below, and the `new` text that replaces it. `old` must occur exactly once on the page:
  take enough words around the change to make it unique.
- Never change a citation `[s<id>: "..."]` or any part of one: citations stay exactly as they
  are (an `old` may take in part of one for context, unchanged in `new`). Do not touch
  frontmatter or headings.
- Change only what the instruction calls for. Removing a remark keeps the facts around it and
  leaves the sentence readable. A matching line that is still true, or is not what the
  instruction is about, gets no replacement.
- Code applies each replacement with these guards, then checks the pages as ingest checks a
  write. A replacement that fails a guard comes back to you once with the reason: fix it or
  leave it out. After that it is skipped and listed in the log.

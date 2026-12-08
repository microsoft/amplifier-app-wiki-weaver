- Each replacement names its page, an `old` span copied exactly from one of that page's lines
  shown below, and the `new` text that replaces it. `old` must occur exactly once on the page:
  take enough words around the change to make it unique.
- Never edit inside a citation `[s<id>: "..."]`, and never let `old` cut one in part: citations
  stay exactly as they are. Do not touch frontmatter or headings.
- Change only what the instruction calls for. Removing a remark keeps the facts around it and
  leaves the sentence readable. A matching line that is still true, or is not what the
  instruction is about, gets no replacement.
- Code applies each replacement with these guards, skips any that fail them and lists why, then
  checks the pages as ingest checks a write.

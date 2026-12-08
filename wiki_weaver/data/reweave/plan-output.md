## The plan's form

Write `.wiki/work/plan_items.json`, one JSON object:

```json
{
  "items": [
    {"kind": "create", "trigger": "lens.md",
     "slug": "<the new page's file name without .md: lowercase words joined by hyphens>",
     "type": "<a page type the lens names>", "title": "<the page's title>",
     "because": "<the lens text that calls for this page, copied exactly from lens.md>",
     "why": "<one sentence: why the wiki needs this page>",
     "patterns": ["<regular expression>"],
     "notes": "<optional: what the builder should know, such as names not to confuse>"},
    {"kind": "edit", "trigger": "<lens.md, or the correction's file name>",
     "why": "<one sentence>",
     "instruction": "<what to change in the matched text, and what to keep>",
     "patterns": ["<regular expression>"],
     "types": ["<optional: page types to limit the edit to>"],
     "pages": ["<optional: page files to limit the edit to>"],
     "history_note": "<optional: a standing correction for the same text in history/>"}
  ],
  "no_change": [{"trigger": "<the trigger>", "what": "<that part of the change>", "why": "<why>"}]
}
```

Patterns are Python regular expressions, matched line by line; begin one with `(?i)` to ignore
case. An edit with no `pages` or `types` covers every live page, source summaries included.
The editor decides every line an edit's patterns match (it replaces the text or keeps the line):
a phrasing the patterns miss stays on the pages, and patterns that match far more than the text
to change make a longer edit.
Code checks every item before anything is written: a create's `because` must be lens text, its
slug new, and it may not duplicate a page of its type; an edit's patterns must match live pages.

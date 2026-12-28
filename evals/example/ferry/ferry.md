---
title: Ferry
type: topic
sources:
  - 2031-03-03 Ferry Kickoff.md
  - 2031-03-10 Ferry Chat.md
  - 2031-03-17 Ferry Sync.md
  - 2031-03-24 Ferry Chat.md
  - 2031-03-31 Ferry Sync.md
last_updated: 2031-03-31
---

# Ferry

## Current state (as of 2031-03-31)

Ferry imports the harbour offices' old booking spreadsheets into one searchable place [s1: "import them into one place we can search"]. All five formats import and the data is in Postgres [s5: "All five formats import now, and the data is in Postgres"]. The pilot is planned for May 5 with both offices [s3: "The new pilot date is May 5, for both offices"], confirmed on 2031-03-31 [s5: "And we're still good for May 5?"]. [[priya-nand]] owns the importer. Offices can use the import command today; search is not available to them yet [s5: "Search is still only on my machine"]. Whether to add export is undecided.

## Decisions

- 2031-03-17 · Move storage from SQLite to Postgres · in force · two offices will write at once [s3: "because two offices will be writing at once"]. [[tobias-lund]] objected that it meant a week of setup and a server to look after [s3: "Postgres is a week of setup"].
- 2031-03-17 · Move the pilot from April 14 to May 5 · in force · the storage change needs the time [s3: "That pushes the pilot. The new pilot date is May 5"].
- 2031-03-03 · Store bookings in SQLite · reversed 2031-03-17 · one office and one person entering data [s1: "so a file is enough"].

## Open questions

- Should Ferry export back to a spreadsheet? · raised 2031-03-17 · open: [[ines-moreau]] wants to hear from both offices first [s5: "I want to hear from both offices before we decide anything"].

## Timeline

- 2031-03-31: five of five formats; "ferry import" usable [s5: "You run "ferry import" with the folder of spreadsheets"].
- 2031-03-24: four of five formats; importer handed to Priya [s4: "Four of five formats import cleanly now"].
- 2031-03-10: three of five formats; second office asks to join the pilot [s2: "The second office wants in on the pilot too"].
- 2031-03-03: project starts [s1: "The harbour offices still keep bookings in five old spreadsheet formats"].

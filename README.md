# WikiWeaver

WikiWeaver turns any collection of text into a linked wiki that agents can work from.

This branch, `v4`, is the current version. `main` is still V1. For why V4 is designed this way, what was built and what
wasn't, see [docs/PLAN.md](docs/PLAN.md).

When you change a wiki's lens or add a correction, pages already written stay as
they were. **Reweave** brings those pages in line with the change, without
re-ingesting any sources. It plans what to create or edit, checks every new line
is cited, and never touches your source files or history. A correction is a short
"what's wrong, fix, why" note in `lens/corrections/`; reweave fixes that mistake
everywhere it appears. Reweave adds pages and fixes lines; it does not reshape
pages or rewrite them around a new focus (for that, rebuild). See
[docs/REWEAVE.md](docs/REWEAVE.md) for the full guide.

Merging to `v4` is a production release — see [Releasing changes on v4](CONTRIBUTING.md#releasing-changes-on-v4).

To measure whether a wiki helps answer questions, see [evals/README.md](evals/README.md).

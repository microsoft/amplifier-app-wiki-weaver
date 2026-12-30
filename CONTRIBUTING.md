# Contributing to Wiki-Weaver

> **Experimental software.** Wiki-Weaver is shared openly as an experimental exploration.
> See [SUPPORT.md](SUPPORT.md) for the support policy.

We welcome contributions. This guide covers the CLA requirement, code of conduct,
dev environment setup, and how to run the test suite.

## Contributor License Agreement

Most contributions require you to agree to a Contributor License Agreement (CLA)
declaring that you have the right to, and actually do, grant us the rights to use
your contribution. For details, visit https://cla.opensource.microsoft.com.

When you submit a pull request, a CLA bot will automatically determine whether you
need to provide a CLA and decorate the PR appropriately (status check, comment).
Simply follow the instructions provided by the bot. You will only need to do this
once across all repos using Microsoft's CLA.

## Code of Conduct

This project has adopted the
[Microsoft Open Source Code of Conduct](https://opensource.microsoft.com/codeofconduct/).
For more information see the
[Code of Conduct FAQ](https://opensource.microsoft.com/codeofconduct/faq/) or contact
[opencode@microsoft.com](mailto:opencode@microsoft.com) with any additional questions
or comments.

## Development Setup

Wiki-Weaver runs on top of [Amplifier](https://github.com/microsoft/amplifier).
The ingest pipeline calls into `amplifier_foundation` and `unified_llm`, which `pyproject`
declares as `@main` git deps — so `uv tool install git+...` (and `uv tool upgrade wiki-weaver`)
resolve them — while an installed Amplifier still supplies provider keys and the engine bundle
at runtime.

```bash
# Clone and enter the repo
git clone https://github.com/microsoft/amplifier-app-wiki-weaver.git
cd amplifier-app-wiki-weaver

# Run tests (deterministic subset — no LLM calls, no API key required)
python -m pytest eval/ -q

# Run tests with the Amplifier Python interpreter if installed
/path/to/amplifier/bin/python3 -m pytest eval/ -q
```

The deterministic tests (policy, provenance, ingest-drain, any-text ingest) run without
an API key or Amplifier installation. Tests that invoke the LLM pipeline are automatically
skipped when `amplifier_foundation` is not importable — CI runs the deterministic majority.

## Running the Full Pipeline

To run actual wiki ingest (requires Amplifier + an LLM provider API key). These commands run
from a clone via `python -m wiki_weaver <command>`; installed users invoke the same commands as
`wiki-weaver <command>`:

```bash
# Environment preflight
python -m wiki_weaver doctor

# Create a wiki and ingest a source
python -m wiki_weaver init   runs/my-wiki
cp /path/to/article.md runs/my-wiki/_inbox/
python -m wiki_weaver ingest --wiki runs/my-wiki
```

See [DEMO.md](DEMO.md) for a full demo walkthrough and [docs/](docs/) for design docs.

## Releasing changes on v4

Open known gaps to batch into the next release: [docs/KNOWN-GAPS.md](docs/KNOWN-GAPS.md).

**Every merge to `v4` ships to production.** Hosted Resolve builds its V4 workers
from the tip of this branch. A revert is also a new commit, so it produces a new
build -- it does not restore the previous one.

```mermaid
flowchart LR
    A["Merge to v4"] --> B["Staging build<br>(about 20 min)"]
    B --> C["Production<br>(06:00 UTC daily)"]
    C --> D["Team Pulse updates its pin<br>to the new build"]
```

**Team Pulse accepts only one pinned build.** The environment variable
`TEAM_PULSE_CONVERSATION_V4_CLI_BUILD` must exactly match the build string a job
reports. A result from any other build is rejected, the job is marked blocked, and
Team Pulse's V4 queue stops updating until the pin is bumped and the blocked job
cleared.

Coordinate every merge with the Team Pulse pin bump:

1. Merge to `v4`.
2. Wait for staging to refresh (~20 minutes). Run a V4 job on staging and read
   `wiki_weaver_cli_version` from the resolver's completion payload: it is the full
   `--version` output, e.g. `wiki-weaver 2026.11.11-0d8f01e`, and it is the field
   Team Pulse compares. (`wiki_weaver_version` in `result.json` holds the same build
   without the `wiki-weaver ` prefix; see `contracts/cli-surface.v1.md` clause 12.)
3. The Team Pulse operator sets `TEAM_PULSE_CONVERSATION_V4_CLI_BUILD` to that
   exact string, prefix included, and clears any blocked job.
4. After the next 06:00 UTC production refresh, verify that the next V4 job lands.

**Batch changes** when possible -- each merge requires a pin bump. Avoid merging
to `v4` without coordinating the pin update, or Team Pulse's wiki stops updating.

### Build string format

`--version` prints `wiki-weaver YYYY.MM.DD-<sha>`, where the date is the commit
date and `<sha>` is the short commit hash (7 hex characters). Callers record it
to tie an output to the build that produced it (`contracts/cli-surface.v1.md`
clause 4).

### Where to read the build a job ran on

| Location | Field | Notes |
|---|---|---|
| Resolver completion payload (in Resolve) | `wiki_weaver_cli_version` | Full `--version` output, `wiki-weaver YYYY.MM.DD-<sha>`. What Team Pulse compares with its pin. |
| `result.json` (per-run, under `.wiki/runs/`) | `wiki_weaver_version` | The `--version` string without the `wiki-weaver ` prefix. |
| `.wiki/last-run.json` (travels with the corpus) | `wiki_weaver_version` | Copy of the latest `result.json`. |

## Pull Requests

1. Fork the repo and create a branch from `main`.
2. Add or update tests for any new functionality.
3. Run `pytest eval/ -q` and confirm all deterministic tests pass.
4. Submit a pull request — the CLA bot will prompt you if needed.

## Questions

This repo does not use GitHub Issues. For bugs, feature requests, or questions, open a
pull request (see [Pull Requests](#pull-requests) above). See [SUPPORT.md](SUPPORT.md)
for the project's support policy.

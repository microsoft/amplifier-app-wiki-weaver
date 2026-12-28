#!/usr/bin/env python3
"""Run the wiki evals. See evals/README.md."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from wiki_eval.cli import main

if __name__ == "__main__":
    sys.exit(main())

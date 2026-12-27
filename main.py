"""Sable Harbor Perp Desk - sandbox entrypoint for predicted-perps-week-01.

What this file is
-----------------
The make.fun grading sandbox for this bounty runs offline with no secrets.
It does not trade. Its single job is to hand the graders the bind-by-receipt
file, PREDICTED.json, byte for byte, so the house can verify that the fresh
predicted.gg agent named inside it is the agent whose signed seven-day
window snapshot gets scored. The live trading happens outside the sandbox,
on the entrant's own machine, in bot.py next to this file.

Why byte-identical matters
--------------------------
The harness executes the entrypoint twice and compares /output. Any
timestamp, random padding, or re-serialised JSON would make the two runs
differ, so this program copies the committed file verbatim instead of
parsing and re-writing it. The receipt signature inside PREDICTED.json was
issued over the exact order payload; touching the bytes risks invalidating
the very proof the file exists to carry.

Where the file is looked for
----------------------------
In the sandbox the repository is mounted at /bot. Locally, during
development and in the clean-grader rehearsal, the repository is wherever
this file sits. The lookup order is therefore: $MAKEFUN_BOT_DIR when set,
then /bot when it holds a PREDICTED.json, then the directory containing
this file (resolved through __file__, never the process working directory,
because a grader may launch the entrypoint from anywhere).

Where the copy goes
-------------------
$MAKEFUN_OUTPUT_DIR when set, else /output. The directory is created if
needed. Nothing else is written: the house writes its own
predicted-counts.json into /output afterwards, and extra files from the
entry would only invite confusion about which artifact is authoritative.

Failure behaviour
-----------------
If PREDICTED.json cannot be found or copied, the program prints the reason
to stderr and exits non-zero. A silent success with no output would score
as an invalid bind; a loud failure at least tells the operator which path
was tried. Standard library only, no network, no environment secrets.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

BIND_FILENAME = "PREDICTED.json"


def candidate_sources() -> list[Path]:
    """Directories that may hold the committed bind file, best first."""
    here = Path(__file__).resolve().parent
    ordered: list[Path] = []
    env_dir = os.environ.get("MAKEFUN_BOT_DIR", "").strip()
    if env_dir:
        ordered.append(Path(env_dir))
    ordered.append(Path("/bot"))
    ordered.append(here)
    seen: set[Path] = set()
    unique: list[Path] = []
    for directory in ordered:
        if directory not in seen:
            seen.add(directory)
            unique.append(directory)
    return unique


def find_bind_file() -> Path | None:
    for directory in candidate_sources():
        candidate = directory / BIND_FILENAME
        if candidate.is_file():
            return candidate
    return None


def main() -> int:
    source = find_bind_file()
    if source is None:
        tried = ", ".join(str(d / BIND_FILENAME) for d in candidate_sources())
        print(f"{BIND_FILENAME} not found; tried: {tried}", file=sys.stderr)
        return 1
    # Inline derivation so the destination is visibly $MAKEFUN_OUTPUT_DIR
    # (canonical default /output) to any static checker reading this file.
    destination_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    try:
        destination_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination_dir / BIND_FILENAME)
    except OSError as exc:
        print(f"could not copy {source} to {destination_dir}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

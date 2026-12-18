"""Fail when the backend's line coverage drops below its thresholds (TASK-14.07).

Reads the JSON report of a coverage run and checks each group of files:

    uv run coverage run -m pytest
    uv run coverage json
    uv run python -m scripts.coverage_gate [coverage.json]

Exit codes: 0 every group meets its threshold; 1 a group is below it; 2 a group matched no
files (a directory was renamed or the report covers the wrong code), so the gate cannot
silently pass by measuring nothing.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Directory prefix → minimum line coverage in percent. "app" is the whole application.
THRESHOLDS: dict[str, float] = {"app": 80.0, "app/services": 85.0, "app/rag": 85.0}


@dataclass(frozen=True)
class Group:
    prefix: str
    threshold: float
    files: int
    statements: int
    covered: int

    @property
    def percent(self) -> float:
        return 100.0 * self.covered / self.statements if self.statements else 0.0

    @property
    def passed(self) -> bool:
        return self.files > 0 and self.percent >= self.threshold


def in_group(path: str, prefix: str) -> bool:
    normalised = path.replace("\\", "/")
    return normalised == prefix or normalised.startswith(prefix + "/")


def measure(
    files: Mapping[str, Mapping[str, Any]], thresholds: Mapping[str, float] = THRESHOLDS
) -> list[Group]:
    groups = []
    for prefix, threshold in thresholds.items():
        summaries = [f["summary"] for path, f in files.items() if in_group(path, prefix)]
        groups.append(
            Group(
                prefix=prefix,
                threshold=threshold,
                files=len(summaries),
                statements=sum(s["num_statements"] for s in summaries),
                covered=sum(s["covered_lines"] for s in summaries),
            )
        )
    return groups


def table(groups: list[Group]) -> str:
    lines = [f"{'Group':<14} {'Files':>5} {'Lines':>6} {'Covered':>7} {'Minimum':>7}  Result"]
    for g in groups:
        result = "ok" if g.passed else ("NO FILES" if g.files == 0 else "BELOW")
        lines.append(
            f"{g.prefix:<14} {g.files:>5} {g.statements:>6} {g.percent:>6.1f}% {g.threshold:>6.1f}%"
            f"  {result}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("report", nargs="?", default="coverage.json", type=Path)
    args = parser.parse_args(argv)
    files = json.loads(args.report.read_text(encoding="utf-8"))["files"]
    groups = measure(files)
    print(table(groups))
    if any(g.files == 0 for g in groups):
        return 2
    return 0 if all(g.passed for g in groups) else 1


if __name__ == "__main__":
    sys.exit(main())

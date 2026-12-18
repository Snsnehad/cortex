"""The CI coverage gate (TASK-14.07)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scripts.coverage_gate import THRESHOLDS, in_group, main, measure, table


def summary(statements: int, covered: int) -> dict[str, Any]:
    return {"summary": {"num_statements": statements, "covered_lines": covered}}


def report(tmp_path: Path, files: dict[str, dict[str, Any]]) -> Path:
    path = tmp_path / "coverage.json"
    path.write_text(json.dumps({"files": files}), encoding="utf-8")
    return path


HEALTHY = {
    "app/main.py": summary(100, 80),
    "app/services/a.py": summary(100, 85),
    "app\\rag\\b.py": summary(100, 90),  # Windows paths count too
}


def test_the_thresholds_are_the_plans() -> None:
    assert THRESHOLDS == {"app": 80.0, "app/services": 85.0, "app/rag": 85.0}


def test_a_prefix_matches_whole_directory_names_only() -> None:
    assert in_group("app/rag/x.py", "app/rag")
    assert in_group("app\\rag\\x.py", "app/rag")
    assert not in_group("app/ragged/x.py", "app/rag")
    assert not in_group("tests/app/rag/x.py", "app/rag")


def test_groups_add_up_their_own_files_and_app_counts_all() -> None:
    groups = {g.prefix: g for g in measure(HEALTHY)}

    assert (groups["app"].files, groups["app"].statements, groups["app"].covered) == (3, 300, 255)
    assert (groups["app/services"].statements, groups["app/services"].covered) == (100, 85)
    assert groups["app/rag"].percent == 90.0


def test_exactly_at_the_threshold_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([str(report(tmp_path, HEALTHY))]) == 0
    assert "BELOW" not in capsys.readouterr().out


def test_one_group_below_fails_and_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Services at 84.9 %; the app as a whole stays above 80 %.
    files = {**HEALTHY, "app/services/a.py": summary(1000, 849)}

    assert main([str(report(tmp_path, files))]) == 1
    below = [line for line in capsys.readouterr().out.splitlines() if "BELOW" in line]
    assert len(below) == 1
    assert below[0].startswith("app/services")


def test_overall_below_fails(tmp_path: Path) -> None:
    files = {**HEALTHY, "app/main.py": summary(1000, 100)}

    assert main([str(report(tmp_path, files))]) == 1


def test_a_group_with_no_files_cannot_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = {k: v for k, v in HEALTHY.items() if "rag" not in k}

    assert main([str(report(tmp_path, files))]) == 2
    assert "NO FILES" in capsys.readouterr().out


def test_a_group_with_no_statements_shows_zero() -> None:
    (group,) = measure({"app/__init__.py": summary(0, 0)}, {"app": 80.0})

    assert group.percent == 0.0
    assert not group.passed
    assert "BELOW" in table([group])


def test_no_files_fails_even_with_a_zero_threshold() -> None:
    (group,) = measure(HEALTHY, {"app/workers": 0.0})

    assert group.files == 0
    assert not group.passed

"""The database analysis's recording and plan reading (TASK-14.06), without PostgreSQL."""

from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text

from app.config import Settings
from scripts.db_analysis import (
    SEQ_SCAN_ROWS,
    Recorder,
    Statement,
    _request,
    analysis_settings,
    plan_summary,
    summary,
    term_statistics_statement,
    walk,
)
from scripts.load_test import UNLIMITED


def node(
    kind: str, children: list[dict[str, Any]] | None = None, extra: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {"Node Type": kind, **({"Plans": children} if children else {}), **(extra or {})}


PLAN: dict[str, Any] = {
    "Execution Time": 1.5,
    "Planning Time": 0.2,
    "Plan": node(
        "Nested Loop",
        [
            node(
                "Seq Scan",
                extra={"Relation Name": "big", "Actual Rows": 3, "Actual Loops": 2, "Filter": "x"},
            ),
            node(
                "Index Scan",
                [node("Seq Scan", extra={"Relation Name": "small"})],
                extra={"Index Name": "ix_a"},
            ),
        ],
        extra={"Shared Hit Blocks": 7, "Shared Read Blocks": 1},
    ),
}


def test_walk_visits_every_node() -> None:
    assert [n["Node Type"] for n in walk(PLAN["Plan"])] == [
        "Nested Loop",
        "Seq Scan",
        "Index Scan",
        "Seq Scan",
    ]


def test_only_sequential_scans_of_big_tables_are_flagged() -> None:
    sizes = {"big": SEQ_SCAN_ROWS + 1, "small": SEQ_SCAN_ROWS}

    summary_ = plan_summary(PLAN, sizes)

    assert summary_["execution_ms"] == 1.5
    assert summary_["planning_ms"] == 0.2
    assert summary_["nodes"] == ["Index Scan", "Nested Loop", "Seq Scan"]
    assert summary_["indexes"] == ["ix_a"]
    assert [s["table"] for s in summary_["seq_scans"]] == ["big", "small"]
    assert summary_["seq_scans"][0]["rows_returned"] == 6  # rows times loops
    assert summary_["flagged"] == [summary_["seq_scans"][0]]
    assert (summary_["shared_hit"], summary_["shared_read"]) == (7, 1)
    assert plan_summary(PLAN, {})["flagged"] == []  # unknown size: not flagged


def test_reads_are_told_from_writes() -> None:
    assert Statement("SELECT 1", None).is_read
    assert Statement("  with x as (select 1) select * from x", None).is_read
    assert not Statement("INSERT INTO t VALUES (1)", None).is_read
    assert not Statement("UPDATE t SET a = 1", None).is_read


def test_the_recorder_groups_statements_by_request_while_recording() -> None:
    engine = create_engine("sqlite://")
    recorder = Recorder()
    recorder.attach(engine)
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))  # not recording: ignored
        recorder.recording = True
        token = _request.set("search")
        conn.execute(text("SELECT :a"), {"a": 1})
        conn.execute(text("SELECT :a"), {"a": 2})
        _request.reset(token)
        conn.execute(text("SELECT :a"), {"a": 3})
        recorder.recording = False
        conn.execute(text("SELECT 2"))

    (statement,) = recorder.statements.values()
    assert statement.calls == 3
    assert statement.requests == {"search", "setup"}
    assert statement.parameters == (1,)  # the first set, as the driver received it
    assert statement.seconds > 0


def test_the_keyword_statistics_query_with_most_terms_is_chosen() -> None:
    one = Statement("SELECT count(*) FILTER (WHERE c.sparse_term_ids @> %(a)s)", None)
    three = Statement("SELECT " + ", ".join(["x.sparse_term_ids @> %(a)s"] * 3), None)

    assert term_statistics_statement([one, three, Statement("SELECT 1", None)]) is three
    assert term_statistics_statement([Statement("SELECT 1", None)]) is None


def test_the_api_under_analysis_uses_the_fake_model_and_raised_limits(tmp_path: Path) -> None:
    settings = analysis_settings(Settings(), "cortex_eval_x", tmp_path, "cortex:dba:x")

    assert settings.database.name == "cortex_eval_x"
    assert settings.storage.local_root == tmp_path / "files"
    assert settings.llm.provider == "fake"
    assert settings.rate_limit.key_prefix == "cortex:dba:x"
    assert settings.rate_limit.search_per_user_per_minute == UNLIMITED
    assert settings.rate_limit.ask_per_user_per_hour == UNLIMITED
    assert settings.qdrant.collection_prefix.startswith("eval_")


def test_the_summary_shows_plans_errors_and_writes() -> None:
    explained = [
        {
            "sql": "SELECT  a\n FROM big",
            "requests": ["list"],
            "calls": 4,
            "client_mean_ms": 2.5,
            "plan": plan_summary(PLAN, {"big": SEQ_SCAN_ROWS + 1}),
        },
        {
            "sql": "INSERT INTO t",
            "requests": ["ask"],
            "calls": 1,
            "client_mean_ms": 1.0,
            "plan": {**plan_summary(PLAN, {}), "execution_ms": None},
        },
        {
            "sql": "SELECT x",
            "requests": ["ask"],
            "calls": 1,
            "client_mean_ms": 1.0,
            "plan": {"error": "UndefinedTable: no"},
        },
    ]

    lines = summary({"explained": explained}).splitlines()  # at most TOP rows

    big = SEQ_SCAN_ROWS + 1
    assert lines[2] == f"| 1 | `SELECT a FROM big` | list | 4 | 2.50 | 1.50 | ix_a | big ({big}) |"  # noqa: S608 (a table row, not SQL)
    assert "| plan only |" in lines[3]
    assert "| error | UndefinedTable: no |" in lines[4]

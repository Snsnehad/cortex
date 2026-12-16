"""The database analysis's plans on real PostgreSQL (TASK-14.06): reads run, writes only
planned, everything rolled back, and missing indexes told from small-table scans."""

from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

from app.config import Settings
from scripts.db_analysis import Statement, admin_conninfo, explain, missing_indexes, walk


@pytest.fixture
def conn(test_settings: Settings) -> Iterator[psycopg.Connection[Any]]:
    # The migrated test database; these tests write nothing that outlives them.
    with psycopg.connect(admin_conninfo(test_settings, test_settings.database.name)) as c:
        yield c


def scans(plan: dict[str, Any]) -> set[str]:
    return {n["Node Type"] for n in walk(plan["Plan"])}


def test_a_read_is_run_and_a_write_only_planned_and_nothing_is_kept(
    conn: psycopg.Connection[Any],
) -> None:
    read = explain(
        conn,
        Statement("SELECT id FROM users WHERE lower(email) = %(e)s", {"e": "a@example.invalid"}),
    )
    write = explain(
        conn,
        Statement(
            "INSERT INTO organizations (id, name, slug) VALUES (gen_random_uuid(), %(n)s, %(s)s)",
            {"n": "Planned", "s": "planned-only"},
        ),
    )

    assert "Execution Time" in read  # run (ANALYZE)
    assert "Execution Time" not in write  # planned only
    assert conn.info.transaction_status is psycopg.pq.TransactionStatus.IDLE  # none left open
    count = conn.execute("SELECT count(*) FROM organizations WHERE slug = 'planned-only'")
    assert count.fetchone() == (0,)


def test_a_failing_statement_is_reported_not_raised(conn: psycopg.Connection[Any]) -> None:
    plan = explain(conn, Statement("SELECT * FROM no_such_table", None))

    assert plan["error"].startswith("UndefinedTable")
    assert conn.execute("SELECT 1").fetchone() == (1,)  # the connection still works


def test_only_scans_no_index_can_replace_are_missing_indexes(
    conn: psycopg.Connection[Any],
) -> None:
    by_email = Statement(
        "SELECT id FROM users WHERE lower(email) = %(e)s", {"e": "x@example.invalid"}
    )
    by_name = Statement("SELECT id FROM users WHERE full_name = %(n)s", {"n": "Nobody"})
    write = Statement("UPDATE users SET full_name = 'x' WHERE full_name = 'y'", None)

    # On an empty table the planner may scan either; with scans discouraged, lower(email)
    # has an index (as the app looks users up) and full_name does not.
    assert "Seq Scan" not in scans(explain(conn, by_email, no_seqscan=True))
    gaps = missing_indexes(conn, [by_email, by_name, write])

    assert [gap["tables"] for gap in gaps] == [["users"]]
    assert gaps[0]["sql"] == by_name.sql


def test_a_read_that_writes_is_run_but_undone(conn: psycopg.Connection[Any]) -> None:
    # Starts WITH, so it is treated as a read and run under ANALYZE: the insert happens,
    # then the transaction is rolled back.
    cte = Statement(
        "WITH made AS (INSERT INTO organizations (id, name, slug)"
        " VALUES (gen_random_uuid(), 'Cte', 'cte-write') RETURNING id) SELECT id FROM made",
        None,
    )

    plan = explain(conn, cte)

    assert "Execution Time" in plan
    count = conn.execute("SELECT count(*) FROM organizations WHERE slug = 'cte-write'")
    assert count.fetchone() == (0,)


def test_a_scan_the_planner_chose_on_a_small_table_is_not_a_missing_index(
    conn: psycopg.Connection[Any],
) -> None:
    by_email = Statement("SELECT id FROM users WHERE lower(email) = %(e)s", {"e": "u3@x.invalid"})
    with conn.transaction(force_rollback=True):
        conn.execute(
            "INSERT INTO users (id, email, password_hash, full_name)"
            " SELECT gen_random_uuid(), 'u' || n || '@x.invalid', '!', 'U'"
            " FROM generate_series(1, 30) n"
        )
        conn.execute("ANALYZE users")

        chosen = scans(explain(conn, by_email))
        forced = scans(explain(conn, by_email, no_seqscan=True))
        gaps = missing_indexes(conn, [by_email])

    assert "Seq Scan" in chosen  # 30 rows: scanning is cheaper, and the planner knows it
    assert "Seq Scan" not in forced
    assert gaps == []

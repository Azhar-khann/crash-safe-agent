import os
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest
from dotenv import load_dotenv
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from agent.report import count_results

load_dotenv()

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TEST_DATABASE = "crash_safe_test"

# The fake LLM refunds $10.00 and uses 120 tokens per call. Why these numbers:
# docs/01-spec.md, "Known answers".
KNOWN_ANSWERS = {
    # version: (runs, correct, double refund, missing refund, cents refunded twice, extra tokens)
    1: (40, 2, 38, 0, 200_000, 25_200),
    2: (40, 30, 10, 0, 10_000, 2_400),
    3: (40, 40, 0, 0, 0, 2_400),
}


@pytest.fixture(scope="module")
def test_database_url():
    """A fresh crash_safe_test database with the schema, in the same Postgres."""
    main_url = os.environ["DATABASE_URL"]
    assert conninfo_to_dict(main_url)["dbname"] != TEST_DATABASE

    # CREATE and DROP DATABASE run from the postgres database, not the main one.
    with psycopg.connect(make_conninfo(main_url, dbname="postgres"), autocommit=True) as conn:
        conn.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(TEST_DATABASE))
        )
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(TEST_DATABASE)))

    test_url = make_conninfo(main_url, dbname=TEST_DATABASE)
    with psycopg.connect(test_url) as conn:
        conn.execute((PROJECT_ROOT / "schema.sql").read_text())
    return test_url


def test_known_answers(test_database_url):
    result = subprocess.run(
        [
            sys.executable, "-m", "agent.crash_test",
            "--fake-llm", "--repeats", "1", "--versions", "1,2,3", "--reset",
        ],
        cwd=PROJECT_ROOT,
        env={
            **os.environ,
            "DATABASE_URL": test_database_url,
            "PAYMENT_TOOL_URL": "http://localhost:8003",
        },
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert result.returncode == 0, result.stderr

    with psycopg.connect(test_database_url) as conn:
        rows = count_results(conn)
    counted = {
        row["version"]: (
            row["runs"],
            row["correct_runs"],
            row["double_refund_runs"],
            row["missing_refund_runs"],
            row["cents_refunded_twice"],
            row["extra_tokens"],
        )
        for row in rows
    }
    assert counted == KNOWN_ANSWERS

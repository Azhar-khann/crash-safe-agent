import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx2
import psycopg
import pytest
from dotenv import load_dotenv
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg import sql

from agent.graph import thread_id

load_dotenv()

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PAYMENT_TOOL_URL = "http://localhost:8002"
CUSTOMERS = range(1, 11)


@pytest.fixture(scope="module")
def payment_tool():
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "payment_tool.app:app", "--port", "8002"],
        cwd=PROJECT_ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        wait_until_answers(process)
        yield
    finally:
        process.terminate()
        process.wait(timeout=10)


def wait_until_answers(process):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if process.poll() is not None:
            pytest.fail("The payment tool exited before it answered. Is port 8002 in use?")
        try:
            httpx2.get(f"{PAYMENT_TOOL_URL}/refunds", timeout=1)  # any answer will do
            return
        except httpx2.TransportError:
            time.sleep(0.1)
    pytest.fail("The payment tool didn't answer within 15 seconds.")


@pytest.fixture
def new_run():
    run_ids = []
    graph_run_ids = []

    def make(version, crash_step=1, crash_point="before_llm"):
        # A runs row needs a crash place. A start without --crash-at ignores it.
        with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
            (run_id,) = conn.execute(
                """
                INSERT INTO runs (version, crash_step, crash_point, repeat)
                VALUES (%s, %s, %s, 1)
                RETURNING id
                """,
                (version, crash_step, crash_point),
            ).fetchone()
        run_ids.append(run_id)
        if version == 4:
            graph_run_ids.append(run_id)
        return run_id

    yield make
    if graph_run_ids:
        # Version 4 runs leave checkpoints in LangGraph's tables, one thread per run.
        with PostgresSaver.from_conn_string(os.environ["DATABASE_URL"]) as checkpointer:
            for run_id in graph_run_ids:
                checkpointer.delete_thread(thread_id(run_id))
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        for table in ("refunds", "llm_calls", "finished_steps"):
            conn.execute(
                sql.SQL("DELETE FROM {} WHERE run_id = ANY(%s)").format(sql.Identifier(table)),
                (run_ids,),
            )
        conn.execute("DELETE FROM runs WHERE id = ANY(%s)", (run_ids,))


def start_run(run_id, crash_at=None):
    # Started the way the crash test will start it: a separate process.
    command = [sys.executable, "-m", "agent.run", "--run-id", str(run_id), "--fake-llm"]
    if crash_at:
        command += ["--crash-at", crash_at]
    return subprocess.run(
        command,
        cwd=PROJECT_ROOT,
        env={**os.environ, "PAYMENT_TOOL_URL": PAYMENT_TOOL_URL},
        capture_output=True,
        text=True,
        timeout=60,
    )


def refunds_per_customer(run_id):
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        rows = conn.execute(
            "SELECT customer, count(*) FROM refunds WHERE run_id = %s GROUP BY customer",
            (run_id,),
        ).fetchall()
    return dict(rows)


def idempotency_keys(run_id):
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        rows = conn.execute(
            "SELECT idempotency_key FROM refunds WHERE run_id = %s ORDER BY customer",
            (run_id,),
        ).fetchall()
    return [key for (key,) in rows]


def count_rows(table, run_id):
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        (count,) = conn.execute(
            sql.SQL("SELECT count(*) FROM {} WHERE run_id = %s").format(sql.Identifier(table)),
            (run_id,),
        ).fetchone()
    return count


@pytest.mark.parametrize("version", [1, 2, 3, 4])
def test_run_without_crash(payment_tool, new_run, version):
    run_id = new_run(version)

    result = start_run(run_id)

    assert result.returncode == 0, result.stderr
    assert refunds_per_customer(run_id) == {customer: 1 for customer in CUSTOMERS}
    assert count_rows("llm_calls", run_id) == 10
    # Only versions 2 and 3 use finished_steps; version 4 saves LangGraph checkpoints instead.
    assert count_rows("finished_steps", run_id) == (10 if version in (2, 3) else 0)
    if version == 3:
        assert idempotency_keys(run_id) == [f"run-{run_id}-step-{step}" for step in CUSTOMERS]
    else:
        assert idempotency_keys(run_id) == [None] * 10


@pytest.mark.parametrize(
    "version, twice, llm_calls",
    [
        (1, {1, 2, 3, 4, 5}, 15),  # starts again at step 1
        (2, {5}, 11),  # step 5's refund went through, but the step wasn't saved
        (3, set(), 11),  # the same, but the key stops the second refund
    ],
)
def test_crash_at_step_5_after_refund(payment_tool, new_run, version, twice, llm_calls):
    run_id = new_run(version, crash_step=5, crash_point="after_refund")

    crashed = start_run(run_id, crash_at="5:after_refund")
    assert crashed.returncode == -signal.SIGKILL, crashed.stderr  # -9
    finished = start_run(run_id)
    assert finished.returncode == 0, finished.stderr

    assert refunds_per_customer(run_id) == {
        customer: 2 if customer in twice else 1 for customer in CUSTOMERS
    }
    assert count_rows("llm_calls", run_id) == llm_calls


def test_langgraph_saves_before_after_save(payment_tool, new_run):
    # Crash version 4 at step 5, after_save: the checkpoint saved for the thread
    # must already say next_step is 6, so the point really comes after the save.
    run_id = new_run(4, crash_step=5, crash_point="after_save")

    crashed = start_run(run_id, crash_at="5:after_save")
    assert crashed.returncode == -signal.SIGKILL, crashed.stderr  # -9

    with PostgresSaver.from_conn_string(os.environ["DATABASE_URL"]) as checkpointer:
        saved = checkpointer.get_tuple({"configurable": {"thread_id": thread_id(run_id)}})
    assert saved.checkpoint["channel_values"]["next_step"] == 6
    # And step 6 hadn't started: only customers 1 to 5 were refunded.
    assert refunds_per_customer(run_id) == {customer: 1 for customer in range(1, 6)}

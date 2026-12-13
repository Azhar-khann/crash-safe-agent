import json
import os
from pathlib import Path

import psycopg
import pytest
from dotenv import load_dotenv

from agent.fake_llm import fake_decide_refund
from agent.llm import check_amount

load_dotenv()

REQUESTS_FILE = Path(__file__).resolve().parent.parent / "data" / "refund_requests.json"


@pytest.fixture
def run_id():
    # llm_calls.run_id must point to a row in runs.
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        (run_id,) = conn.execute(
            """
            INSERT INTO runs (version, crash_step, crash_point, repeat)
            VALUES (1, 1, 'before_llm', 1)
            RETURNING id
            """
        ).fetchone()
    yield run_id
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        conn.execute("DELETE FROM llm_calls WHERE run_id = %s", (run_id,))
        conn.execute("DELETE FROM runs WHERE id = %s", (run_id,))


def test_fake_decide_refund_saves_one_llm_call(run_id):
    request = json.loads(REQUESTS_FILE.read_text())[1]

    decision = fake_decide_refund(run_id, 2, request)

    assert decision == {"amount_cents": 1000, "reason": "Test refund."}
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        rows = conn.execute(
            "SELECT step, input_tokens, output_tokens FROM llm_calls WHERE run_id = %s",
            (run_id,),
        ).fetchall()
    assert rows == [(2, 100, 20)]


def test_check_amount():
    with pytest.raises(ValueError):
        check_amount(0, 4800)
    with pytest.raises(ValueError):
        check_amount(4801, 4800)
    check_amount(4800, 4800)

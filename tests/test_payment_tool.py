import os

import psycopg
import pytest
from dotenv import load_dotenv
from fastapi.testclient import TestClient

from payment_tool.app import app

load_dotenv()
client = TestClient(app)

# Real runs never use run_id 0, so the tests can delete these rows freely.
TEST_RUN_ID = 0


def delete_test_rows():
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        conn.execute("DELETE FROM refunds WHERE run_id = %s", (TEST_RUN_ID,))


def count_test_rows():
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        (count,) = conn.execute(
            "SELECT count(*) FROM refunds WHERE run_id = %s", (TEST_RUN_ID,)
        ).fetchone()
    return count


@pytest.fixture(autouse=True)
def clean_test_rows():
    delete_test_rows()
    yield
    delete_test_rows()


def refund(amount_cents, key=None):
    response = client.post(
        "/refunds",
        json={
            "run_id": TEST_RUN_ID,
            "customer": 1,
            "amount_cents": amount_cents,
            "reason": "Test refund.",
            "idempotency_key": key,
        },
    )
    assert response.status_code == 200
    return response.json()


def test_same_key_twice_saves_one_refund():
    first = refund(1000, key="run-0-step-1")
    second = refund(2500, key="run-0-step-1")

    assert first["status"] == "refunded"
    assert first["amount_cents"] == 1000
    assert second == {
        "refund_id": first["refund_id"],
        "status": "already_refunded",
        "amount_cents": 1000,
    }
    assert count_test_rows() == 1


def test_no_key_twice_saves_two_refunds():
    first = refund(1000)
    second = refund(1000)

    assert first["status"] == "refunded"
    assert second["status"] == "refunded"
    assert first["refund_id"] != second["refund_id"]
    assert count_test_rows() == 2

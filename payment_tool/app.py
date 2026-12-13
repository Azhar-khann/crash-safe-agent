"""The fake payment tool: one route that issues refunds and saves them in Postgres.

A repeated idempotency key saves nothing and answers with the first refund.
The UNIQUE constraint on refunds.idempotency_key decides this, not Python.
"""

import os

import psycopg
from dotenv import load_dotenv
from fastapi import FastAPI
from pydantic import BaseModel, Field

load_dotenv()

app = FastAPI()


class RefundRequest(BaseModel):
    run_id: int
    customer: int = Field(ge=1, le=10)
    amount_cents: int = Field(gt=0)
    reason: str = Field(min_length=1)
    idempotency_key: str | None = None


@app.post("/refunds")
def issue_refund(request: RefundRequest) -> dict:
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        # A NULL key never conflicts, so a request without a key always saves a row.
        row = conn.execute(
            """
            INSERT INTO refunds (run_id, customer, amount_cents, reason, idempotency_key)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (idempotency_key) DO NOTHING
            RETURNING id, amount_cents
            """,
            (
                request.run_id,
                request.customer,
                request.amount_cents,
                request.reason,
                request.idempotency_key,
            ),
        ).fetchone()
        if row is not None:
            status = "refunded"
        else:
            # The key was already used: answer with the first refund's id and amount.
            row = conn.execute(
                "SELECT id, amount_cents FROM refunds WHERE idempotency_key = %s",
                (request.idempotency_key,),
            ).fetchone()
            status = "already_refunded"
    refund_id, amount_cents = row
    return {"refund_id": refund_id, "status": status, "amount_cents": amount_cents}

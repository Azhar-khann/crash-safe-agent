"""The runner for versions 1 to 3. One step per refund request; step N handles customer N.

1. No saving: after a crash it starts again at step 1.
2. Saving steps: after a crash it continues after the last saved step.
3. Saving steps plus keys: like 2, and every refund carries an idempotency key.

There are no retries and no try/except around the steps: any error ends the
process with a non-zero exit code, so the crash test notices.
"""

import json
import os
from pathlib import Path

import httpx2
import psycopg
from dotenv import load_dotenv

from agent.crash import crash_point
from agent.fake_llm import fake_decide_refund
from agent.llm import decide_refund

load_dotenv()

REQUESTS_FILE = Path(__file__).resolve().parent.parent / "data" / "refund_requests.json"
LAST_STEP = 10


def run(run_id, version, fake_llm):
    if version not in (1, 2, 3):
        raise ValueError(f"The runner handles versions 1 to 3, not {version}.")
    requests = load_requests()
    decide = fake_decide_refund if fake_llm else decide_refund

    for step in range(first_step(run_id, version), LAST_STEP + 1):
        crash_point("before_llm", step)
        decision = decide(run_id, step, requests[step])  # LLM call, then a row in llm_calls
        crash_point("after_llm", step)
        issue_refund(
            run_id, step, decision, key=f"run-{run_id}-step-{step}" if version == 3 else None
        )
        crash_point("after_refund", step)
        if version in (2, 3):
            save_step(run_id, step)  # a row in finished_steps
        crash_point("after_save", step)


def load_requests():
    """The 10 refund requests, by customer number (step N handles customer N)."""
    return {request["customer"]: request for request in json.loads(REQUESTS_FILE.read_text())}


def first_step(run_id, version):
    if version == 1:
        return 1
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        (last_saved,) = conn.execute(
            "SELECT max(step) FROM finished_steps WHERE run_id = %s", (run_id,)
        ).fetchone()
    return 1 if last_saved is None else last_saved + 1


def issue_refund(run_id, step, decision, key):
    response = httpx2.post(
        f"{os.environ['PAYMENT_TOOL_URL']}/refunds",
        json={
            "run_id": run_id,
            "customer": step,
            "amount_cents": decision["amount_cents"],
            "reason": decision["reason"],
            "idempotency_key": key,
        },
        timeout=10,
    )
    if response.status_code != 200:
        raise RuntimeError(
            f"The payment tool answered {response.status_code}: {response.text}"
        )
    answer = response.json()
    # "already_refunded" means the key was used before: the refund exists, so it's a success too.
    if answer["status"] not in ("refunded", "already_refunded"):
        raise RuntimeError(f"The payment tool answered an unknown status: {answer}")
    return answer


def save_step(run_id, step):
    # Leaving the with block commits the row.
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        conn.execute(
            "INSERT INTO finished_steps (run_id, step) VALUES (%s, %s)", (run_id, step)
        )

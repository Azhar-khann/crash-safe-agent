"""decide_refund asks gpt-6-luna how much to refund, through OpenAI's Responses API.

It saves one row in llm_calls per call and commits it before returning, so a
crash right after the call can't lose it. The fake is in agent/fake_llm.py.
"""

import os
from functools import cache

import psycopg
import pydantic
from dotenv import load_dotenv
from openai import OpenAI
from pydantic import BaseModel

load_dotenv()

MODEL = "gpt-6-luna"

INSTRUCTION = (
    "You are Tumblefern's refund agent. Tumblefern is an online shop. "
    "Read the customer's refund request and decide how much to refund, in cents, "
    "from 1 up to paid_cents, what the customer paid for the order. "
    "When the email makes the right amount clear, refund exactly that amount. "
    "When it doesn't, pick a fair amount. "
    "Give a one-sentence reason."
)


class RefundDecision(BaseModel):
    amount_cents: int
    reason: str


def decide_refund(run_id, step, request):
    try:
        response = client().responses.parse(
            model=MODEL,
            instructions=INSTRUCTION,
            input=request_message(request),
            text_format=RefundDecision,
            # Luna uses medium if this isn't set.
            reasoning={"effort": "none"},
            max_output_tokens=300,
            # The Responses API keeps every response unless told not to.
            store=False,
        )
    except pydantic.ValidationError as error:
        # The SDK parses the answer inside the call, so an answer cut off in the
        # middle of its JSON fails here, before its token counts can be saved.
        raise ValueError(
            f"Can't read the model's answer, it may have been cut off: {error}"
        ) from error
    # Saved before the answer is checked: the tokens were spent either way.
    save_llm_call(
        run_id, step, response.usage.input_tokens, response.usage.output_tokens
    )
    decision = read_decision(response)
    check_amount(decision.amount_cents, request["paid_cents"])
    return decision.model_dump()


def check_amount(amount_cents, paid_cents):
    if not 1 <= amount_cents <= paid_cents:
        raise ValueError(
            f"Refund of {amount_cents} cents is outside 1 to {paid_cents} cents."
        )


def request_message(request):
    paid = request["paid_cents"]
    return (
        f"Order number: {request['order_number']}\n"
        f"Paid: ${paid / 100:.2f} (paid_cents: {paid})\n"
        f"Subject: {request['subject']}\n"
        f"\n"
        f"{request['body']}"
    )


def read_decision(response):
    if response.status == "incomplete":
        details = response.incomplete_details
        raise ValueError(
            f"The model's answer is incomplete: {details.reason if details else 'no reason given'}."
        )
    for item in response.output:
        if item.type == "message":
            for content in item.content:
                if content.type == "refusal":
                    raise ValueError(f"The model refused: {content.refusal}")
    if response.output_parsed is None:
        raise ValueError("The model's answer has no decision in it.")
    return response.output_parsed


def save_llm_call(run_id, step, input_tokens, output_tokens):
    # Leaving the with block commits the row.
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        conn.execute(
            """
            INSERT INTO llm_calls (run_id, step, input_tokens, output_tokens)
            VALUES (%s, %s, %s, %s)
            """,
            (run_id, step, input_tokens, output_tokens),
        )


@cache
def client():
    # Made on first use, so the fake and the tests never need an API key.
    return OpenAI(api_key=os.environ["OPENAI_API_KEY"])

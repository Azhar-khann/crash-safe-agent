"""fake_decide_refund: a stand-in for decide_refund that makes no API call.

The tests use it, and so does the crash test's --fake-llm mode, which runs
agent.run. App code shouldn't import from tests/, so it lives here.
"""

from agent.llm import save_llm_call


def fake_decide_refund(run_id, step, request):
    save_llm_call(run_id, step, input_tokens=100, output_tokens=20)
    return {"amount_cents": 1000, "reason": "Test refund."}

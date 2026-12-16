"""Version 4: the same steps as a LangGraph graph, saved by LangGraph's Postgres checkpointer.

One node, handle_request, does one step and adds 1 to next_step. The graph
loops back to it until all 10 steps are done. With durability="sync", the
checkpoint after a step is written before the next step starts, so the
after_save point of step N is the first line of the node for step N + 1, and
for step 10 it comes right after the graph finishes.

No tasks, retries or other LangGraph features: it's used the way most people
would use it, and it sends no idempotency key.
"""

import os
from typing import TypedDict

from dotenv import load_dotenv
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph

from agent.crash import crash_point
from agent.fake_llm import fake_decide_refund
from agent.llm import decide_refund
from agent.runner import LAST_STEP, issue_refund, load_requests

load_dotenv()


class State(TypedDict):
    next_step: int


def run(run_id, fake_llm):
    config = {"configurable": {"thread_id": thread_id(run_id)}}
    with PostgresSaver.from_conn_string(os.environ["DATABASE_URL"]) as checkpointer:
        # Creates LangGraph's tables only if they're missing, so it's safe every time.
        checkpointer.setup()
        graph = build_graph(run_id, fake_llm).compile(checkpointer=checkpointer)
        if checkpointer.get_tuple(config) is None:
            graph.invoke({"next_step": 1}, config, durability="sync")
        else:
            # A restart: continue from the thread's last checkpoint.
            graph.invoke(None, config, durability="sync")
    crash_point("after_save", LAST_STEP)


def thread_id(run_id):
    return f"run-{run_id}"


def build_graph(run_id, fake_llm):
    requests = load_requests()
    decide = fake_decide_refund if fake_llm else decide_refund

    def handle_request(state: State) -> State:
        step = state["next_step"]
        if step > 1:
            # The checkpoint for the step before was saved before this node started.
            crash_point("after_save", step - 1)
        crash_point("before_llm", step)
        decision = decide(run_id, step, requests[step])  # LLM call, then a row in llm_calls
        crash_point("after_llm", step)
        issue_refund(run_id, step, decision, key=None)
        crash_point("after_refund", step)
        return {"next_step": step + 1}

    def next_node(state: State) -> str:
        return "handle_request" if state["next_step"] <= LAST_STEP else END

    builder = StateGraph(State)
    builder.add_node("handle_request", handle_request)
    builder.add_edge(START, "handle_request")
    builder.add_conditional_edges("handle_request", next_node)
    return builder

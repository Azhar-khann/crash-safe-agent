# crash-safe-agent

An AI agent can crash halfway through a task. When it starts again, it may redo work it already did. That wastes tokens, and some actions are harmful to repeat: a refund issued twice is money lost.

The hard case is a crash right after the refund went through, but before the agent saved that the step was done. After the restart, the agent can't know the refund happened, so it issues it again. Saving progress on the agent's side can't close that gap. The payment tool has to recognise the repeat, from an idempotency key sent with each refund.

This repo crashes a refund agent at every one of 40 places in its code, in four versions, and counts what happened from the payment tool's database.

## Results

| Version | Runs | Correct runs | Runs with a double refund | Runs with a missing refund | Money refunded twice | Extra tokens |
|---|---:|---:|---:|---:|---:|---:|
| 1. No saving | 40 | 2 | 38 | 0 | $8,645.15 | 63,460 |
| 2. Saving steps | 40 | 30 | 10 | 0 | $416.25 | 6,051 |
| 3. Saving steps plus keys | 40 | 40 | 0 | 0 | $0.00 | 6,067 |
| 4. LangGraph | 40 | 30 | 10 | 0 | $416.25 | 6,082 |

Counted on 17 December 2026, with OpenAI's `gpt-6-luna`. The same table is in [results/table.md](results/table.md).

- **Correct runs:** every customer was refunded exactly once.
- **Money refunded twice:** every refund after a customer's first one, added up.
- **Extra tokens:** the tokens of every LLM call that redid a step's earlier call, added up.

## How the test works

The agent handles 10 refund requests from customers of a made-up online shop ([data/refund_requests.json](data/refund_requests.json)). Each request is one step. The LLM reads it and decides how much to refund, with a one-sentence reason. Then the agent asks the payment tool to issue that refund. The payment tool is a small FastAPI service with its own table in Postgres ([payment_tool/app.py](payment_tool/app.py)).

Each step has four crash points:

```python
crash_point("before_llm", step)
decision = decide_refund(run_id, step, requests[step])   # the LLM call
crash_point("after_llm", step)
issue_refund(run_id, step, decision, key=...)            # the payment tool
crash_point("after_refund", step)
save_step(run_id, step)                                  # the step is saved as done
crash_point("after_save", step)
```

That makes 40 crash places: 10 steps × 4 points. For each place, the crash test ([agent/crash_test.py](agent/crash_test.py)) starts a run that kills its own process with `SIGKILL` there. Then it starts the same run again and checks that it finishes. Every refund count comes from the payment tool's `refunds` table, not from what the agent says it did.

The four versions make the same LLM call and the same refund call. They differ only in how they save progress:

| Version | After a crash, it... | Sends an idempotency key? |
|---|---|---|
| 1. No saving | starts again at step 1 | no |
| 2. Saving steps | continues after the last saved step | no |
| 3. Saving steps plus keys | continues after the last saved step | yes |
| 4. LangGraph | continues from its last checkpoint | no |

Versions 1 to 3 are in [agent/runner.py](agent/runner.py). Version 4 is in [agent/graph.py](agent/graph.py): a plain LangGraph graph whose one node handles one step and loops back for the next. LangGraph's Postgres checkpointer saves it with `durability="sync"`, its safest setting.

**Why one run per place is enough.** What happens after a crash depends only on where it lands, not on what the LLM answers. A second run at the same place would give the same counts, so more runs would only multiply them. The LLM changes only the dollar amounts and the token counts.

## What the table shows

The results for versions 1 to 3 hold no surprise. They follow from where the crash lands: a test with a fake LLM that always refunds $10.00 predicts their counts exactly ([tests/test_known_answers.py](tests/test_known_answers.py)).

- **Version 1** redoes every step before the crash, so it refunds those customers again. Only 2 places escape: the crashes in step 1 before the refund. It also redoes every LLM call before the crash: 210 extra calls, 63,460 tokens.
- **Version 2**'s 10 double refunds are exactly its 10 `after_refund` runs. The refund went through, the step wasn't saved yet, and the restart issued it again. Each of the 10 customers got one extra refund, so the $416.25 is all 10 refunds paid a second time.
- **Version 3** has the same gap, but its restart sends the same key, and the payment tool answers with the first refund instead of making a new one. All 40 runs are correct. It still redoes the LLM call after a crash at `after_llm` or `after_refund` (20 extra calls), but that's 90% fewer extra tokens than version 1.
- **Version 4 (LangGraph)** did exactly what version 2 did: 10 double refunds, all at `after_refund`, and the same $416.25. LangGraph saves a checkpoint after a node finishes. A crash between the refund and that checkpoint makes it run the whole node again, the LLM call and the refund included. For example, the run that crashed at step 3 after the refund paid customer 3 $29.80 twice. A checkpoint saves progress, but it can't tell the payment tool that a refund already happened.

No version missed a refund: after a crash, each one redoes the unsaved step instead of skipping it.

## Limits

- One kind of task: 10 refunds, one step each.
- The payment tool is a fake, not Stripe. When a repeated key asks for a different amount, Stripe returns an error, while this tool returns the first refund.
- No human approval. A real refund agent would have one for large amounts.
- Only the agent's process crashes. Postgres and the payment tool never do.
- `gpt-6-luna` has no dated snapshot, so its answers may change under the same name. These results are from 17 December 2026.

## How to run it

You need Docker and [uv](https://docs.astral.sh/uv/). An OpenAI API key is needed only for the real LLM.

```bash
cp .env.example .env     # add your OPENAI_API_KEY to it
docker compose up -d     # Postgres 18 on port 5434
docker compose exec -T postgres psql -U crash_safe -d crash_safe < schema.sql
uv sync
uv run pytest            # makes no LLM calls

uv run python -m agent.crash_test --reset   # all 160 runs
uv run python -m agent.report               # prints the table and writes results/table.md
```

With the real LLM, the crash test took 39 minutes and made 1,870 LLM calls, which cost $0.09. Add `--fake-llm` to run it in a few minutes with no API key.

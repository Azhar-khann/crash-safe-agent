"""Starts one run from the command line.

    python -m agent.run --run-id 42 [--crash-at 5:after_refund] [--fake-llm]

The run's version comes from its row in runs.
"""

import argparse
import os
import sys

import psycopg
from dotenv import load_dotenv

from agent.crash import check_point, set_crash_at
from agent.runner import LAST_STEP, run

load_dotenv()


def main():
    parser = argparse.ArgumentParser(prog="python -m agent.run", description="Start one run.")
    parser.add_argument("--run-id", type=int, required=True, help="the run's id in runs")
    parser.add_argument(
        "--crash-at",
        type=crash_place,
        metavar="STEP:POINT",
        help="kill this process with SIGKILL there, for example 5:after_refund",
    )
    parser.add_argument(
        "--fake-llm", action="store_true", help="use fake_decide_refund, no API calls"
    )
    args = parser.parse_args()

    version = read_version(args.run_id)
    if args.crash_at:
        set_crash_at(*args.crash_at)
    if version == 4:
        # Imported only here: LangGraph adds about 0.3 s to every start,
        # which versions 1 to 3 don't need.
        from agent import graph

        graph.run(args.run_id, args.fake_llm)
    else:
        run(args.run_id, version, args.fake_llm)


def crash_place(text):
    step, _, point = text.partition(":")
    try:
        step = int(step)
        check_point(point)
    except ValueError as error:
        raise argparse.ArgumentTypeError(
            f"expected STEP:POINT, for example 5:after_refund ({error})"
        ) from error
    # A step that never runs would never crash, and the run would look fine.
    if not 1 <= step <= LAST_STEP:
        raise argparse.ArgumentTypeError(f"the step must be 1 to {LAST_STEP}, not {step}")
    return step, point


def read_version(run_id):
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        row = conn.execute("SELECT version FROM runs WHERE id = %s", (run_id,)).fetchone()
    if row is None:
        sys.exit(f"There's no run {run_id} in runs.")
    return row[0]


if __name__ == "__main__":
    main()

"""The crash test: each version is crashed at every one of the 40 places, --repeats times each.

    python -m agent.crash_test [--repeats N] [--versions 1,2,3,4] [--fake-llm] [--reset]

The default is one run per place, which is what the results use. What happens
at a place depends only on where the crash lands, so more repeats would only
multiply the same counts.

It does one run at a time, in order: version, then step, then point, then
repeat. For each run it saves a row in runs, starts the run with --crash-at and
checks that it was killed by SIGKILL, then starts it again without --crash-at
and checks that it finished normally. The first failed check stops the whole test.
"""

import argparse
import itertools
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx2
import psycopg
from dotenv import load_dotenv
from langgraph.checkpoint.postgres import PostgresSaver

from agent.crash import POINTS
from agent.runner import LAST_STEP

load_dotenv()

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROGRESS_EVERY = 40
# A run makes at most 10 LLM calls; this only catches a run that hangs.
RUN_TIMEOUT_SECONDS = 600


class CrashTestError(Exception):
    pass


def main():
    args = parse_args()
    database_url = os.environ["DATABASE_URL"]
    if args.reset:
        reset_tables(database_url)
    elif runs_has_rows(database_url):
        sys.exit(
            "runs already has rows from an earlier test. Add --reset to empty the "
            "tables first, so two tests never get mixed in one table."
        )

    places = list(
        itertools.product(
            args.versions, range(1, LAST_STEP + 1), POINTS, range(1, args.repeats + 1)
        )
    )
    started = time.monotonic()
    payment_tool = start_payment_tool(os.environ["PAYMENT_TOOL_URL"])
    try:
        run_ids = run_all(places, args.fake_llm, started)
    except CrashTestError as error:
        sys.exit(f"Crash test stopped. {error}")
    finally:
        stop(payment_tool)

    print(
        f"Crash test finished: {len(places)} runs "
        f"({'version' if len(args.versions) == 1 else 'versions'} "
        f"{', '.join(map(str, args.versions))}; "
        f"{args.repeats} {'repeat' if args.repeats == 1 else 'repeats'}; "
        f"{'fake' if args.fake_llm else 'real'} LLM) "
        f"in {time.monotonic() - started:.0f} s. Run ids {min(run_ids)} to {max(run_ids)}.\n"
        f"Next: python -m agent.report"
    )


def parse_args():
    parser = argparse.ArgumentParser(
        prog="python -m agent.crash_test", description="Crash every version at all 40 places."
    )
    parser.add_argument(
        "--repeats", type=repeats, default=1, help="runs per place, 1 to 10 (default 1)"
    )
    parser.add_argument(
        "--versions",
        type=versions,
        default=[1, 2, 3, 4],
        metavar="1,2,3,4",
        help="which versions to run (default all four)",
    )
    parser.add_argument(
        "--fake-llm", action="store_true", help="use fake_decide_refund, no API calls"
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="empty runs, finished_steps, llm_calls, refunds and LangGraph's checkpoints first",
    )
    return parser.parse_args()


def repeats(text):
    number = int(text)
    if not 1 <= number <= 10:
        raise argparse.ArgumentTypeError(f"must be 1 to 10, not {number}")
    return number


def versions(text):
    try:
        numbers = sorted({int(part) for part in text.split(",")})
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected numbers like 1,2,3, not {text!r}") from None
    if not set(numbers) <= {1, 2, 3, 4}:
        raise argparse.ArgumentTypeError(f"versions are 1 to 4, not {text!r}")
    return numbers


def reset_tables(database_url):
    # setup() first, so LangGraph's checkpoint tables always exist to be emptied.
    # checkpoint_migrations is kept: it records which of those tables setup() made.
    with PostgresSaver.from_conn_string(database_url) as checkpointer:
        checkpointer.setup()
    # No RESTART IDENTITY: run ids keep counting up, so a run id, and so a
    # thread id, is never used twice.
    with psycopg.connect(database_url) as conn:
        conn.execute(
            "TRUNCATE runs, finished_steps, llm_calls, refunds, "
            "checkpoints, checkpoint_blobs, checkpoint_writes"
        )


def runs_has_rows(database_url):
    with psycopg.connect(database_url) as conn:
        return conn.execute("SELECT EXISTS (SELECT FROM runs)").fetchone()[0]


def start_payment_tool(url):
    port = urlsplit(url).port
    process = subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn", "payment_tool.app:app",
            "--port", str(port), "--no-access-log", "--log-level", "warning",
        ],
        cwd=PROJECT_ROOT,
    )
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if process.poll() is not None:
            sys.exit(f"The payment tool exited before it answered. Is port {port} in use?")
        try:
            httpx2.get(f"{url}/refunds", timeout=1)  # any answer will do
            return process
        except httpx2.TransportError:
            time.sleep(0.1)
    stop(process)
    sys.exit(f"The payment tool didn't answer on {url} within 15 seconds.")


def stop(process):
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def run_all(places, fake_llm, started):
    # One run at a time, in order. A failed check raises CrashTestError,
    # so no later run starts.
    run_ids = []
    for place in places:
        run_ids.append(crash_run(*place, fake_llm))
        if len(run_ids) % PROGRESS_EVERY == 0:
            print(
                f"{len(run_ids)}/{len(places)} runs done, "
                f"{time.monotonic() - started:.0f} s",
                flush=True,
            )
    return run_ids


def crash_run(version, step, point, repeat, fake_llm):
    run_id = save_run(version, step, point, repeat)
    place = f"{step}:{point}"
    name = f"run {run_id} (version {version}, crash at {place}, repeat {repeat})"

    crashed = start_run(run_id, name, fake_llm, crash_at=place)
    if crashed.returncode != -signal.SIGKILL:
        raise CrashTestError(
            f"{name}: the start with --crash-at ended with return code {crashed.returncode}, "
            f"not -9 (SIGKILL), so the crash never happened.\nIts stderr:\n{crashed.stderr}"
        )
    finished = start_run(run_id, name, fake_llm)
    if finished.returncode != 0:
        raise CrashTestError(
            f"{name}: the restart ended with return code {finished.returncode}, not 0.\n"
            f"Its stderr:\n{finished.stderr}"
        )
    return run_id


def save_run(version, step, point, repeat):
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        (run_id,) = conn.execute(
            """
            INSERT INTO runs (version, crash_step, crash_point, repeat)
            VALUES (%s, %s, %s, %s)
            RETURNING id
            """,
            (version, step, point, repeat),
        ).fetchone()
    return run_id


def start_run(run_id, name, fake_llm, crash_at=None):
    command = [sys.executable, "-m", "agent.run", "--run-id", str(run_id)]
    if crash_at:
        command += ["--crash-at", crash_at]
    if fake_llm:
        command.append("--fake-llm")
    try:
        return subprocess.run(
            command, cwd=PROJECT_ROOT, capture_output=True, text=True,
            timeout=RUN_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as error:
        stderr = error.stderr or b""  # bytes here, even with text=True
        if isinstance(stderr, bytes):
            stderr = stderr.decode(errors="replace")
        raise CrashTestError(
            f"{name}: still running after {RUN_TIMEOUT_SECONDS} s, so it was stopped.\n"
            f"Its stderr:\n{stderr}"
        ) from error


if __name__ == "__main__":
    main()

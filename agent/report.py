"""The results table: one row per version that has runs, every number counted from the database.

    python -m agent.report

Writes results/table.md and prints the same table.
"""

import os
import sys
from datetime import date
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row

load_dotenv()

RESULTS_FILE = Path(__file__).resolve().parent.parent / "results" / "table.md"

VERSION_NAMES = {
    1: "1. No saving",
    2: "2. Saving steps",
    3: "3. Saving steps plus keys",
    4: "4. LangGraph",
}

RESULTS_QUERY = """
WITH
-- Every run with every customer (step N handles customer N), and how many refunds each got.
refunds_per_customer AS (
    SELECT runs.id AS run_id, runs.version, count(refunds.id) AS refunds
    FROM runs
    CROSS JOIN generate_series(1, 10) AS customers (customer)
    LEFT JOIN refunds
        ON refunds.run_id = runs.id AND refunds.customer = customers.customer
    GROUP BY runs.id, runs.version, customers.customer
),
per_run AS (
    SELECT
        version,
        bool_and(refunds = 1) AS correct,
        bool_or(refunds >= 2) AS double_refund,
        bool_or(refunds = 0) AS missing_refund
    FROM refunds_per_customer
    GROUP BY run_id, version
),
per_version AS (
    SELECT
        version,
        count(*) AS runs,
        count(*) FILTER (WHERE correct) AS correct_runs,
        count(*) FILTER (WHERE double_refund) AS double_refund_runs,
        count(*) FILTER (WHERE missing_refund) AS missing_refund_runs
    FROM per_run
    GROUP BY version
),
-- Every refund after a customer's first one (the one with the lowest id).
refunded_twice AS (
    SELECT runs.version, sum(numbered.amount_cents) AS cents
    FROM (
        SELECT run_id, amount_cents,
               row_number() OVER (PARTITION BY run_id, customer ORDER BY id) AS nth
        FROM refunds
    ) AS numbered
    JOIN runs ON runs.id = numbered.run_id
    WHERE numbered.nth > 1
    GROUP BY runs.version
),
-- Every LLM call after a step's first one (the one with the lowest id).
extra_tokens AS (
    SELECT runs.version, sum(numbered.tokens) AS tokens
    FROM (
        SELECT run_id, input_tokens + output_tokens AS tokens,
               row_number() OVER (PARTITION BY run_id, step ORDER BY id) AS nth
        FROM llm_calls
    ) AS numbered
    JOIN runs ON runs.id = numbered.run_id
    WHERE numbered.nth > 1
    GROUP BY runs.version
)
SELECT
    per_version.version,
    per_version.runs,
    per_version.correct_runs,
    per_version.double_refund_runs,
    per_version.missing_refund_runs,
    coalesce(refunded_twice.cents, 0) AS cents_refunded_twice,
    coalesce(extra_tokens.tokens, 0) AS extra_tokens
FROM per_version
LEFT JOIN refunded_twice USING (version)
LEFT JOIN extra_tokens USING (version)
ORDER BY per_version.version
"""


def count_results(conn):
    """One dict per version that has runs, in version order.

    Keys: version, runs, correct_runs, double_refund_runs, missing_refund_runs,
    cents_refunded_twice, extra_tokens.
    """
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(RESULTS_QUERY).fetchall()


def format_table(rows, day):
    lines = [
        "| Version | Runs | Correct runs | Runs with a double refund "
        "| Runs with a missing refund | Money refunded twice | Extra tokens |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for row in rows:
        lines.append(
            f"| {VERSION_NAMES[row['version']]} "
            f"| {row['runs']:,} "
            f"| {row['correct_runs']:,} "
            f"| {row['double_refund_runs']:,} "
            f"| {row['missing_refund_runs']:,} "
            f"| {dollars(row['cents_refunded_twice'])} "
            f"| {row['extra_tokens']:,} |"
        )
    lines += ["", f"Counted on {day.day} {day:%B %Y}."]
    return "\n".join(lines) + "\n"


def dollars(cents):
    # Whole cents in, so no float rounding: 200000 -> $2,000.00
    whole, rest = divmod(cents, 100)
    return f"${whole:,}.{rest:02d}"


def main():
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        rows = count_results(conn)
    if not rows:
        sys.exit("runs is empty, so there is nothing to report yet.")
    table = format_table(rows, date.today())
    RESULTS_FILE.parent.mkdir(exist_ok=True)
    RESULTS_FILE.write_text(table)
    print(table, end="")


if __name__ == "__main__":
    main()

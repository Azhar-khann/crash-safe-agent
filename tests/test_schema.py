import os

import psycopg
from dotenv import load_dotenv


def test_four_tables_exist():
    load_dotenv()
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        rows = conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        tables = {name for (name,) in rows}
    assert {"runs", "finished_steps", "llm_calls", "sent_emails"} <= tables

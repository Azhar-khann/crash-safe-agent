import os

import psycopg
from dotenv import load_dotenv


def test_database_answers():
    load_dotenv()
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        assert conn.execute("SELECT 1").fetchone() == (1,)

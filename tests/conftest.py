import os

import psycopg
import pytest
from dotenv import load_dotenv

load_dotenv()


@pytest.fixture
def db():
    url = os.environ["TASKS_TEST_DATABASE_URL"]
    with psycopg.connect(url) as conn:
        conn.execute("TRUNCATE tasks, monthly_spend, heartbeat")
        conn.commit()
        yield conn

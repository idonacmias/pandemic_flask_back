"""The database a test runs on: a SQLite file in its temp folder, or with
TEST_POSTGRES (a PostgreSQL server's address, e.g.
postgresql://postgres@127.0.0.1:5433/postgres) a new, empty PostgreSQL
database on that server, made for it (an older one of that name is dropped):

    TEST_POSTGRES=postgresql://... uv run python -m unittest discover tests
"""
import os

os.environ["CRASH_LOUDLY"] = "1"          # a bug in a handler fails the test (lib/door.py)
POSTGRES = os.environ.get("TEST_POSTGRES", "")


def test_database(name, folder):
    if not POSTGRES:
        return f"sqlite:///{folder}/{name}.db"
    import psycopg
    database = f"pandemic_test_{name}"
    with psycopg.connect(POSTGRES, autocommit=True) as connection:
        connection.execute(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)')
        connection.execute(f'CREATE DATABASE "{database}"')
    return POSTGRES.rsplit("/", 1)[0] + "/" + database

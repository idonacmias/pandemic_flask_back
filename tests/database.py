"""The database a test runs on: a SQLite file in its temp folder, or with
TEST_POSTGRES (a PostgreSQL server's address, e.g.
postgresql://postgres@127.0.0.1:5433/postgres) a new, empty PostgreSQL
database on that server, made for it (an older one of that name is dropped):

    TEST_POSTGRES=postgresql://... uv run python -m tools.run_tests
"""
import functools
import os

import werkzeug.security

# All the tests' players are on this computer: no limit for one address (tests/test_limits.py has the real ones)
os.environ["NEW_PLAYERS_PER_HOUR"] = os.environ["ROOMS_PER_HOUR"] = "1000000"
os.environ["CRASH_LOUDLY"] = "1"          # a bug in a handler fails the test (lib/door.py)
REAL_HASH = werkzeug.security.generate_password_hash
# Passwords are scrambled slowly on purpose; the tests make hundreds: the same, with one round.
# (Before `import db`, which takes these functions from there.)
werkzeug.security.generate_password_hash = functools.partial(werkzeug.security.generate_password_hash,
                                                             method="pbkdf2:sha256:1")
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


def log_in_as_guest(http, name):
    """Log a test browser in as a guest. Names are unique, and the tests of a
    file share one database: a name an earlier test used is still held, so
    this one gets the server's suggestion (Ann2...). Returns the name used."""
    answer = http.post("/login", json={"name": name}).get_json()
    if "suggestion" in answer:
        name = answer["suggestion"]
        answer = http.post("/login", json={"name": name}).get_json()
    assert "id" in answer, answer
    return name

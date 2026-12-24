"""All the tests, several files at a time:

    uv run python -m tools.run_tests

Each file runs in its own process with its own database, so they can't disturb
each other (in one process, as `python -m unittest discover tests` does it, they
share players, names and rooms, and fail). With TEST_POSTGRES the databases are
on PostgreSQL (tests/database.py). GitHub runs them this way too. It checks that
no test was left out, and that no two files use one database."""
import concurrent.futures
import glob
import os
import re
import subprocess
import sys
import time

BACK_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SLOW_FIRST = ("test_faults", "test_junk", "test_rooms")
AT_ONCE = max(1, min(4, (os.cpu_count() or 2) // 2))


def run(name):
    done = subprocess.run([sys.executable, "-m", "unittest", f"tests.{name}"], cwd=BACK_DIR, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    ran = re.search(r"^Ran (\d+) tests?", done.stdout, re.M)
    return name, done.returncode, int(ran.group(1)) if ran else 0, done.stdout


def main():
    names = sorted((os.path.basename(p)[:-3] for p in glob.glob(os.path.join(BACK_DIR, "tests", "test_*.py"))),
                   key=lambda n: (SLOW_FIRST.index(n) if n in SLOW_FIRST else len(SLOW_FIRST), n))
    databases = [d for n in names for d in set(re.findall(r'test_database\("(\w+)"', open(
        os.path.join(BACK_DIR, "tests", f"{n}.py"), encoding="utf-8").read()))]
    twice = {d for d in databases if databases.count(d) > 1}
    if twice:
        sys.exit(f"Two test files use the same database: {', '.join(twice)}")
    start, total, failed = time.time(), 0, []
    with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
        for name, code, count, output in pool.map(run, names):
            total += count
            print(f"{'ok  ' if code == 0 else 'FAIL'} {name}: {count} tests")
            if code or not count:
                failed.append(name)
                print(output)
    count = "import unittest; print(unittest.defaultTestLoader.discover('tests').countTestCases())"
    there = int(subprocess.run([sys.executable, "-c", count], cwd=BACK_DIR, text=True, capture_output=True)
                .stdout.split("\n")[-2])
    print(f"\n{total} of {there} tests in {time.time() - start:.0f} s. {'Failed: ' + ', '.join(failed) if failed else 'All OK.'}")
    return 1 if failed or total != there else 0


if __name__ == "__main__":
    sys.exit(main())

"""Runs every Python test side by side: each test class in its own process, with its own temporary journal folder.
Usage: python -I -B -X utf8 run_tests.py [folder holding the app, default ../desktop] [processes, default 14]
Prints the total number of tests, and the whole output of anything that failed. Exit code 0 only when all passed."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

APP = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent.parent / "desktop").resolve()
WORKERS = int(sys.argv[2]) if len(sys.argv) > 2 else 14
PYTHON = [sys.executable, "-I", "-B", "-X", "utf8"]
# Same start as "unittest discover -s tests", but for the classes named, so both see the same modules.
RUN = ("import sys, unittest; sys.path[:0] = [sys.argv[1], sys.argv[1] + '/tests']; "
       "unittest.main(module=None, argv=['tests'] + sys.argv[2:])")
LIST = ("import sys, unittest\nsys.path[:0] = [sys.argv[1], sys.argv[1] + '/tests']\n"
        "def walk(s):\n"
        "    for t in s:\n"
        "        if isinstance(t, unittest.TestSuite): yield from walk(t)\n"
        "        else: yield t\n"
        "for t in walk(unittest.defaultTestLoader.discover(sys.argv[1] + '/tests', 'test_*.py')):\n"
        "    print('T', type(t).__module__ + '.' + type(t).__qualname__)\n")


def run(code: str, *args: str) -> subprocess.CompletedProcess:
    folder = tempfile.mkdtemp(prefix="tj-tests-")
    try:
        return subprocess.run([*PYTHON, "-c", code, str(APP), *args], cwd=APP, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", env={**os.environ, "AFTERBELL_JOURNAL_DIR": folder})
    finally:
        shutil.rmtree(folder, ignore_errors=True)


start = time.time()
listing = run(LIST)
names = [line[2:].strip() for line in listing.stdout.splitlines() if line.startswith("T ")]
broken = [n for n in names if "_FailedTest" in n]
if listing.returncode or broken or not names:
    print(listing.stdout[-2000:], listing.stderr[-4000:], "\nCould not load every test:", broken)
    sys.exit(1)
counts = {n: names.count(n) for n in dict.fromkeys(names)}
with ThreadPoolExecutor(WORKERS) as pool:
    results = list(pool.map(lambda n: (n, run(RUN, n)), sorted(counts, key=counts.get, reverse=True)))

ran, failed = 0, []
for name, result in results:
    found = re.search(r"^Ran (\d+) tests?", result.stderr, re.M)
    ran += int(found.group(1)) if found else 0
    if result.returncode or not found:
        failed.append(name)
        print(f"===== FAILED {name}\n{result.stdout[-3000:]}\n{result.stderr[-6000:]}")
missing = len(names) - ran
print(f"Ran {ran} of {len(names)} tests in {time.time() - start:.0f}s: "
      + ("OK" if not failed and not missing else f"FAILED in {failed or 'nothing named, but some tests did not run'}"))
sys.exit(1 if failed or missing else 0)

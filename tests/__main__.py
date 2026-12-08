"""Run the suite in parallel: `python -m tests [-j N] [name ...]`.

Each test runs in its own `python -m unittest` process; tests spend their time starting git and
python processes, so they run side by side. Names narrow the run like unittest's (module, class, test).
"""
import argparse
import os
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def tests(names):
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromNames(names) if names else loader.discover("tests", top_level_dir=str(ROOT))
    found, stack = [], [suite]
    while stack:
        s = stack.pop()
        for t in s:
            if isinstance(t, unittest.TestSuite):
                stack.append(t)
            elif isinstance(t, unittest.loader._FailedTest):
                raise SystemExit(str(t._exception))
            else:
                found.append(t.id())
    return found


def kill(proc):
    if os.name == "nt":  # the whole tree: a hung test leaves git and hook processes holding its pipes
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    proc.kill()


def run(name, timeout):
    start = time.perf_counter()
    proc = subprocess.Popen([sys.executable, "-m", "unittest", "-q", name], cwd=ROOT, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill(proc)
        out = proc.communicate()[0] + f"\nkilled: no result in {timeout}s\n"
        return name, 1, 0, time.perf_counter() - start, out
    ran = next((int(x.split()[1]) for x in out.splitlines() if x.startswith("Ran ")), 0)
    return name, proc.returncode, ran, time.perf_counter() - start, out


def main():
    p = argparse.ArgumentParser(prog="python -m tests")
    p.add_argument("-j", type=int, default=min(os.cpu_count() or 4, 16), help="tests at once")
    p.add_argument("--timeout", type=int, default=120, help="seconds one test may take")
    p.add_argument("names", nargs="*")
    a = p.parse_args()
    sys.stdout.reconfigure(errors="replace")  # test output may not fit the console's code page
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    start = time.perf_counter()
    jobs = tests(a.names)
    failed, total = [], 0
    with ThreadPoolExecutor(max(1, a.j)) as pool:
        for name, code, ran, took, out in pool.map(lambda n: run(n, a.timeout), jobs):
            total += ran
            if code:
                failed.append(name)
                print(f"FAIL {name} ({took:.1f}s)\n{out}", flush=True)
    print(f"Ran {total} tests in {len(jobs)} processes, {time.perf_counter() - start:.1f}s")
    if failed:
        print("FAILED: " + ", ".join(failed))
        sys.exit(1)
    print("OK")


if __name__ == "__main__":
    main()

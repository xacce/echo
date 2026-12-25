"""A project of upkeep-auto's tests whose runner runs as a person starts it: a bare origin, a stand-in for gh, a
stand-in test adapter, and facts waited for while it goes on."""
import json
import subprocess
import sys
import time

from echo.testkit import TestCase, module

STEP_SECONDS = 240  # the longest a fact is waited for: a chain of seven tasks through real slots and git

# The project's tests: every line of a *.fake file is one, and passes.
ADAPTER = r'''
import json
from pathlib import Path


def fake(api, argv):
    folder = Path(argv[1])
    if argv[0] == "list":
        print(json.dumps([{"id": line, "file": f.name, "tags": []} for f in sorted(folder.glob("*.fake"))
                          for line in f.read_text().split()]))
    else:
        ids = Path(argv[2]).read_text().split()
        Path(argv[3]).write_text(json.dumps({i: {"result": "passed", "seconds": 0.1} for i in ids}))
    return 0
'''

# The project's GitHub. As there, chains may open and merge their pull requests at once: one command waits for another,
# for they share the list and the clone. The lock ends with its process.
GH = r'''
import json, os, sqlite3, subprocess, sys
from pathlib import Path


def git(*args):
    return subprocess.check_output(["git", "-C", os.environ["CLONE"], *args], text=True).strip()


args = sys.argv[1:]
if args[:2] == ["auth", "token"]:
    print("test")
    sys.exit(0)
file = Path(os.environ["PRS"])
lock = sqlite3.connect(f"{file}.lock", timeout=60, isolation_level=None)
lock.execute("BEGIN EXCLUSIVE")
prs = json.loads(file.read_text()) if file.exists() else {}
if args[:2] == ["pr", "create"]:
    head = args[args.index("--head") + 1]
    url = "https://example.test/pr/" + str(len(prs)+1)
    prs[head] = dict(url=url, base=args[args.index("--base") + 1], state="OPEN", headRefName=head)
    print(url)
elif args[:2] == ["pr", "view"]:
    pr = next((p for p in prs.values() if args[2] in (p["url"], p["headRefName"])), None)
    if not pr:
        sys.exit("no pull requests found")
    print(json.dumps(pr))
elif args[:2] == ["pr", "merge"]:
    pr = next(p for p in prs.values() if p["url"] == args[2])
    base = pr["base"]
    git("fetch", "-q", "origin")
    head = git("rev-parse", "origin/" + pr["headRefName"])
    git("checkout", "-q", "-B", base, "origin/" + base)
    git("merge", "-q", "--no-ff", "-m", "merge", head)
    git("push", "-q", "origin", base)
    pr.update(state="MERGED", headRefOid=head, mergeCommit={"oid": git("rev-parse", "HEAD")})
else:
    sys.exit(str(args))
file.write_text(json.dumps(prs))
'''


class Running(TestCase):
    """`self.p`: the project."""

    def origin(self, unit):
        """The project's committed branches main and develop on an origin; the environment of its commands. UNIT: one
        of the project's, for reading its task store here."""
        p, self.api = self.p, self.p.api(unit)
        self.env = {"PRS": str(p.tmp / "prs"), "ECHO_GH": str(p.tmp / "gh.py"), "CLONE": str(p.tmp / "clone")}
        (p.tmp / "gh.py").write_text(GH, encoding="utf-8")
        origin = str(p.tmp / "origin.git")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", origin], check=True)
        p.git("remote", "add", "origin", origin)
        p.git("push", "-q", "origin", "main", "develop")
        p.git("remote", "set-head", "origin", "main")
        subprocess.run(["git", "clone", "-q", origin, self.env["CLONE"]], check=True)
        for k, v in (("user.name", "test"), ("user.email", "test@example.test")):
            p.git("-C", self.env["CLONE"], "config", k, v)

    def call(self, *argv):
        r = self.p.run(*argv, env=self.env)
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        return r.stdout

    def tasks(self, type_=None) -> list[dict]:
        """Read in this process: a client started every moment beside the runner would only load the machine."""
        with module("tasks.store").Store(self.api, readonly=True, scoped=False) as store:
            found = store.find() if store.exists else []
        return sorted(({k: v for k, v in t.items() if k != "times"}  # they go on while nothing happens
                       for t in found if type_ in (None, t["type"])), key=lambda t: t["id"])

    def runner(self):
        """The project's runner, as a person starts it: it goes on until it is stopped."""
        self.out = open(self.p.tmp / "runner.out", "w+", encoding="utf-8")
        self.addCleanup(self.out.close)
        self.proc = subprocess.Popen([sys.executable, "_echo/client/echo.py", "runner", "start"], cwd=self.p.root,
                                     env=self.p.env(**self.env), stdout=self.out, stderr=subprocess.STDOUT)
        self.addCleanup(module("agents.client").stop, self.proc)

    def stop_runner(self):
        self.call("runner", "stop")
        self.assertEqual(0, self.proc.wait(60), self.said())

    def said(self) -> str:
        self.out.flush()
        logs = sorted(self.p.root.rglob("service-*.log")) + [self.p.tmp / "runner.out"]
        return "\n".join(f"--- {f.name}\n" + f.read_text(encoding="utf-8", errors="replace")[-3000:] for f in logs)

    def until(self, what, fact):
        """The first true answer of FACT while the runner runs."""
        deadline = time.monotonic() + STEP_SECONDS
        while True:
            answer = fact()
            if answer:
                return answer
            stuck = [t for t in self.tasks() if t["status"] == "blocked"]
            if stuck or self.proc.poll() is not None or time.monotonic() > deadline:
                self.fail(f"no {what}: {json.dumps(stuck, ensure_ascii=False)[:3000]}\n"
                          + str([(t["id"], t["type"], t["status"]) for t in self.tasks()]) + "\n" + self.said())
            time.sleep(0.3)

    def show(self, ref, path) -> str:
        self.p.git("fetch", "-q", "origin")
        return self.p.git("show", f"origin/{ref}:{path}")

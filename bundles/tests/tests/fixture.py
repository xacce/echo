"""The tests unit's test project: the set under test, a local unit whose commands are stand-in adapters contributed to
tests:adapters, and an origin. One project per class; each test works in a clone of it (making a project takes
seconds)."""
import copy
import json
import os
import subprocess
import sys
import types
from pathlib import Path

from echo.testkit import Project

# The stand-in adapter: tests are lines `ID TAG ...` in *.fake files (own: *.own) of FOLDER; FAKE_SKIP skips ids, FAKE_FAIL fails ids,
# FAKE_FAIL_SHARED fails ids only in a call with other tests (a test whose result depends on the order), FAKE_DROP
# leaves one out of the report, FAKE_SECONDS=id=N,... reports those times, FAKE_SLEEP=id=N,... sleeps that long on
# them, FAKE_LOAD=id=U,... reports that CPU load by others over them, the test using the rest of the cores (else an
# idle machine; FAKE_NO_LOAD: no load at all). The run log gets the ids of each call and the folder it ran in: a file
# per call (calls in parallel folders appending to one file clobber each other on Windows), read back in time order.
# A `group=G` word puts the test into the group G; FAKE_GROUP_SECONDS=G=N,... reports N as the wall time of G in each
# call that ran it. The report says the ids ran in their order ("$ordered").
FAKE = '''import json, os, subprocess, time
from pathlib import Path


def _files(folder, glob):
    return subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", glob], cwd=folder,
                          capture_output=True, text=True).stdout.split()


def _lines(folder, files):
    for f in files:
        for line in (Path(folder) / f).read_text().splitlines():
            if line.strip():
                tid, *words = line.split()
                yield f, tid, words


def _adapter(argv, glob):
    folder = argv[1]
    files = _files(folder, glob)
    if argv[0] == "list":
        items = []
        for f, tid, words in _lines(folder, files):
            group = next((w[6:] for w in words if w.startswith("group=")), None)
            items.append({"id": tid, "file": f, "tags": [w for w in words if not w.startswith("group=")],
                          **({"group": group} if group else {})})
        print(json.dumps(items))
        return 0
    ids = Path(argv[2]).read_text().split()
    log = lambda k, line: Path(f"{os.environ[k]}.{time.time_ns():020d}.{os.getpid()}").write_text(line)
    log("FAKE_RUN_LOG", " ".join(ids))
    if os.environ.get("FAKE_TIMEOUT_LOG"):
        log("FAKE_TIMEOUT_LOG", f"{os.environ.get('ECHO_TEST_TIMEOUT', '')} {' '.join(ids)}")
    if os.environ.get("FAKE_WHERE_LOG"):
        log("FAKE_WHERE_LOG", folder)
    pairs = lambda k: dict(x.split("=") for x in os.environ.get(k, "").split(",") if x)
    for i, sec in pairs("FAKE_SLEEP").items():
        if i in ids:
            time.sleep(float(sec))
    fail, seconds, load = os.environ.get("FAKE_FAIL", "").split(","), pairs("FAKE_SECONDS"), pairs("FAKE_LOAD")
    fail += os.environ.get("FAKE_FAIL_SHARED", "").split(",") if len(ids) > 1 else []
    skip = os.environ.get("FAKE_SKIP", "").split(",")
    timed = os.environ.get("FAKE_TIMEOUT", "").split(",")
    group_of = {tid: next((w[6:] for w in words if w.startswith("group=")), None)
                for _, tid, words in _lines(folder, files)}
    walls = pairs("FAKE_GROUP_SECONDS")
    report = {i: {"result": ("failed" if i in fail else "timeout" if i in timed else "skipped" if i in skip
                             else "passed"),
                  "seconds": float(seconds.get(i, 0.1)),
                  **({} if os.environ.get("FAKE_NO_LOAD") else {"load": {"cpu": float(load.get(i, 0)),
                                                                   "own": 1 - float(load.get(i, 0)), "disk": 0.0}})}
              for i in ids if i != os.environ.get("FAKE_DROP")}
    report["$ordered"] = True
    ran = {group_of.get(i) for i in ids} & set(walls)
    if ran:
        report["$groups"] = {g: {"seconds": float(walls[g])} for g in ran}
    Path(argv[3]).write_text(json.dumps(report))
    return 0


def fake(api, argv):
    return _adapter(argv, "*.fake")


def own(api, argv):
    return _adapter(argv, "*.own")
'''

FAKE_GH = """import json, os, sys
with open(os.environ["FAKE_GH_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1:3] == ["pr", "view"]:
    print("no pull requests found", file=sys.stderr); sys.exit(1)
print("https://example.test/pr/1")
"""

# A contract adapter's source: `list` prints LISTING, `run` writes REPORT, both Python expressions (a contract test
# sets one of them wrong on purpose).
GOOD_LIST = 'json.dumps([{"id": "d", "file": "base.fake"}])'
GOOD_REPORT = 'json.dumps({"d": {"result": "passed", "seconds": 0.1}})'


def adapter_source(listing: str, report: str = GOOD_REPORT) -> str:
    return ("import json\n"
            "from pathlib import Path\n"
            "def adapter(api, argv):\n"
            "    if argv[0] == 'list':\n"
            f"        print({listing})\n"
            "    else:\n"
            f"        Path(argv[3]).write_text({report})\n"
            "    return 0\n")


def adapter_printing(text: str) -> str:
    """An adapter whose `list` writes TEXT as it is: JSON, or exactly what is not JSON."""
    return f"import sys\ndef adapter(api, argv):\n    sys.stdout.write({text!r})\n    return 0\n"


def local_unit(adapters: dict[str, str], configure: dict | None = None, contrib: dict | None = None,
               requires: dict | None = None) -> dict:
    """The local unit: each adapter NAME is the local command NAME running `module:function`; `contrib` adds its
    other contributions (a task type, a point) and `requires` the units it contributes to. The speed suites run with
    test_deep_performance on (its own default is off) unless `configure` sets it."""
    configure = dict(configure or {})
    configure["tests"] = {"test_deep_performance": True, **(configure.get("tests") or {})}
    return {"name": "local", "description": "the test project.", "api": 1,
            "requires": {"tests": ">=1", **(requires or {})},
            "commands": dict(adapters),
            "contrib": {"tests:adapters": [{"id": n, "value": {"name": n, "command": n}} for n in adapters],
                        **(contrib or {})},
            "configure": configure}


ADAPTERS = {"fake": "fake:fake"}


def scripts_api(folder: Path):
    """A stand-in API for tests.engine without a project: the command `<unit> <command> ARGS` runs
    `folder/<command>.py ARGS`."""
    return types.SimpleNamespace(command=lambda unit, cmd, args: [sys.executable, str(folder / f"{cmd}.py"), *args],
                                 env=lambda: dict(os.environ))


def logged(path: Path) -> list[str]:
    """The lines the fake adapter logged to `path`, a file per call, in time order."""
    return [f.read_text() for f in sorted(path.parent.glob(path.name + ".*"))]


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout.strip()


class TestsProject:
    """A clone of the class's project (origin: a bare clone of it) with the fake adapter and base.fake (b1)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.template = Project(["tests"], files={"_echo/local/unit.json": json.dumps(local_unit(ADAPTERS), indent=1),
                                                 "_echo/local/src/fake.py": FAKE, "base.fake": "b1\n"})
        cls.addClassCleanup(cls.template.close)

    def setUp(self):
        super().setUp()
        self.tmp = self.temp_root()
        self.origin = self.tmp / "origin.git"
        repo = self.tmp / "project"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.template.root), str(self.origin)], check=True)
        subprocess.run(["git", "clone", "-q", "-c", "core.autocrlf=false", str(self.origin), str(repo)], check=True)
        for k, v in (("user.email", "test@echo"), ("user.name", "echo test")):
            git(repo, "config", k, v)
        self.p = copy.copy(self.template)
        self.p.root, self.p.tmp, self.p._runtimes = repo, self.tmp, []
        self.addCleanup(lambda: [rt.close() for rt in self.p._runtimes])
        self.repo = repo
        self.runs = self.tmp / "runs.log"
        (self.tmp / "fake_gh.py").write_text(FAKE_GH, encoding="utf-8")

    def echo(self, *argv: str, **env) -> subprocess.CompletedProcess:
        return self.p.run(*argv, env={"ECHO_GH": str(self.tmp / "fake_gh.py"), "FAKE_GH_LOG": str(self.tmp / "gh.log"),
                                      "FAKE_RUN_LOG": str(self.runs), **env})

    def run_tests(self, *argv: str, **env) -> subprocess.CompletedProcess:
        return self.echo("tests", *argv, **env)

    def write(self, name: str, text: str) -> Path:
        return self.p.write(name, text)

    def commit(self, name: str, text: str = "x\n", hook: bool = False) -> subprocess.CompletedProcess:
        """NAME written and committed; hook: through the project's pre-commit points (lint) first, as git runs them."""
        self.write(name, text)
        git(self.repo, "add", name)
        checked = self.echo("git-hook", "pre-commit") if hook else None
        if checked is not None and checked.returncode != 0:
            git(self.repo, "reset", "-q", "--", name)
            return checked
        return subprocess.run(["git", "-C", str(self.repo), "commit", "-q", "-m", name], capture_output=True,
                              text=True)

    def local(self, adapters: dict[str, str] | None = None, configure: dict | None = None,
              files: dict[str, str] | None = None, contrib: dict | None = None,
              requires: dict | None = None) -> None:
        """The local unit rewritten (more adapters, settings, contributions, the units it needs, its modules) and
        committed."""
        self.write("_echo/local/unit.json", json.dumps(local_unit({**ADAPTERS, **(adapters or {})}, configure, contrib,
                                                                  requires), indent=1))
        for name, text in (files or {}).items():
            self.write(name, text)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "local")

    def ran(self) -> list[str]:
        return logged(self.runs)

    def journal(self) -> Path:
        """The clone store tests:journal."""
        return self.repo / ".git" / "echo" / "data" / "tests" / "journal"

    def owners(self) -> Path:
        return self.repo / "_echo" / "data" / "tests" / "owners"

    def owners_file(self, name: str) -> dict:
        """The owner catalog's record NAME (a task id, or `base`)."""
        return json.loads((self.repo / "_echo" / "data" / "tests" / "owners" / f"{name}.json").read_text(encoding="utf-8"))

    def head(self) -> tuple[str, list[str]]:
        """HEAD's subject and the files it changed."""
        out = subprocess.run(["git", "-C", str(self.repo), "show", "--name-only", "--format=%s", "HEAD"],
                             capture_output=True, text=True).stdout.split("\n")
        return out[0], [l for l in out[1:] if l]

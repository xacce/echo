"""versions: the status picture (git, the reports, the notes), the schemes, and `make` with its handlers."""
import json
import os
import shlex
import subprocess
from datetime import date
from pathlib import Path

from echo.testkit import TestCase, module

# a chain and a task outside any chain: the same card; the chain names its branch
REPORTERS = '''import subprocess, time

def good(api, p):
    return [{"stage": "work", "items": [
        {"id": "#72", "title": "status-core", "state": "#73 идёт", "branch": "chain/open",
         "since": "2000-01-01T00:00:00Z", "link": "https://example.test/72", "progress": {"done": 5, "total": 10}},
        {"id": "#80", "title": "lone task", "state": "ждёт", "detail": "dev tests stale",
         "progress": {"done": 1, "total": 2}}]},
        {"stage": "dev", "items": [], "holds": ["dev tests stale"]}]

def fail(api, p):
    raise api.EchoError("boom")

def crash(api, p):
    raise RuntimeError("kaput")

def shape(api, p):
    return [{"stage": "nowhere"}]

def slow(api, p):
    time.sleep(30)
    return []

def _on_dev(api, item, name):
    sha = api.git("rev-parse", "dev")
    return [{"stage": "dev", "items": [{"id": item, "title": name, "state": "in dev", "detail": name + " detail",
                                        "commit": sha}], "holds": []}]

def one(api, p):
    return _on_dev(api, "#1", "one")

def two(api, p):
    return _on_dev(api, "#2", "two")

def notes(api, p):
    out = []
    for name in sorted(api.git("ls-tree", "--name-only", p["ref"], "--", "notes/").splitlines()):
        first, _, rest = api.git("show", p["ref"] + ":" + name).partition("\\n")
        out.append({"id": name.rsplit("/", 1)[-1], "title": rest.strip(), "bump": first.split(":")[1].strip()})
    return out
'''


def commit(p, message: str, day: int, files: dict[str, str] | None = None) -> None:
    """A commit dated `day` of January 2001: dates on the lines are the same in every run."""
    for name, text in (files or {}).items():
        p.write(name, text)
    p.git("add", "-A")
    when = f"2001-01-{day:02d}T00:00:00Z"
    subprocess.run(["git", "-C", str(p.root), "commit", "-q", "--allow-empty", "-m", message], check=True,
                   capture_output=True, env={**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when})


def local(p, contrib: dict, configure: dict | None = None) -> None:
    p.write("_echo/local/unit.json", json.dumps({"name": "local", "description": "the test project.", "api": 1,
                                                 "requires": {"versions": ">=1"}, "contrib": contrib,
                                                 "configure": configure or {}}))


class StatusTests(TestCase):
    def pipeline(self, contrib: dict | None = None, configure: dict | None = None):
        """main (staging) at v1.0.0 plus one fix; dev branched after it with two finished chains, one with a note.
        chain/merged is merged into dev, chain/open is not (origin has it at the same head; origin's chain/old is
        merged)."""
        p = self.project(units=["versions"], files={"_echo/local/src/rep.py": REPORTERS})
        local(p, {"versions:notes": [{"id": "notes", "run": "rep:notes"}], **(contrib or {})},
              {"pr": {"dev": "dev", "staging": "main"}, **(configure or {})})
        commit(p, "config", 1)
        p.git("tag", "v1.0.0")
        commit(p, "fix: after release", 2, {"fix.txt": "x\n"})
        p.git("checkout", "-q", "-b", "dev")
        commit(p, "#5 Finish: feature A", 3, {"notes/task-5.md": "bump: minor\n\nRun the thing.\n"})
        p.git("branch", "chain/merged")
        commit(p, "#6 Finish: feature B", 4, {"b.txt": "b\n"})
        p.git("checkout", "-q", "-b", "chain/open", "main")
        commit(p, "open work", 5, {"o.txt": "o\n"})
        p.git("update-ref", "refs/remotes/origin/chain/open", "chain/open")
        p.git("update-ref", "refs/remotes/origin/chain/old", "chain/merged")
        p.git("checkout", "-q", "dev")
        return p

    def status(self, p, *args: str) -> tuple[list[str], dict]:
        text, data = p.run("versions", "status", *args), p.run("versions", "status", "--json", *args)
        self.assertEqual((text.returncode, data.returncode), (0, 0), text.stderr + data.stderr)
        return text.stdout.splitlines(), json.loads(data.stdout)

    def sha(self, p, ref: str) -> str:
        return p.git("rev-parse", "--short", ref)

    def test_alone_it_prints_the_three_blocks(self):
        p = self.pipeline()
        lines, data = self.status(p)
        where = (f"dev @{self.sha(p, 'dev')} · staging main @{self.sha(p, 'main')} · v1.0.0; next 1.0.1 "
                 "(1 note(s) for it)")
        self.assertEqual(lines, [
            "in work: none -> nothing in work",
            "done, not in dev: 1 branch(es) dev lacks",
            "  chain/open · 2001-01-05",
            "  -> nothing holds them",
            "in dev, not in a version: 3 since v1.0.0, 2 not in staging",
            f"  {where}",
            "  #6 Finish: feature B · 2001-01-04",
            "  #5 Finish: feature A · 2001-01-03",
            "  fix: after release · 2001-01-02",
            "  note task-5.md: Run the thing. (minor)",
            "  -> nothing holds it"])
        self.assertEqual(list(data), ["in_work", "not_in_dev", "in_dev", "problems"])
        self.assertEqual(data["in_work"]["reporters"], 1)  # the tasks report, which has no tasks here
        dev = data["in_dev"]
        self.assertEqual((dev["dev"]["branch"], dev["staging"]["branch"], dev["count"], dev["not_in_staging"]),
                         ("dev", "main", 3, 2))
        self.assertEqual((dev["version"], dev["next"], dev["where"]), ("1.0.0", "1.0.1", where))
        self.assertEqual(dev["notes"], [{"id": "task-5.md", "title": "Run the thing.", "bump": "minor"}])
        self.assertEqual([(b["branch"], b["head"]) for b in data["not_in_dev"]["items"]],
                         [("chain/open", self.sha(p, "chain/open"))])
        self.assertEqual(data["problems"], [])
        self.assertEqual(module("versions.status").render(data), lines)  # the text is the JSON laid out

    def test_a_report_lands_under_its_stage(self):
        p = self.pipeline({"versions:report": [{"id": "board", "run": "rep:good"}]})
        lines, data = self.status(p)
        self.assertEqual(lines[:8], ["in work: 2 unit(s)",
                                     "  #72 status-core [#####-----] 5/10",
                                     "    #73 идёт",
                                     "  #80 lone task [#####-----] 1/2",
                                     "    ждёт: dev tests stale",
                                     "  -> nothing holds them",
                                     "done, not in dev: 1 branch(es) dev lacks",
                                     "  chain/open · #72 status-core · 2001-01-05"])
        self.assertEqual(lines[-1], "  -> held: dev tests stale")
        self.assertNotIn("https://example.test/72", "\n".join(lines))
        self.assertEqual([i["source"] for i in data["in_work"]["items"]], ["local:board"] * 2)
        self.assertIn("    #73 идёт\n    https://example.test/72\n", p.run("versions", "status", "-v").stdout)

    def test_a_failing_wrong_or_slow_report_is_one_line_each(self):
        bad = ("good", "fail", "crash", "shape", "slow")
        p = self.pipeline({"versions:report": [{"id": n, "run": f"rep:{n}"} for n in bad]})
        data = module("versions.status").collect(p.api("versions"), timeout=2)
        lines = module("versions.status").render(data)
        self.assertEqual(lines[0], "in work: 2 unit(s)")
        problems = [line for line in lines if line.startswith("!")]
        self.assertEqual(problems[:2], ["! status reporter local:crash: RuntimeError: kaput",  # in the point's order
                                        "! status reporter local:fail: boom"])
        self.assertTrue(problems[2].startswith("! status reporter local:shape: result for versions:report:"),
                        problems[2])
        self.assertIn("stage", problems[2])
        self.assertEqual(problems[3:], ["! status reporter local:slow: timed out after 2s"])
        self.assertEqual([line.split(":")[0] for line in lines if not line.startswith((" ", "!"))],
                         ["in work", "done, not in dev", "in dev, not in a version"])

    def test_origin_refs_are_read_when_the_clone_has_them(self):
        p = self.pipeline()
        p.git("update-ref", "refs/remotes/origin/dev", "dev~1")
        p.git("checkout", "-q", "chain/open")
        commit(p, "more work", 6, {"o.txt": "o2\n"})  # the local branch is ahead of origin's: both are listed
        lines, _ = self.status(p)
        self.assertEqual(lines[1:6], ["done, not in dev: 2 branch(es) origin/dev lacks",
                                      "  chain/open · 2001-01-06",
                                      "  origin/chain/open · 2001-01-05",
                                      "  -> nothing holds them",
                                      "in dev, not in a version: 2 since v1.0.0, 1 not in staging"])
        self.assertTrue(lines[6].startswith(f"  origin/dev @{self.sha(p, 'dev~1')} · "), lines[6])

    def test_two_dev_items_on_one_commit_both_stay(self):
        p = self.pipeline({"versions:report": [{"id": "one", "run": "rep:one"}, {"id": "two", "run": "rep:two"}]})
        lines, data = self.status(p)
        head = p.git("rev-parse", "dev")
        hung = next(c for c in data["in_dev"]["commits"] if c["commit"] == head)
        self.assertEqual([(i["id"], i["detail"]) for i in hung["items"]], [("#1", "one detail"), ("#2", "two detail")])
        self.assertEqual(data["in_dev"]["items"], [])  # neither is a second card
        self.assertIn("  #6 Finish: feature B · 2001-01-04 · one detail · two detail", lines)

    def test_a_task_is_a_card_through_the_tasks_report(self):
        p = self.pipeline()
        for args in (("add", "Do the work", "--model-tag", "medium"), ("move", "1", "open")):  # a draft is no card
            r = p.run("tasks", *args)
            self.assertEqual(r.returncode, 0, r.stderr)
        lines, data = self.status(p)
        self.assertEqual(lines[0], "in work: 1 unit(s)")
        self.assertEqual([(i["id"], i["title"], i["source"]) for i in data["in_work"]["items"]],
                         [("#1", "Do the work", "versions:tasks")])

    def test_a_bad_setting_or_note_is_a_problem_not_a_crash(self):
        p = self.pipeline(configure={"pr": {"dev": "-x", "staging": "main"}})
        p.write("notes/bad.md", "bump: huge\n\nx\n")
        p.git("add", "-A")
        p.git("commit", "-q", "-m", "bad note", "--no-verify")
        p.git("checkout", "-q", "main")
        lines, _ = self.status(p)
        self.assertIn("done, not in dev: unknown, no dev branch", lines)
        self.assertIn("in dev, not in a version: no dev branch: see the problem below", lines)
        self.assertTrue(any(line.startswith("! dev: pr setting dev must be a branch name") for line in lines), lines)


class OneBranchTests(TestCase):
    """No settings: dev and staging are the main branch."""

    def setUp(self):
        self.p = self.project(units=["versions"], local={"requires": {"versions": ">=1"}})
        self.head = self.p.git("rev-parse", "--short", "HEAD")

    def lines(self) -> list[str]:
        r = self.p.run("versions", "status")
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.splitlines()

    def test_dev_equals_staging_says_nothing_to_release(self):
        self.p.git("tag", "v1.0.0")
        self.assertEqual(self.lines()[1:], [
            "done, not in dev: none, every branch is in main",
            "  -> nothing holds them",
            "in dev, not in a version: none, dev = v1.0.0",
            f"  main @{self.head} = staging · v1.0.0",
            "  -> nothing to release"])

    def test_no_version_yet(self):
        lines = self.lines()
        self.assertEqual(lines[3:5], ["in dev, not in a version: 1, no version yet",
                                      f"  main @{self.head} = staging · no version yet"])
        self.assertRegex(lines[5], r"^  init · \d{4}-\d\d-\d\d$")
        self.assertEqual(lines[6:], ["  -> nothing holds it"])


class SchemeTests(TestCase):
    def test_next_after(self):
        v, day = module("versions.versions"), date(2026, 3, 7)
        self.assertEqual(v.next_after("semver", ["0.9.1", "0.10.0", "0.2.0"], "patch"), "0.10.1")
        self.assertEqual(v.next_after("semver", [], "minor"), "0.1.0")
        self.assertEqual(v.next_after("counter", ["2", "10", "9"]), "11")
        self.assertEqual(v.next_after("counter", []), "1")
        self.assertEqual(v.next_after("calver", [], today=day), "2026.03.07.1")
        self.assertEqual(v.next_after("calver", ["2026.03.06.4"], today=day), "2026.03.07.1")
        self.assertEqual(v.next_after("calver", ["2026.03.07.1", "2026.03.07.2"], today=day), "2026.03.07.3")
        self.assertEqual([v.bumped("1.2.3", b) for b in v.BUMPS], ["1.2.4", "1.3.0", "2.0.0"])
        with self.assertRaisesRegex(ValueError, "semver needs a bump"):
            v.next_after("semver", ["1.0.0"], None)


HANDLERS = '''import subprocess

def _sub(api, name, args):
    root = api.project.root
    with open(root / "fired.log", "a", encoding="utf-8") as f:
        f.write(" ".join([name, *args]) + "\\n")
    if (root / ("fail-" + name + ".flag")).exists():
        (root / "half-done.txt").write_text("x")
        raise api.EchoError(name + " broke")
    if (root / ("refuse-" + name + ".flag")).exists():
        raise api.Refuse(name + " says no")
    if (root / ("litter-" + name + ".flag")).exists():
        (root / "left").mkdir()
        (root / "left" / (name + ".txt")).write_text(args[0])
    if (root / ("commit-" + name + ".flag")).exists():
        (root / (name + ".txt")).write_text(args[0])
        subprocess.run(["git", "add", name + ".txt"], cwd=root, check=True)
        subprocess.run(["git", "commit", "-q", "-m", name], cwd=root, check=True)

def a(api, p):
    _sub(api, "a", [p["version"], p["base"]])

def b(api, p):
    _sub(api, "b", [p["version"], p["base"]])

def pub(api, p):
    _sub(api, "pub", [p["version"], p["commit"]])

def notes(api, p):
    f = api.project.root / "bump.txt"
    bump = f.read_text().strip() if f.exists() else ""
    return [{"id": "n", "title": "a note", "bump": bump}] if bump else []
'''
MAKE = {"versions:new-version": [{"id": "a", "run": "sub:a"}, {"id": "b", "run": "sub:b"}],
        "versions:published": [{"id": "pub", "run": "sub:pub"}]}


def undo_commands(message: str) -> list[list[str]]:
    """The recovery `make` prints after "to drop them: `...`", as argv lists."""
    line = message.split("to drop them: `", 1)[1].split("`", 1)[0]
    return [shlex.split(c) for c in line.split(" && ")]


class MakeTests(TestCase):
    def setUp(self):
        self.p = self.project(units=["versions"], files={"_echo/local/src/sub.py": HANDLERS,
                                                         ".gitignore": "fired.log\n*.flag\nbump.txt\n"})
        self.config("counter")

    def config(self, scheme: str, notes: bool = False) -> None:
        local(self.p, {**MAKE, **({"versions:notes": [{"id": "notes", "run": "sub:notes"}]} if notes else {})},
              {"pr": {"staging": "main"}, "versions": {"scheme": scheme}})
        self.p.git("add", "-A")
        self.p.git("commit", "-q", "-m", "config")

    def flag(self, name: str) -> None:
        self.p.write(f"{name}.flag", "")

    def head(self) -> str:
        return self.p.git("rev-parse", "HEAD")

    def tags(self) -> list[str]:
        return self.p.git("tag").split()

    def fired(self) -> list[str]:
        log = self.p.root / "fired.log"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def versions(self, *args: str):
        return self.p.run("versions", *args)

    def bare_origin(self) -> Path:
        bare = self.p.tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
        self.p.git("remote", "add", "origin", str(bare))
        return bare

    def test_semver_bump_is_the_callers_else_a_patch_whatever_the_notes_ask(self):
        self.config("semver")
        r = self.versions("next")
        self.assertEqual(r.returncode, 1)
        self.assertIn("semver needs a bump: pass --bump", r.stderr)
        self.p.git("tag", "v1.4.2")
        self.p.git("tag", "vjunk")
        self.p.git("checkout", "-q", "-b", "side")
        self.p.git("commit", "-q", "--allow-empty", "-m", "side")
        self.p.git("tag", "v9.0.0")
        self.p.git("checkout", "-q", "main")
        self.assertEqual(self.versions("next", "--bump", "major").stdout.strip(), "2.0.0")
        self.config("semver", notes=True)
        self.p.write("bump.txt", "minor")
        self.assertEqual(self.versions("next").stdout.strip(), "1.4.3")  # a minor note still makes a patch
        self.assertEqual(self.versions("next", "--bump", "minor").stdout.strip(), "1.5.0")

    def test_nothing_to_release_has_its_own_exit_code(self):
        self.config("semver", notes=True)
        for action in ("next", "make"):
            r = self.versions(action)
            self.assertEqual(r.returncode, 3, r.stderr)
            self.assertIn("nothing to release", r.stderr)
        self.assertEqual((self.tags(), self.fired()), ([], []))

    def test_make_prepares_tags_the_result_and_publishes(self):
        base = self.head()
        self.flag("commit-a")
        self.flag("commit-b")
        r = self.versions("make")
        self.assertEqual(r.returncode, 0, r.stderr)
        commit = self.head()
        self.assertEqual(r.stdout.strip(), f"v1 at {commit[:12]}")
        self.assertEqual(self.p.git("rev-list", "--count", f"{base}..{commit}"), "2")
        self.assertEqual(self.p.git("rev-parse", "v1^{commit}"), commit)
        self.assertEqual(self.fired(), [f"a 1 {base}", f"b 1 {base}", f"pub 1 {commit}"])
        r = self.versions("make")
        self.assertEqual(r.returncode, 1)
        self.assertIn("HEAD is already v1", r.stderr)
        self.p.git("commit", "-q", "--allow-empty", "-m", "more")
        self.assertEqual(self.versions("make").stdout.split()[0], "v2")

    def test_make_refuses_off_staging_and_dirty(self):
        self.p.git("checkout", "-q", "-b", "dev")
        self.assertIn("staging branch 'main'", self.versions("make").stderr)
        self.p.git("checkout", "-q", "main")
        self.p.write("_echo/local/src/sub.py", HANDLERS + "\n")
        self.assertIn("uncommitted changes", self.versions("make").stderr)
        self.assertEqual((self.tags(), self.fired()), ([], []))

    def test_make_refuses_when_behind_origin(self):
        bare = self.bare_origin()
        self.p.git("commit", "-q", "--allow-empty", "-m", "made in another clone")
        self.p.git("tag", "v1")
        self.p.git("push", "-q", "origin", "main", "v1")
        self.p.git("reset", "-q", "--hard", "HEAD~1")
        self.p.git("tag", "-d", "v1")
        head = self.head()
        r = self.versions("make")
        self.assertRegex(r.stderr, "1 commit\\(s\\) behind origin/main.*nothing was done")
        self.assertEqual((self.head(), self.fired()), (head, []))
        self.assertEqual(subprocess.run(["git", "-C", str(bare), "tag"], capture_output=True, text=True).stdout.split(),
                         ["v1"])

    def test_a_failed_or_refused_prepare_tags_nothing_and_says_how_to_undo(self):
        base = self.head()
        self.flag("commit-a")
        self.flag("fail-b")
        r = self.versions("make")
        self.assertEqual(r.returncode, 1)
        self.assertIn("v1: versions:new-version stopped it:\nb broke\n", r.stderr)
        self.assertIn(f"`git reset --hard {base} && git clean -fd -- half-done.txt`", r.stderr)
        self.assertEqual(self.tags(), [])
        for cmd in undo_commands(r.stderr):
            subprocess.run(cmd, cwd=self.p.root, check=True, capture_output=True)
        self.assertEqual(self.head(), base)
        self.assertEqual(self.p.git("status", "--porcelain"), "")
        (self.p.root / "fail-b.flag").unlink()
        self.flag("refuse-b")
        r = self.versions("make")
        self.assertIn("v1: versions:new-version stopped it:\nlocal:b: b says no\n", r.stderr)
        self.assertEqual(self.tags(), [])

    def test_make_pushes_to_origin(self):
        bare = self.bare_origin()
        r = self.versions("make")
        self.assertEqual(r.returncode, 0, r.stderr)
        remote = subprocess.run(["git", "-C", str(bare), "show-ref"], capture_output=True, text=True).stdout
        self.assertIn("refs/tags/v1", remote)
        self.assertIn("refs/heads/main", remote)

    def test_a_failed_push_says_how_to_push_and_publish(self):
        self.bare_origin()
        self.p.git("push", "-q", "origin", "main")
        self.p.git("remote", "set-url", "--push", "origin", str(self.p.tmp / "missing.git"))
        r = self.versions("make")
        head = self.head()
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"v1 is tagged at {head[:12]} but the push failed", r.stderr)
        self.assertIn("`git push origin main refs/tags/v1`", r.stderr)
        self.assertIn(f"`python _echo/client/echo.py versions publish 1 {head}`", r.stderr)
        self.assertNotIn("pub", "\n".join(self.fired()))
        self.assertIn("HEAD is already v1 and is not on origin: push by hand", self.versions("make").stderr)

    def test_a_new_file_left_uncommitted_is_refused(self):
        base = self.head()
        self.flag("commit-a")
        self.flag("litter-b")
        r = self.versions("make")
        self.assertEqual(r.returncode, 1)
        self.assertIn("left uncommitted changes or new files; nothing is tagged", r.stderr)
        self.assertIn(f"`git reset --hard {base} && git clean -fd -- left/`", r.stderr)
        self.assertEqual(self.tags(), [])
        for cmd in undo_commands(r.stderr):
            subprocess.run(cmd, cwd=self.p.root, check=True, capture_output=True)
        self.assertFalse((self.p.root / "left").exists())

    def test_a_push_refused_as_non_fast_forward_says_drop_and_redo(self):
        self.bare_origin()
        self.p.git("push", "-q", "origin", "main")
        base = self.head()
        moved = self.temp_root()  # another clone pushed staging after make's fetch
        subprocess.run(["git", "init", "-q", "--bare", str(moved)], check=True)
        self.p.git("commit", "-q", "--allow-empty", "-m", "pushed by another clone")
        self.p.git("push", "-q", str(moved), "main")
        self.p.git("reset", "-q", "--hard", base)
        self.p.git("remote", "set-url", "--push", "origin", str(moved))
        r = self.versions("make")
        self.assertIn("origin/main moved since the fetch", r.stderr)
        self.assertIn(f"`git tag -d v1 && git reset --hard {base} && git pull --ff-only origin main`", r.stderr)
        self.assertNotIn("push by hand", r.stderr)
        pushed = subprocess.run(["git", "-C", str(moved), "tag"], capture_output=True, text=True, check=True).stdout
        self.assertEqual(pushed, "")  # the tag neither: a dropped version is not on origin

    def test_a_failed_publish_says_how_to_run_it_again(self):
        self.flag("fail-pub")
        r = self.versions("make")
        head = self.head()
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"v1 is made at {head[:12]}; versions:published failed:\npub broke\n", r.stderr)
        self.assertIn(f"`python _echo/client/echo.py versions publish 1 {head}`", r.stderr)
        self.assertEqual(self.tags(), ["v1"])
        (self.p.root / "fail-pub.flag").unlink()
        r = self.versions("publish", "1", head)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.fired()[-1], f"pub 1 {head}")

    def made(self, key: str):
        r = self.versions("made", key)
        return json.loads(r.stdout) if r.returncode == 0 else r.returncode

    def test_a_key_answers_with_the_version_made_for_it_whatever_failed_after_the_tag(self):
        self.flag("commit-a")
        self.flag("fail-pub")
        self.assertEqual(self.versions("make", "--key", "mine").returncode, 1)
        head = self.head()
        self.assertEqual(self.made("mine"), {"version": "1", "commit": head, "tag": head})
        self.assertEqual(self.made("other"), 3)
        self.assertIn("HEAD is already v1", self.versions("make", "--key", "other").stderr)
        self.assertEqual(self.made("other"), 3)  # a refusal claims nothing
        self.p.git("commit", "-q", "--allow-empty", "-m", "more")
        self.versions("make", "--key", "mine")
        self.assertEqual(self.made("mine")["version"], "2")  # the last one made for it
        self.assertEqual(self.versions("made", "mine", "--forget").returncode, 0)
        self.assertEqual((self.made("mine"), self.tags()), (3, ["v1", "v2"]))
        self.assertEqual(self.p.git("for-each-ref", "refs/echo"), "")

    def test_a_key_claims_no_tag_that_make_fetched_or_a_person_made(self):
        self.bare_origin()
        self.p.git("push", "-q", "origin", "main", "HEAD:refs/tags/v1")  # another clone's; not here before make
        self.assertEqual(self.tags(), [])
        self.assertIn("HEAD is already v1", self.versions("make", "--key", "mine").stderr)
        self.assertEqual((self.tags(), self.made("mine")), (["v1"], 3))
        self.p.git("commit", "-q", "--allow-empty", "-m", "more")
        self.flag("fail-a")  # stopped before the tag; then a person tags the very commit
        self.assertEqual(self.versions("make", "--key", "mine").returncode, 1)
        self.p.git("tag", "v2")
        self.assertEqual(self.made("mine"), 3)

    def test_a_key_names_the_scheme_s_version_beside_another_tag(self):
        self.config("semver")
        self.p.git("tag", "v1.0")  # no version of the scheme
        self.assertEqual(self.versions("make", "--bump", "major", "--key", "mine").returncode, 0)
        self.assertEqual(self.made("mine"), {"version": "1.0.0", "commit": self.head(), "tag": self.head()})

    def test_a_bad_key_is_refused_before_anything_is_done(self):
        for key in ("a/b", "../x", ""):
            self.assertIn("a key is", self.versions("make", "--key", key).stderr)
        self.assertEqual((self.tags(), self.fired()), ([], []))

    def signer(self, ok: bool = True) -> None:
        """Every tag signed (tag.gpgSign) by a stand-in for gpg."""
        gpg = self.p.tmp / "gpg.sh"
        gpg.write_text("#!/bin/sh\ncat > /dev/null\n" + (
            "printf '\\n[GNUPG:] SIG_CREATED D\\n' >&2\n"
            "printf -- '-----BEGIN PGP SIGNATURE-----\\n\\nstand-in\\n-----END PGP SIGNATURE-----\\n'\n" if ok else
            "echo 'no secret key' >&2\nexit 2\n"), encoding="utf-8", newline="\n")
        gpg.chmod(0o755)
        for k, v in (("tag.gpgSign", "true"), ("gpg.program", gpg.as_posix()), ("user.signingKey", "me")):
            self.p.git("config", k, v)

    def test_a_signed_tag_is_signed_with_a_key_and_without(self):
        bare = self.bare_origin()
        self.signer()
        for tag, args in (("v1", ("--key", "mine")), ("v2", ())):
            r = self.versions("make", *args)
            self.assertEqual(r.returncode, 0, r.stderr)
            said = subprocess.run(["git", "-C", str(bare), "cat-file", "tag", tag], capture_output=True, text=True,
                                  check=True).stdout
            self.assertIn(f"object {self.head()}\ntype commit\ntag {tag}\n", said)
            self.assertIn("stand-in", said)
            self.p.git("commit", "-q", "--allow-empty", "-m", "more")
        signed, commit = self.p.git("rev-parse", "v1", "v1^{commit}").split()
        self.p.git("tag", "-d", "v1")  # the signed tag itself is known, and kept, without the tag's ref
        self.assertEqual(self.made("mine"), {"version": "1", "commit": commit, "tag": signed})
        self.assertEqual(self.p.git("cat-file", "-t", signed), "tag")

    def test_a_tag_that_cannot_be_signed_is_not_made(self):
        base = self.head()
        self.signer(ok=False)
        self.flag("commit-a")
        r = self.versions("make", "--key", "mine")
        self.assertEqual(r.returncode, 1)
        self.assertIn("v1 cannot be signed", r.stderr)
        self.assertIn("no secret key", r.stderr)
        self.assertIn(f"`git reset --hard {base}`", r.stderr)
        self.assertEqual((self.tags(), self.made("mine")), ([], 3))

    def refuse(self, bare: Path, refs: str) -> None:
        """Origin's hook refuses the refs of the pattern, and only them."""
        hook = bare / "hooks" / "update"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(f"#!/bin/sh\ncase $1 in {refs}) echo 'not here' >&2; exit 1;; esac\n", encoding="utf-8",
                        newline="\n")
        hook.chmod(0o755)

    def test_an_origin_without_atomic_pushes_gets_the_branch_then_the_tag(self):
        bare = self.bare_origin()
        subprocess.run(["git", "-C", str(bare), "config", "receive.advertiseAtomic", "false"], check=True)
        self.signer()
        self.p.git("config", "push.followTags", "true")  # git would send a signed tag along with the branch

        def on_origin() -> dict:
            out = subprocess.run(["git", "-C", str(bare), "show-ref"], capture_output=True, text=True).stdout
            return {ref: held for held, ref in (line.split() for line in out.splitlines())}
        self.assertEqual(self.versions("make").returncode, 0)
        refs = {"refs/heads/main": self.head(), "refs/tags/v1": self.p.git("rev-parse", "v1")}
        self.assertEqual(on_origin(), refs)
        self.p.git("commit", "-q", "--allow-empty", "-m", "more")
        self.refuse(bare, "refs/heads/*")
        r = self.versions("make")
        self.assertIn("not here", r.stderr)
        self.assertIn("drop the version: `git tag -d v2", r.stderr)
        self.assertEqual(on_origin(), refs)  # true: nothing of it is there
        self.p.git("tag", "-d", "v2")
        self.refuse(bare, "refs/tags/*")
        r = self.versions("make")
        self.assertIn("not here", r.stderr)
        self.assertIn("`git push origin refs/tags/v2`", r.stderr)
        self.assertNotIn("reset --hard", r.stderr)  # the branch is on origin: nothing to drop
        self.assertEqual(on_origin(), {**refs, "refs/heads/main": self.head()})
        self.assertFalse([x for x in self.fired() if x.startswith("pub 2")])  # not published

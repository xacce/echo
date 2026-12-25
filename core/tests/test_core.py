"""Core: schema, builder, sets, runtime, points, settings, stores, local, client — through real projects."""
import importlib.util
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

from echo import build, schema, sets, testkit, units
from echo.errors import Busy, EchoError
from echo.host import remove_tree
from echo.testkit import TestCase


def tags(*names):
    """Tags of the tests adapter (`@tags` as tests-python reads it), as a decorator on a class or method."""
    return lambda item: item


def unit_dir(root: Path, data: dict, files: dict | None = None) -> Path:
    d = root / data["name"]
    d.mkdir(parents=True)
    (d / "unit.json").write_text(json.dumps({"description": f"{data['name']}.", "api": 1, **data}), encoding="utf-8")
    for rel, text in (files or {}).items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="")
    return d


class Tmp(TestCase):
    def setUp(self):
        self.tmp = self.temp_root()


class SchemaTests(Tmp):
    def test_a_unit_with_an_unknown_key_and_a_bad_name_is_refused_with_both(self):
        errs = schema.errors({"name": "Bad_Name", "api": 1, "description": "x", "colour": 1}, schema.load_spec("unit"))
        self.assertTrue(any("colour: unknown key" in e for e in errs), errs)
        self.assertTrue(any("does not match" in e for e in errs), errs)

    def test_only_local_may_override(self):
        with self.assertRaisesRegex(EchoError, "only local may use override"):
            units.check({"name": "tasks", "api": 1, "description": "x", "override": {}}, "t")

    def test_a_reserved_name_is_refused(self):
        with self.assertRaisesRegex(EchoError, "reserved"):
            units.check({"name": "check", "api": 1, "description": "x"}, "t")


class BuildTests(Tmp):
    def test_the_hash_ignores_line_ends_and_bom(self):
        a = unit_dir(self.tmp / "a", {"name": "x"}, {"src/m.py": "x = 1\r\ny = 2\r\n"})
        b = unit_dir(self.tmp / "b", {"name": "x"}, {"src/m.py": "﻿x = 1\ny = 2\n"})
        (b / "unit.json").write_bytes((a / "unit.json").read_bytes())
        self.assertEqual(build.recipe(units.read(a), set())[0], build.recipe(units.read(b), set())[0])

    def test_a_stray_directory_is_not_part_of_a_unit(self):
        d = unit_dir(self.tmp, {"name": "x"}, {"docs/readme.md": "x"})
        with self.assertRaisesRegex(EchoError, "not part of a unit"):
            build.shipped(units.read(d), set())

    def test_a_directory_left_with_only_bytecode_is_skipped(self):
        d = unit_dir(self.tmp, {"name": "x"}, {"src/m.py": "x = 1\n", "files/scripts/__pycache__/m.cpython-314.pyc": "",
                                               "files/old.pyc": ""})
        self.assertEqual([r for r, _ in build.shipped(units.read(d), set())], ["py/echo_ext/x/m.py", "unit.json"])

    def test_a_built_artifact_verifies_to_its_hash(self):
        d = unit_dir(self.tmp, {"name": "x"}, {"src/__init__.py": "", "src/m.py": "def f(api, argv):\n    return 0\n"})
        u = units.read(d)
        h, out = build.build(u, {"x": u}, set(), self.tmp / "store")
        self.assertEqual(build.verify(out), h)
        self.assertTrue((out / "py" / "echo_ext" / "x" / "m.py").is_file())

    def test_a_transient_windows_lock_delays_artifact_publication(self):
        u = units.read(unit_dir(self.tmp, {"name": "x"}))
        denied = PermissionError("access denied")
        denied.winerror = 5
        replace = build.os.replace

        def locked_once(src, dest):
            if publish.call_count == 1:
                raise denied
            replace(src, dest)

        with mock.patch.object(build.os, "replace", side_effect=locked_once) as publish:
            h, out = build.build(u, {"x": u}, set(), self.tmp / "store")
        self.assertEqual(build.verify(out), h)

    def test_a_persistent_windows_lock_fails_and_cleans_up_the_build(self):
        u = units.read(unit_dir(self.tmp, {"name": "x"}))
        denied = PermissionError("access denied")
        denied.winerror = 5
        with mock.patch.object(build.os, "replace", side_effect=denied) as publish, mock.patch.object(build.time, "sleep"):
            with self.assertRaises(PermissionError):
                build.build(u, {"x": u}, set(), self.tmp / "store")
        self.assertGreater(publish.call_count, 1)
        tmp, dest = publish.call_args.args
        self.assertFalse(tmp.exists())
        self.assertFalse(dest.exists())

    def _build_refused(self, times: int, meanwhile=None):
        """Build a unit while the rename into place is refused `times` times (Windows: something holds a file of the
        temp dir open for a moment); `meanwhile(src, dst)` runs at each refusal. Returns (build's result or the error
        it raised, the refusals raised, the waits)."""
        u = units.read(unit_dir(self.tmp, {"name": "x"}, {"src/m.py": "x = 1\n"}))
        real, refusals, waits = build.os.replace, [], []

        def replace(src, dst):
            if len(refusals) == times:
                return real(src, dst)
            if meanwhile:
                meanwhile(src, dst)
            refusals.append(PermissionError(13, "Access is denied"))
            raise refusals[-1]
        with mock.patch.object(build.os, "replace", replace), mock.patch("time.sleep", waits.append):
            try:
                got = build.build(u, {"x": u}, set(), self.tmp / "store")
            except PermissionError as e:
                got = e
        return got, refusals, waits

    def test_a_build_waits_out_a_short_hold_on_its_temp_dir(self):
        got, refusals, _ = self._build_refused(2)
        self.assertEqual(len(refusals), 2)
        h, out = got
        self.assertEqual(build.verify(out), h)
        self.assertEqual(list(out.parent.iterdir()), [out])

    def test_a_lasting_refusal_is_raised_after_about_a_second_and_leaves_nothing(self):
        got, refusals, waits = self._build_refused(1000)
        self.assertIs(got, refusals[-1])
        self.assertAlmostEqual(sum(waits), 1.0, delta=0.2)
        self.assertEqual(list((self.tmp / "store" / "bundles" / "x").iterdir()), [])

    def test_an_artifact_another_builder_put_in_place_is_taken_at_once(self):
        got, refusals, waits = self._build_refused(1000, lambda src, dst: shutil.copytree(src, dst))
        h, out = got
        self.assertEqual((len(refusals), waits), (1, []))
        self.assertEqual(build.verify(out), h)
        self.assertEqual(list(out.parent.iterdir()), [out])

    def test_imports_of_a_unit_not_required_or_not_exported_are_refused(self):
        lib = units.read(unit_dir(self.tmp, {"name": "lib", "exports": {"modules": ["pub"]}},
                                  {"src/pub.py": "", "src/priv.py": ""}))
        app = units.read(unit_dir(self.tmp, {"name": "app", "requires": {"lib": ">=1"}}, {
            "src/a.py": "from echo_ext.lib import pub\nfrom echo_ext.lib.priv import x\nimport echo.runtime\n"}))
        with self.assertRaises(EchoError) as e:
            build.check_imports(app, {"lib": lib})
        self.assertIn("priv: not exported by lib", str(e.exception))
        self.assertIn("echo.runtime: a unit imports only echo.api", str(e.exception))
        self.assertNotIn("pub", str(e.exception).replace("priv", ""))

    def test_a_handler_that_does_not_exist_is_a_build_error(self):
        d = unit_dir(self.tmp, {"name": "x", "commands": {"go": "m:missing"}}, {"src/m.py": "def other():\n    pass\n"})
        with self.assertRaisesRegex(EchoError, "no function missing"):
            build.check_handlers(units.read(d))


class SetTests(Tmp):
    def test_order_follows_requires_then_after_before_then_id(self):
        core = units.Unit(Path(), {"name": "core", "api": 1, "points": {"p": {"mode": "call", "description": "p"}}})
        a = units.Unit(Path(), {"name": "a", "api": 1, "requires": {"b": ">=1"},
                                "contrib": {"core:p": [{"id": "z", "run": "m:f"}, {"id": "y", "run": "m:f"}]}})
        b = units.Unit(Path(), {"name": "b", "api": 1,
                                "contrib": {"core:p": [{"id": "x", "run": "m:f", "after": ["a:y"]}]}})
        members = [core, b, a]
        # b comes before a (a requires b), but b:x must follow a:y; a:z, free, keeps a after b
        self.assertEqual([c for c, _, _ in sets.contributions(members, "core:p")], ["a:y", "b:x", "a:z"])

    def test_a_contract_too_old_for_a_dependent_is_refused(self):
        core = units.Unit(Path(), {"name": "core", "api": 1})
        a = units.Unit(Path(), {"name": "a", "api": 1, "requires": {"b": ">=3"}})
        b = units.Unit(Path(), {"name": "b", "api": 2})
        with self.assertRaisesRegex(EchoError, "a requires b >=3, the set has 2"):
            sets.check([core, b, a])

    def test_contributing_without_requiring_the_owner_is_refused(self):
        core = units.Unit(Path(), {"name": "core", "api": 1})
        a = units.Unit(Path(), {"name": "a", "api": 1, "points": {"p": {"mode": "call", "description": "p"}}})
        b = units.Unit(Path(), {"name": "b", "api": 1, "contrib": {"a:p": [{"id": "x", "run": "m:f"}]}})
        with self.assertRaisesRegex(EchoError, "b contributes to a:p without requiring a"):
            sets.check([core, a, b])

    def test_two_concurrent_writers_of_one_set_both_get_its_path(self):
        """Another writer puts the same set in place before our replace, which Windows refuses: both get its path."""
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier, Event, Lock, get_ident
        from unittest import mock
        from echo import stores
        doc = {"set": 1, "core": {"from": "tree:x", "api": 1, "hash": "0" * 64}, "units": {}}
        expected = self.tmp / "sets" / f"{sets.set_hash(doc)}.json"
        real = stores.os.replace
        together = Barrier(2, timeout=10)
        won = Event()
        lock, seen, order = Lock(), set(), []

        def replace(src, dst):
            who = get_ident()
            with lock:
                first = who not in seen
                if first:
                    seen.add(who)
                    order.append(who)
                    n = len(order) - 1
            if first:
                together.wait()  # both writers reach the replace before either has written the set
                if n == 0:
                    real(src, dst)
                    won.set()
                    return
            won.wait(10)
            raise PermissionError(13, "another writer put the set in place")
        with mock.patch.object(stores.os, "replace", replace), mock.patch.object(stores, "REPLACE_TRIES", 1):
            with ThreadPoolExecutor(max_workers=2) as pool:
                paths = list(pool.map(lambda _: sets.write(doc, self.tmp), range(2)))
        self.assertEqual(paths, [expected, expected])
        self.assertEqual(sets.read(expected), doc)
        self.assertEqual(list(expected.parent.iterdir()), [expected])  # no temp files left behind

    def test_an_invalid_set_document_is_refused_before_any_write(self):
        doc = {"set": 1, "core": {"from": "tree:x", "api": 1, "hash": "not-a-hash"}, "units": {}}
        with self.assertRaisesRegex(EchoError, "set document is not valid"):
            sets.write(doc, self.tmp)
        self.assertFalse((self.tmp / "sets").exists())


GREETER = {
    "name": "greeter",
    "exports": {"modules": ["lib"]},
    "points": {"names": {"mode": "data", "description": "names to greet", "schema": {"type": "string"}},
               "notes": {"mode": "data", "dir": "notes", "description": "note files"},
               "before-greet": {"mode": "veto", "collect": True, "description": "may stop a greeting"},
               "greeted": {"mode": "call", "description": "after a greeting"}},
    "contrib": {"greeter:names": [{"id": "world", "value": "world"}]},
    "commands": {"greet": "cli:greet", "count": "cli:count"},
    "settings": {"schema": {"type": "object", "properties": {"punct": {"type": "string", "default": "!"},
                                                            "lang": {"type": "string", "default": "en"}}},
                 "machine": ["lang"]},
    "data": {"log": {"scope": "clone", "format": 1}},
}
GREETER_CLI = '''import sys
from echo import api as echo_api


def greet(api, argv):
    names = [v for _, v in api.point("greeter:names").values()]
    try:
        api.point("greeter:before-greet").veto({"names": names})
    except echo_api.Refused as e:
        print("refused: " + "; ".join(f"{c}={r}" for c, r in e.reasons))
        return 2
    p = api.settings["punct"]
    print(" ".join(f"hello {n}{p}" for n in names) + " " + api.settings["lang"])
    for f, path in api.point("greeter:notes").files():
        print(f, path.read_text(encoding="utf-8").strip())
    store = api.store("log")
    with store.lock():
        store.append("log.txt", ",".join(names))
    api.point("greeter:greeted").call({"names": names})
    return 0


def count(api, argv):
    print(len(api.store("log").path.joinpath("log.txt").read_text().splitlines()))
'''


class ProjectTests(Tmp):
    def greeter(self, **local):
        g = unit_dir(self.tmp / "units", GREETER, {"src/__init__.py": "", "src/cli.py": GREETER_CLI,
                                                   "src/lib.py": "", "notes/a.md": "note a"})
        local.setdefault("requires", {"greeter": ">=1"})
        return self.project(units=[], extra=[g], local=local)

    def test_context_lists_core_and_its_points(self):
        p = self.project(units=[])
        r = p.run("context")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("core:check [veto]", r.stdout)

    def test_a_unit_command_runs_with_points_settings_and_a_store(self):
        p = self.greeter(contrib={"greeter:names": [{"id": "team", "value": "team"}]},
                         configure={"greeter": {"punct": "?"}})
        p.write("_echo/local/notes/b.md", "note b")
        r = p.run("greeter", "greet")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("hello world? hello team? en", r.stdout)
        self.assertIn("greeter:notes/a.md note a", r.stdout)
        self.assertIn("local:notes/b.md note b", r.stdout)
        p.run("greeter", "greet")
        self.assertEqual(p.run("greeter", "count").stdout.strip(), "2")
        self.assertTrue((Path(p.git("rev-parse", "--path-format=absolute", "--git-common-dir"))
                         / "echo/data/greeter/log/log.txt").is_file())

    def test_veto_collects_every_refusal_and_local_disables_one(self):
        checks = {"greeter:before-greet": [{"id": "no-world", "run": "checks:no_world"},
                                           {"id": "no-one", "run": "checks:no_one"}]}
        p = self.greeter(contrib=checks)
        p.write("_echo/local/src/checks.py",
                "from echo import api as e\n\ndef no_world(api, payload):\n    raise e.Refuse('not world')\n\n"
                "def no_one(api, payload):\n    raise e.Refuse('not anyone')\n")
        r = p.run("greeter", "greet")
        self.assertIn("refused: local:no-one=not anyone; local:no-world=not world", r.stdout)  # equal ones by id
        p.local({"requires": {"greeter": ">=1"}, "contrib": checks, "disable": ["local:no-one", "greeter:world"]})
        r = p.run("greeter", "greet")
        self.assertIn("refused: local:no-world=not world", r.stdout)
        self.assertNotIn("not anyone", r.stdout)

    def test_handlers_of_a_call_point_run_each_alone(self):
        p = self.greeter(contrib={"greeter:greeted": [{"id": "bad", "run": "obs:bad"},
                                                      {"id": "good", "run": "obs:good"},
                                                      {"id": "gone", "run": "obs:gone"}]})
        p.write("_echo/local/src/obs.py", "def bad(api, payload):\n    raise RuntimeError('broken')\n\n"
                                          "def good(api, payload):\n    return len(payload['names'])\n")
        point = p.api("greeter").point("greeter:greeted")
        handlers = point.handlers()
        self.assertEqual([cid for cid, _ in handlers], ["local:bad", "local:gone", "local:good"])
        with self.assertRaisesRegex(RuntimeError, "broken"):
            handlers[0][1]({"names": []})
        with self.assertRaises(AttributeError):  # loaded by handlers(): one that cannot load fails its own run
            handlers[1][1]({"names": []})
        self.assertEqual(handlers[2][1]({"names": ["a", "b"]}), 2)  # the others run on their own
        with self.assertRaisesRegex(EchoError, "is a data point"):
            p.api("greeter").point("greeter:names").handlers()

    def test_exit_during_import_fails_only_that_handler(self):
        p = self.greeter(contrib={"greeter:greeted": [
            {"id": "first", "run": "first:run"},
            {"id": "middle", "run": "middle:run"},
            {"id": "third", "run": "third:run"}]})
        for name in ("first", "third"):
            p.write(f"_echo/local/src/{name}.py", f"def run(api, payload):\n    return '{name}'\n")
        p.write("_echo/local/src/middle.py", "import sys\nsys.exit(17)\n")
        point = p.api("greeter").point("greeter:greeted")
        handlers = point.handlers()
        self.assertEqual(["local:first", "local:middle", "local:third"], [cid for cid, _ in handlers])
        self.assertEqual("first", handlers[0][1]({}))
        with self.assertRaisesRegex(EchoError, r"local:middle.*exit code 17"):
            handlers[1][1]({})
        self.assertEqual("third", handlers[2][1]({}))
        p.write("_echo/local/src/middle.py", "raise KeyboardInterrupt\n")
        with self.assertRaises(KeyboardInterrupt):
            point.handlers()

    def test_a_child_runs_on_another_set_when_given_one(self):
        p = self.greeter()
        p.write("_echo/local/src/where.py", "import os\n\ndef where(api, argv):\n"
                                           "    print(api.set.path, os.environ['ECHO_BUILD'])\n")
        p.local({"requires": {"greeter": ">=1"}, "commands": {"where": "where:where"}})
        other = p.tmp / "other-set.json"
        shutil.copyfile(p.set_path, other)  # another set's file: same units, another path
        api = p.api("local")
        for build, expect in ((None, p.set_path), (other, other)):
            r = api.run("local", "where", build=build, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.split(), [str(expect)] * 2)
        with self.assertRaisesRegex(EchoError, "no set"):
            api.env(p.tmp / "gone.json")
        doc = json.loads(other.read_text(encoding="utf-8"))
        doc["core"]["hash"] = "0" * 64
        other.write_text(json.dumps(doc), encoding="utf-8")
        with self.assertRaisesRegex(EchoError, "core 000000000000 is not installed"):
            api.command("local", "where", build=other)

    def test_a_child_runs_for_another_worktree_of_the_clone_only(self):
        p = self.greeter()
        p.write("_echo/local/src/where.py", "import os\nfrom pathlib import Path\n\ndef where(api, argv):\n"
                                           "    print(api.project.root, Path.cwd())\n")
        p.write("_echo/local/unit.json", json.dumps({"name": "local", "description": "x", "api": 1,
                                                     "requires": {"greeter": ">=1"},
                                                     "commands": {"where": "where:where"}}))
        p.git("add", "-A")
        p.git("commit", "-qm", "local")
        other = p.tmp / "other-tree"
        p.git("worktree", "add", "-q", "--detach", str(other))
        api = p.api("local")
        r = api.run("local", "where", root=other, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([Path(x).resolve() for x in r.stdout.split()], [other.resolve()] * 2)
        (other / "sub").mkdir()
        foreign = p.tmp / "foreign"
        foreign.mkdir()
        p.git("init", "-q", str(foreign))
        for bad in (other / "sub", foreign, p.tmp / "gone"):
            with self.assertRaisesRegex(EchoError, "is not a worktree of this clone"):
                api.command("local", "where", root=bad)

    def test_a_machine_may_set_only_declared_keys(self):
        p = self.greeter()
        (p.home / "settings.json").write_text(json.dumps({"greeter": {"lang": "ru"}}), encoding="utf-8")
        self.assertIn(" ru", p.run("greeter", "greet").stdout)
        (p.home / "settings.json").write_text(json.dumps({"greeter": {"punct": "."}}), encoding="utf-8")
        r = p.run("greeter", "greet")
        self.assertEqual(r.returncode, 1)
        self.assertIn("punct may not be set by a machine", r.stderr)

    def test_a_unit_acts_as_what_it_requires_only(self):
        p = self.greeter(configure={"greeter": {"punct": "?"}})
        local = p.api("local")
        greeter = local.of("greeter")
        self.assertEqual((greeter.unit.name, greeter.settings["punct"]), ("greeter", "?"))
        self.assertTrue(str(greeter.store("log").path).endswith(str(Path("echo/data/greeter/log"))))
        self.assertIs(local.of("local"), local)
        with self.assertRaisesRegex(Exception, "greeter does not require local"):
            p.api("greeter").of("local")

    def test_a_keyed_lock_is_its_own_and_a_bounded_wait_says_busy(self):
        store = self.greeter().api("greeter").store("log")
        with store.lock(key="a"):
            with store.lock(key="b", wait=0), store.lock(wait=0):
                pass  # other keys and the store's own lock are free
            with self.assertRaisesRegex(Busy, "store greeter:log: lock a is held"):
                with store.lock(key="a", wait=0):
                    pass
            with self.assertRaises(EchoError):  # Busy is an EchoError: one line when nobody catches it
                with store.lock(key="a", wait=0.1):
                    pass
        with store.lock(key="a", wait=0):
            pass  # released with the block
        self.assertTrue((store.path / ".locks" / "a.lock").is_file())
        with self.assertRaisesRegex(EchoError, "bad lock key"):
            with store.lock(key="../x"):
                pass

    def test_an_unknown_setting_is_an_error(self):
        p = self.greeter(configure={"greeter": {"colour": "red"}})
        r = p.run("greeter", "greet")
        self.assertIn("unknown colour", r.stderr)

    def test_an_override_of_a_file_is_stale_when_the_original_changes(self):
        p = self.greeter(override={"greeter:notes/a.md": {"file": "notes-a.md", "base": "0" * 64}})
        p.write("_echo/local/notes-a.md", "mine")
        r = p.run("greeter", "greet")
        self.assertIn("override of greeter:notes/a.md is stale", r.stderr)

    def test_a_store_opens_while_another_process_puts_its_stamp_in_place(self):
        from echo import stores
        store = stores.Store("greeter", "log", {"format": 1}, self.tmp / "log").open()
        real, refused = Path.read_text, []

        def read_text(path, *args, **kwargs):
            if path.name == stores.STAMP and len(refused) < 2:
                refused.append(path)
                raise PermissionError(13, "being replaced by another writer")
            return real(path, *args, **kwargs)
        with mock.patch.object(Path, "read_text", read_text):
            self.assertIs(store.open(), store)
        self.assertEqual(len(refused), 2)

        # A refusal that lasts is still an error, never taken for a new store.
        with mock.patch.object(Path, "read_text", side_effect=PermissionError(13, "denied")) as read, \
                mock.patch.object(stores.time, "sleep"):
            with self.assertRaises(PermissionError):
                store.open()
        self.assertEqual(read.call_count, stores.REPLACE_TRIES)
        self.assertEqual(stores.stamp(store.path), 1)

    def test_a_write_waits_for_a_reader_holding_the_file(self):
        """Windows refuses to replace a file a reader holds open: the write tries again instead of failing."""
        from unittest import mock
        from echo import stores
        store = self.greeter().api("greeter").store("log")
        real, refused = stores.os.replace, []

        def replace(src, dst):
            if len(refused) < 3:
                refused.append(dst)
                raise PermissionError(13, "held by a reader")
            real(src, dst)
        with mock.patch.object(stores.os, "replace", replace):
            store.write("a.json", "{}")
        self.assertEqual((len(refused), (store.path / "a.json").read_text()), (3, "{}"))
        self.assertEqual([p.name for p in store.path.iterdir() if p.name.startswith(".a.json")], [])

    def test_a_store_newer_than_the_unit_is_refused(self):
        p = self.greeter()
        common = Path(p.git("rev-parse", "--path-format=absolute", "--git-common-dir"))
        store = common / "echo/data/greeter/log"
        store.mkdir(parents=True)
        (store / ".format").write_text('{"format": 5}', encoding="utf-8")
        r = p.run("greeter", "greet")
        self.assertIn("store greeter:log is format 5, newer than this echo (1)", r.stderr)

    def test_a_missing_artifact_names_the_install_command(self):
        p = self.project(units=[])
        shutil.rmtree(p.home / "store" / "core")
        r = p.run("context")
        self.assertEqual(r.returncode, 3)
        self.assertIn("run echo-install attach", r.stderr)

    def test_a_unit_package_outside_the_set_is_not_importable(self):
        p = self.greeter()
        p.write("_echo/local/src/peek.py", "def run(api, argv):\n    import echo_ext.tasks\n")
        p.local({"requires": {"greeter": ">=1"}, "commands": {"peek": "peek:run"}})
        r = p.run("local", "peek")
        self.assertIn("No module named 'echo_ext.tasks'", r.stderr)

    def test_check_refuses_local_importing_what_it_does_not_require(self):
        p = self.greeter(requires={})
        p.write("_echo/local/src/x.py", "from echo_ext.greeter import lib\n")
        r = p.run("check")
        self.assertIn("not a unit this one requires", r.stderr)


@tags("cpu-low")
class ClientTests(TestCase):
    """The client's project: the current git worktree inside one, else the project its own file lies in."""

    WHERE = "def where(api, argv):\n    print(api.project.root)\n"

    def where(self, p, cwd: Path):
        return p.run("local", "where", cwd=cwd)

    def somewhere(self) -> Path:
        return self.temp_root()  # not inside any git worktree

    def where_project(self):
        p = self.project(units=[], local={"commands": {"where": "where:where"}})
        p.write("_echo/local/src/where.py", self.WHERE)
        p.git("add", "-A")
        p.git("commit", "-qm", "where")
        return p

    def load_client(self, p):
        spec = importlib.util.spec_from_file_location("echo_client_under_test", p.root / "_echo/client/echo.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_outside_a_worktree_the_client_takes_the_project_its_file_lies_in(self):
        p = self.where_project()
        r = self.where(p, self.somewhere())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(Path(r.stdout.strip()).resolve(), p.root.resolve())

    def test_inside_a_worktree_the_worktree_is_the_project(self):
        p = self.where_project()
        other = p.tmp / "other-tree"
        p.git("worktree", "add", "-q", "--detach", str(other))
        r = self.where(p, other)  # the first worktree's client, run inside the second one
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(Path(r.stdout.strip()).resolve(), other.resolve())
        r = subprocess.run([sys.executable, str(other / "_echo/client/echo.py"), "local", "where"],
                           cwd=self.somewhere(), env=p.env(), capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(Path(r.stdout.strip()).resolve(), other.resolve())

    def test_a_client_in_no_worktree_either_is_not_in_a_git_worktree(self):
        p = self.project(units=[])
        somewhere = self.somewhere()
        loose = somewhere / "echo.py"
        shutil.copyfile(p.root / "_echo/client/echo.py", loose)
        fake = somewhere / "fake"
        (fake / "_echo/client").mkdir(parents=True)
        shutil.copyfile(p.root / "_echo/client/echo.py", fake / "_echo/client/echo.py")
        for script in (loose, fake / "_echo/client/echo.py"):
            r = subprocess.run([sys.executable, str(script), "context"], cwd=somewhere, env=p.env(),
                               capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
            self.assertIn("echo: not in a git worktree", r.stderr)

    def test_missing_git_says_so(self):
        p = self.project(units=[])
        empty = self.temp_root()  # a PATH with no git in it
        r = p.run("context", cwd=empty, env={"PATH": str(empty)})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertEqual(r.stderr.strip(), "echo: git not found")

    def test_only_no_repository_falls_back_to_the_clients_own_project(self):
        p = self.where_project()
        client = self.load_client(p)
        root = p.root.resolve()
        not_repo = subprocess.CompletedProcess(["git"], 128, stdout="",
                                               stderr="fatal: not a git repository (or any of the parent directories): .git\n")

        def fake(*args):
            if args[:1] == ("-C",):
                return subprocess.CompletedProcess(args, 0, stdout=str(root) + "\n", stderr="")
            return not_repo

        with mock.patch.object(client, "git", side_effect=fake):
            self.assertEqual(client.toplevel().resolve(), root)

    def test_a_repository_error_fails_closed_instead_of_falling_back(self):
        p = self.where_project()
        client = self.load_client(p)
        dubious = subprocess.CompletedProcess(
            ["git"], 128, stdout="", stderr="fatal: detected dubious ownership in repository at '/other'\n")
        err = io.StringIO()
        with mock.patch.object(client, "git", return_value=dubious), mock.patch.object(sys, "stderr", err):
            with self.assertRaises(SystemExit) as e:
                client.toplevel()
        self.assertEqual(e.exception.code, 3)
        self.assertIn("dubious ownership", err.getvalue())

    def test_explicit_repository_errors_do_not_fall_back(self):
        p = self.where_project()
        sub = p.root / "sub"
        sub.mkdir()
        r = p.run("local", "where", cwd=sub, env={"GIT_DIR": ".git"})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("not a git repository: '.git'", r.stderr)
        broken = p.root / "broken"
        broken.mkdir()
        (broken / ".git").write_text("gitdir: /nonexistent/echo-git-dir\n", encoding="utf-8")
        r = p.run("local", "where", cwd=broken)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("not a git repository:", r.stderr)

    def test_inside_a_git_dir_or_bare_repository_takes_the_clients_own_project(self):
        p = self.where_project()
        bare = p.tmp / "bare.git"
        p.git("init", "--bare", "-q", str(bare))
        for cwd in (p.root / ".git", bare):
            with self.subTest(cwd=cwd.name):
                r = self.where(p, cwd)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(Path(r.stdout.strip()).resolve(), p.root.resolve())

    def test_an_explicit_git_override_without_a_worktree_does_not_fall_back(self):
        p = self.where_project()
        bare = p.tmp / "bare.git"
        p.git("init", "--bare", "-q", str(bare))
        r = p.run("local", "where", cwd=self.somewhere(), env={"GIT_DIR": str(bare)})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("not in a git worktree", r.stderr)

    def test_a_cyrillic_project_root_is_read_from_git_as_utf8(self):
        p = self.where_project()
        cyr = p.tmp / "тест"
        p.root.rename(cyr)
        p.root = cyr
        r = p.run("local", "where", cwd=self.somewhere(), env={"PYTHONUTF8": "0"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(Path(r.stdout.strip()).resolve(), cyr.resolve())


class ProjectTemplateTests(TestCase):
    """One project template per process and bundle combination, never committed, copied and committed per Project."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="echo-testkit-"))
        self.addCleanup(remove_tree, self.tmp)

    def fixture(self, name: str = "fixture") -> Path:
        d = self.tmp / f"{name}-{uuid.uuid4().hex[:8]}"
        (d / "src").mkdir(parents=True)
        (d / "unit.json").write_text(json.dumps({"name": name, "description": f"{name}.", "api": 1,
                                                  "commands": {"go": "m:go"}}), encoding="utf-8")
        (d / "src" / "m.py").write_text("def go(api, argv):\n    return 0\n"
                                        f"# {uuid.uuid4().hex}\n", encoding="utf-8")
        return d

    def test_a_mutated_project_does_not_leak_into_the_next_one_or_the_template(self):
        fixture = self.fixture()
        built, real = [], testkit._build_template

        def counted(*args, **kwargs):
            path = real(*args, **kwargs)
            built.append(path)
            return path

        with mock.patch.object(testkit, "_build_template", side_effect=counted):
            p1 = testkit.Project(units=[], extra=[fixture], local={"requires": {"fixture": ">=1"}},
                                 files={"a.txt": "one\n"})
            self.addCleanup(p1.close)
            self.assertEqual(len(built), 1)
            template = built[0]
            # mutate both the project and its store copy, and commit the change
            p1.write("leak.txt", "must not leak\n")
            p1.git("add", "-A")
            p1.git("commit", "-q", "-m", "leak")
            doc = json.loads(p1.set_path.read_text(encoding="utf-8"))
            h = doc["units"]["fixture"]["hash"]
            rel = Path("bundles") / "fixture" / h / "py" / "echo_ext" / "fixture" / "m.py"
            original = (template / "home" / "store" / rel).read_text(encoding="utf-8")
            (p1.home / "store" / rel).write_text("changed\n", encoding="utf-8")
            # the template stays as built: no commit, no leaking files, its store untouched
            head = subprocess.run(["git", "-C", str(template / "project"), "rev-parse", "--verify", "HEAD"],
                                  capture_output=True, text=True)
            self.assertNotEqual(head.returncode, 0)
            self.assertFalse((template / "project" / "leak.txt").exists())
            self.assertEqual((template / "home" / "store" / rel).read_text(encoding="utf-8"), original)
            # the next Project of the same combination starts from the untouched template
            p2 = testkit.Project(units=[], extra=[fixture], local={"requires": {"fixture": ">=1"}})
            self.addCleanup(p2.close)
            self.assertEqual(len(built), 1)  # it still uses the same template
            self.assertFalse((p2.root / "leak.txt").exists())
            self.assertEqual(p2.git("rev-list", "--count", "HEAD"), "1")
            self.assertEqual((p2.home / "store" / rel).read_text(encoding="utf-8"), original)
            self.assertTrue((p1.root / "leak.txt").is_file())  # the first project keeps its own mutation

    def test_two_bundle_combinations_get_two_templates(self):
        fixture, other = self.fixture(), self.fixture("other")
        built, real = [], testkit._build_template

        def counted(*args, **kwargs):
            path = real(*args, **kwargs)
            built.append(path)
            return path

        with mock.patch.object(testkit, "_build_template", side_effect=counted):
            p1 = testkit.Project(units=[], extra=[fixture], local={"requires": {"fixture": ">=1"}})
            self.addCleanup(p1.close)
            p2 = testkit.Project(units=[], extra=[fixture, other],
                                 local={"requires": {"fixture": ">=1", "other": ">=1"}})
            self.addCleanup(p2.close)
            self.assertEqual(len(built), 2)
            self.assertNotEqual(built[0], built[1])
            p3 = testkit.Project(units=[], extra=[fixture], local={"requires": {"fixture": ">=1"}})
            self.addCleanup(p3.close)
            self.assertEqual(len(built), 2)  # the first combination reuses its first template

    def test_an_explicit_under_store_is_used_not_a_cached_template(self):
        fixture = self.fixture()
        p = testkit.Project(units=[], extra=[fixture], local={"requires": {"fixture": ">=1"}})
        self.addCleanup(p.close)
        doc = json.loads(p.set_path.read_text(encoding="utf-8"))
        h = doc["units"]["fixture"]["hash"]
        artifact = p.home / "store" / "bundles" / "fixture" / h
        module = artifact / "py" / "echo_ext" / "fixture" / "m.py"
        self.assertTrue((artifact / "unit.json").is_file())
        module.chmod(0o666)
        module.unlink()  # leave the manifest, remove the artifact's module in the supplied private store
        consumer = testkit.Project(under=(doc, p.home / "store"))
        self.addCleanup(consumer.close)
        copied = consumer.home / "store" / "bundles" / "fixture" / h / "py" / "echo_ext" / "fixture" / "m.py"
        self.assertFalse(copied.exists(), "the explicit store's artifacts are copied, not a cached template's")
        self.assertNotEqual(consumer.run("fixture", "go").returncode, 0)

    def test_one_template_is_built_per_bundle_combination_and_copied_per_project(self):
        fixture = self.fixture()
        built = []
        real = testkit._build_template

        def counted(*args, **kwargs):
            path = real(*args, **kwargs)
            built.append(path)
            return path

        with mock.patch.object(testkit, "_build_template", side_effect=counted):
            p1 = testkit.Project(units=[], extra=[fixture], local={"requires": {"fixture": ">=1"}},
                                 files={"a.txt": "one\n"})
            self.addCleanup(p1.close)
            p2 = testkit.Project(units=[], extra=[fixture], local={"requires": {"fixture": ">=1"}})
            self.addCleanup(p2.close)
            self.assertEqual(len(built), 1, "the same bundle combination is built once")
            template = built[0]
            head = subprocess.run(["git", "-C", str(template / "project"), "rev-parse", "--verify", "HEAD"],
                                  capture_output=True, text=True)
            self.assertNotEqual(head.returncode, 0, "the template is not committed")
            # every project copies the template: its own folder, store and single init commit; nothing before it
            self.assertNotEqual(p1.root, p2.root)
            self.assertNotEqual(p1.home, p2.home)
            self.assertEqual((p1.git("rev-list", "--count", "HEAD"), p2.git("rev-list", "--count", "HEAD")), ("1", "1"))
            self.assertEqual((p1.git("log", "-1", "--format=%s"), p2.git("log", "-1", "--format=%s")), ("init", "init"))
            self.assertEqual((p1.git("status", "--porcelain"), p2.git("status", "--porcelain")), ("", ""))
            self.assertTrue((p1.root / "a.txt").is_file())
            self.assertFalse((p2.root / "a.txt").exists())  # the first project's files are not in the template
            self.assertFalse((template / "project" / "a.txt").exists())
            p1.write("edited.txt", "mine\n")
            self.assertFalse((p2.root / "edited.txt").exists())
            # the store is copied too: changing one project's artifact leaves the other and the template alone
            doc = json.loads(p1.set_path.read_text(encoding="utf-8"))
            h = doc["units"]["fixture"]["hash"]
            rel = Path("bundles") / "fixture" / h / "py" / "echo_ext" / "fixture" / "m.py"
            original = (p1.home / "store" / rel).read_text(encoding="utf-8")
            (p1.home / "store" / rel).write_text("changed\n", encoding="utf-8")
            self.assertEqual((p2.home / "store" / rel).read_text(encoding="utf-8"), original)
            self.assertEqual((template / "home" / "store" / rel).read_text(encoding="utf-8"), original)
            # another bundle combination is another template
            other = self.fixture()
            p3 = testkit.Project(units=[], extra=[other], local={"requires": {"fixture": ">=1"}})
            self.addCleanup(p3.close)
            self.assertEqual(len(built), 2)


class StandInTests(TestCase):
    def test_a_stand_in_script_gets_the_local_api_and_can_dispatch_in_process(self):
        p = self.project(units=[], local={"commands": {"stand": "stand:run"}})
        self.addCleanup(p.close)
        code = ("import contextlib, io, json\n"
                "print('API', 'api' in globals(), callable(getattr(api, 'dispatch', None)))\n"
                "out = io.StringIO()\n"
                "with contextlib.redirect_stdout(out):\n"
                "    code = api.dispatch(['context', '--json'])\n"
                "print('DISPATCH', code, bool(json.loads(out.getvalue())['set']))\n")
        testkit.stand_in(p, "probe", code)
        p.git("add", "-A")
        p.git("commit", "-q", "-m", "probe")
        r = p.run("local", "stand", "probe")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(r.stdout.splitlines(), ["API True True", "DISPATCH 0 True"])


class SyncTests(TestCase):
    def test_sync_writes_owned_files_and_fragments_and_refuses_a_changed_one(self):
        p = self.project(units=[], local={"contrib": {"core:sync": [{"id": "agent", "run": "agent:files"}]}})
        p.write("CLAUDE.md", "my own text\n")
        p.write("_echo/local/src/agent.py",
                "def files(api, payload):\n    return {'files': [{'path': '.claude/skills/x/SKILL.md', 'text': 'x'}],\n"
                "            'fragments': [{'path': 'CLAUDE.md', 'marker': 'echo', 'text': '@echo'},\n"
                "                          {'path': '.claude/settings.json', 'json': ['hooks', 'echo'], 'value': [1]}]}\n")
        r = p.run("sync")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((p.root / ".claude/skills/x/SKILL.md").read_text(), "x")
        self.assertIn("my own text", (p.root / "CLAUDE.md").read_text())
        self.assertIn("@echo", (p.root / "CLAUDE.md").read_text())
        self.assertEqual(json.loads((p.root / ".claude/settings.json").read_text()), {"hooks": {"echo": [1]}})
        self.assertNotIn(".claude/skills", p.git("status", "--porcelain"))
        self.assertEqual(p.run("sync").returncode, 0)
        (p.root / ".claude/skills/x/SKILL.md").write_text("changed")
        r = p.run("sync")
        self.assertIn("changed since echo wrote it", r.stderr)

    def test_sync_takes_a_file_that_holds_its_text_already(self):
        """A fresh worktree of a commit that tracks what sync writes: the file is echo's; another text is not."""
        p = self.project(units=[], local={"contrib": {"core:sync": [{"id": "agent", "run": "agent:files"}]}})
        p.write("_echo/local/src/agent.py",
                "def files(api, payload):\n    return {'files': [{'path': 'a.md', 'text': 'a\\n'},"
                " {'path': 'b.md', 'text': 'b\\n'}]}\n")
        (p.root / "a.md").write_bytes(b"a\r\n")  # checked out with CRLF
        p.write("b.md", "someone's\n")
        r = p.run("sync")
        self.assertIn("b.md: exists and is not echo's", r.stderr)
        self.assertNotIn("a.md", r.stderr)
        p.write("b.md", "b\n")
        self.assertEqual(p.run("sync").returncode, 0)

    def test_sync_takes_no_foreign_json_key_and_excludes_only_untracked_files(self):
        p = self.project(units=[], local={"contrib": {"core:sync": [{"id": "agent", "run": "agent:files"}]}},
                         files={"AGENTS.md": "team text\n"})
        p.write("_echo/local/src/agent.py",
                "def files(api, payload):\n    return {'fragments': [{'path': 'AGENTS.md', 'marker': 'echo', 'text': 'x'},\n"
                "        {'path': 'local.json', 'json': ['hooks', 'start'], 'value': [1]}]}\n")
        p.write("local.json", '{"hooks": {"start": ["mine"]}}')
        r = p.run("sync")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("local.json ([\"hooks\", \"start\"]): holds a value that is not echo's", r.stderr)
        p.write("local.json", '{"hooks": {}}')
        r = p.run("sync")
        self.assertEqual(r.returncode, 0, r.stderr)
        status = p.git("status", "--porcelain")
        self.assertIn("AGENTS.md", status)  # the team's file: its echo block shows
        self.assertNotIn("local.json", status)  # echo's fragment in an untracked file: excluded

    def test_agent_files_off_leaves_only_what_agents_or_an_older_core_wrote(self):
        """`by` in the registry says whose a record is; a record of an older core has none."""
        contrib = {"core:sync": [{"id": "own", "run": "own:files"}]}
        p = self.project(units=[], local={"contrib": contrib, "configure": {"core": {"agent_files": False}}})
        code = "def files(api, payload):\n    return {'files': [{'path': n, 'text': 'x'} for n in %r]}\n"
        p.write("_echo/local/src/own.py", code % (["a.txt", "b.txt", "c.txt"],))
        self.assertEqual(p.run("sync").returncode, 0)
        reg = p.root / ".git" / "echo" / "sync.json"
        doc = json.loads(reg.read_text(encoding="utf-8"))
        self.assertEqual(doc["a.txt"]["by"], "local:own")
        doc["a.txt"]["by"] = "agents:agent-files"
        del doc["b.txt"]["by"]
        reg.write_text(json.dumps(doc), encoding="utf-8")
        p.write("_echo/local/src/own.py", code % ([],))
        r = p.run("sync")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("left as they are: a.txt, b.txt", r.stdout)
        self.assertEqual([(p.root / n).exists() for n in ("a.txt", "b.txt", "c.txt")], [True, True, False])
        self.assertEqual(sorted(json.loads(reg.read_text(encoding="utf-8"))), ["a.txt", "b.txt"])


class GitHookTests(TestCase):
    def test_git_hook_runs_nothing_in_a_project_that_turned_git_hooks_off(self):
        """The hooks folder is the clone's: the dispatcher another worktree installed calls this project's client."""
        for configure, code in (({}, 1), ({"core": {"git_hooks": False}}, 0)):
            with self.subTest(configure=configure):
                p = self.project(units=[], local={
                    "contrib": {"core:git-pre-commit": [{"id": "no", "run": "no:veto"}]}, "configure": configure})
                p.write("_echo/local/src/no.py", "def veto(api, payload):\n    raise api.Refuse('not today')\n")
                r = p.run("git-hook", "pre-commit")
                self.assertEqual((r.returncode != 0, "not today" in r.stdout + r.stderr), (bool(code), bool(code)),
                                 r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()

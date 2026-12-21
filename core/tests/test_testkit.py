"""echo.testkit: environ sets and unsets only the named environment variables and restores only those."""
import os
import subprocess
import sys
import unittest

from echo.testkit import environ

GIT_PROBE = r'''import os
import subprocess
import sys
from echo.testkit import environ


def git():
    return subprocess.run(["git", "config", "--get", "echo.testkit"], capture_output=True, text=True)


def expect_empty():
    r = git()
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "", repr(r.stdout)


def expect_missing():
    r = git()
    assert r.returncode != 0, (r.returncode, r.stdout)
    assert "GIT_CONFIG_VALUE_0" in r.stderr, r.stderr


def expect_value(value):
    r = git()
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == value, repr(r.stdout)


mode = sys.argv[1]
if mode == "empty":
    assert os.environ.get("GIT_CONFIG_VALUE_0") == ""
    expect_empty()
else:
    assert "GIT_CONFIG_VALUE_0" not in os.environ
    expect_missing()
with environ({"ECHO_TESTKIT_ENV_UNRELATED": "changed"}):
    pass
if mode == "empty":
    assert os.environ["GIT_CONFIG_VALUE_0"] == ""
    expect_empty()
    with environ({"GIT_CONFIG_VALUE_0": None}):
        assert "GIT_CONFIG_VALUE_0" not in os.environ
        expect_missing()
    assert os.environ["GIT_CONFIG_VALUE_0"] == ""
    expect_empty()
    with environ({"GIT_CONFIG_VALUE_0": "temporary"}):
        expect_value("temporary")
        with environ({"GIT_CONFIG_VALUE_0": ""}):
            assert os.environ["GIT_CONFIG_VALUE_0"] == ""
            expect_empty()
        with environ({"GIT_CONFIG_VALUE_0": None}):
            expect_missing()
        expect_value("temporary")
    assert os.environ["GIT_CONFIG_VALUE_0"] == ""
    expect_empty()
else:
    assert "GIT_CONFIG_VALUE_0" not in os.environ
    expect_missing()
    with environ({"GIT_CONFIG_VALUE_0": ""}):
        assert os.environ["GIT_CONFIG_VALUE_0"] == ""
        expect_empty()
        with environ({"GIT_CONFIG_VALUE_0": None}):
            assert "GIT_CONFIG_VALUE_0" not in os.environ
            expect_missing()
        assert os.environ["GIT_CONFIG_VALUE_0"] == ""
        expect_empty()
    assert "GIT_CONFIG_VALUE_0" not in os.environ
    expect_missing()
'''


class EnvironTests(unittest.TestCase):
    def test_environ_sets_unsets_and_restores_only_named_keys(self):
        keys = ("ECHO_TESTKIT_ENV_PREVIOUS", "ECHO_TESTKIT_ENV_UNSET", "ECHO_TESTKIT_ENV_MISSING",
                "ECHO_TESTKIT_ENV_OUTSIDE", "ECHO_TESTKIT_ENV_NEW")
        saved = {k: os.environ.get(k) for k in keys}

        def restore():
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.addCleanup(restore)
        for k in keys:
            os.environ.pop(k, None)
        os.environ["ECHO_TESTKIT_ENV_PREVIOUS"] = "before"
        os.environ["ECHO_TESTKIT_ENV_UNSET"] = "present"
        os.environ["ECHO_TESTKIT_ENV_OUTSIDE"] = "outside"
        with environ({"ECHO_TESTKIT_ENV_PREVIOUS": "new", "ECHO_TESTKIT_ENV_UNSET": None,
                      "ECHO_TESTKIT_ENV_MISSING": "set"}):
            self.assertEqual(os.environ["ECHO_TESTKIT_ENV_PREVIOUS"], "new")
            self.assertNotIn("ECHO_TESTKIT_ENV_UNSET", os.environ)
            self.assertEqual(os.environ["ECHO_TESTKIT_ENV_MISSING"], "set")
            os.environ["ECHO_TESTKIT_ENV_OUTSIDE"] = "changed inside"  # an unnamed key: not restored
            os.environ["ECHO_TESTKIT_ENV_NEW"] = "inside"
        self.assertEqual(os.environ["ECHO_TESTKIT_ENV_PREVIOUS"], "before")
        self.assertEqual(os.environ["ECHO_TESTKIT_ENV_UNSET"], "present")
        self.assertNotIn("ECHO_TESTKIT_ENV_MISSING", os.environ)
        self.assertEqual(os.environ["ECHO_TESTKIT_ENV_OUTSIDE"], "changed inside")
        self.assertEqual(os.environ["ECHO_TESTKIT_ENV_NEW"], "inside")
        with self.assertRaisesRegex(RuntimeError, "boom"):
            with environ({"ECHO_TESTKIT_ENV_PREVIOUS": "during error"}):
                raise RuntimeError("boom")
        self.assertEqual(os.environ["ECHO_TESTKIT_ENV_PREVIOUS"], "before")

    def test_environ_restores_an_empty_valued_variable_and_later_git_still_works(self):
        base = {k: v for k, v in os.environ.items() if not k.startswith("GIT_CONFIG_")}
        for mode in ("empty", "missing"):
            env = {**base, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "echo.testkit"}
            if mode == "empty":
                env["GIT_CONFIG_VALUE_0"] = ""
            with self.subTest(mode=mode):
                r = subprocess.run([sys.executable, "-c", GIT_PROBE, mode], env=env, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_nested_environ_restores_in_order(self):
        key = "ECHO_TESTKIT_ENV_NESTED"
        saved = os.environ.get(key)

        def restore():
            if saved is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = saved
        self.addCleanup(restore)
        os.environ[key] = "base"
        with environ({key: "outer"}):
            self.assertEqual(os.environ[key], "outer")
            with environ({key: "inner"}):
                self.assertEqual(os.environ[key], "inner")
            self.assertEqual(os.environ[key], "outer")
        self.assertEqual(os.environ[key], "base")
        os.environ.pop(key, None)
        with environ({key: "outer"}):
            with environ({key: "inner"}):
                self.assertEqual(os.environ[key], "inner")
            self.assertEqual(os.environ[key], "outer")
        self.assertNotIn(key, os.environ)

"""echo.testkit: environ sets and unsets only the named environment variables and restores only those."""
import os
import subprocess
import unittest

from echo.testkit import environ


class EnvironTests(unittest.TestCase):
    def test_environ_sets_unsets_and_restores_only_named_keys(self):
        keys = ("ECHO_TESTKIT_ENV_PREVIOUS", "ECHO_TESTKIT_ENV_MISSING", "ECHO_TESTKIT_ENV_EMPTY",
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
        os.environ["ECHO_TESTKIT_ENV_EMPTY"] = ""
        os.environ["ECHO_TESTKIT_ENV_OUTSIDE"] = "outside"
        with environ({"ECHO_TESTKIT_ENV_PREVIOUS": "new", "ECHO_TESTKIT_ENV_MISSING": "set",
                      "ECHO_TESTKIT_ENV_EMPTY": None}):
            self.assertEqual(os.environ["ECHO_TESTKIT_ENV_PREVIOUS"], "new")
            self.assertEqual(os.environ["ECHO_TESTKIT_ENV_MISSING"], "set")
            self.assertNotIn("ECHO_TESTKIT_ENV_EMPTY", os.environ)
            os.environ["ECHO_TESTKIT_ENV_OUTSIDE"] = "changed inside"  # an unnamed key: not restored
            os.environ["ECHO_TESTKIT_ENV_NEW"] = "inside"
        self.assertEqual(os.environ["ECHO_TESTKIT_ENV_PREVIOUS"], "before")
        self.assertNotIn("ECHO_TESTKIT_ENV_MISSING", os.environ)
        self.assertEqual(os.environ["ECHO_TESTKIT_ENV_EMPTY"], "")
        self.assertEqual(os.environ["ECHO_TESTKIT_ENV_OUTSIDE"], "changed inside")
        self.assertEqual(os.environ["ECHO_TESTKIT_ENV_NEW"], "inside")
        with self.assertRaisesRegex(RuntimeError, "boom"):
            with environ({"ECHO_TESTKIT_ENV_PREVIOUS": "during error"}):
                raise RuntimeError("boom")
        self.assertEqual(os.environ["ECHO_TESTKIT_ENV_PREVIOUS"], "before")

    def test_environ_restores_an_empty_valued_variable_and_later_git_still_works(self):
        keys = ("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0")
        saved = {k: os.environ.get(k) for k in keys}

        def restore():
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.addCleanup(restore)
        os.environ["GIT_CONFIG_COUNT"] = "1"
        os.environ["GIT_CONFIG_KEY_0"] = "echo.testkit"
        os.environ["GIT_CONFIG_VALUE_0"] = ""
        with environ({"GIT_CONFIG_VALUE_0": "temporary"}):
            self.assertEqual(os.environ["GIT_CONFIG_VALUE_0"], "temporary")
        self.assertIn("GIT_CONFIG_VALUE_0", os.environ)
        self.assertEqual(os.environ["GIT_CONFIG_VALUE_0"], "")
        r = subprocess.run(["git", "config", "--list"], env=os.environ, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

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

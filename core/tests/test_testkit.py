"""echo.testkit: environ sets and unsets only the named environment variables and restores only those."""
import os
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

"""rust-limits: lines in src/ per crate."""
from echo.testkit import TestCase


class RustLimitsTests(TestCase):
    def test_crates(self):
        p = self.project(units=["rust-limits"], local={
            "requires": {"rust-limits": ">=1"}, "configure": {"rust-limits": {"max_lines": 7}}})
        for path, text in {"Cargo.toml": "[workspace]\n", "crates/a/Cargo.toml": "[package]\nname = 'a'\n",
                           "crates/a/src/lib.rs": "x\n" * 4, "crates/a/src/m/x.rs": "x\n" * 4,
                           "crates/a/tests/t.rs": "x\n" * 100}.items():
            p.write(path, text)
        p.git("add", "-A")
        r = p.run("check", "rust-limits")
        self.assertEqual(r.returncode, 2)
        self.assertIn("crate crates/a: 8 lines in src/, limit 7\n", r.stderr)
        r = p.run("git-hook", "pre-commit")
        self.assertIn("rust-limits:max-crate-lines-commit: crate crates/a", r.stderr)

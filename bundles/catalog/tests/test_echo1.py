"""catalog's core:import: the project's own areas, tags, knowledge, skills and bindings into the local unit, the
records, hits and keys into its stores; what echo 1's bundles installed stays behind."""
import hashlib
import json

from echo.testkit import TestCase


class Echo1Test(TestCase):
    def test_the_projects_own_catalog_is_carried_and_the_bundles_is_not(self):
        p = self.project(units=["catalog"], local={"requires": {"catalog": ">=1"}})
        hint = {"id": "h1", "kind": "hint", "areas": ["billing"], "tags": [], "text": "use cents", "name": None,
                "sha": "abc", "uncommitted": False, "created": "2026-12-01T00:00:00+00:00", "status": "open",
                "resolution": None}
        keys = {"hash": "h", "keys": ["money"]}
        v1 = p.echo1({
            "areas/billing.json": '{"description": "Payments and invoices."}',
            "areas/vendor.json": '{"description": "A bundle area."}',
            "areas.txt": "legacy Old single file area.\n!gone\n",
            "tags/hotfix.json": '{"description": "An urgent fix."}',
            "knowledge/billing/hotfix.md": "billing\n\n## hotfix\n[local] Amounts are cents.\n",
            "knowledge/vendor.md": "vendor\nThe bundle's text.\n",
            "skills/ledger/SKILL.md": "---\nname: ledger\n---\nbody\n",
            "bindings/ledger~billing~_any.txt": "ledger billing *",
            "bindings/vendor~vendor~_any.txt": "vendor vendor *",
            "hints/h1.json": json.dumps(hint),
            "hits/main.jsonl": '{"time": "t", "areas": ["billing"]}\n',
            "hits.jsonl": '{"time": "t0"}\n',
            "search/billing/code.json": json.dumps(keys),
            "search/keys.json": json.dumps({"*\tcode": {"hash": "x", "keys": ["any"]}}),
            "history/1.json": "{}",
            "migrate-ignore.txt": "docs/**/CLAUDE.md\n",
        }, installed={"area:vendor": "", "skill:vendor vendor *": "",
                      "file:knowledge/vendor.md": hashlib.sha256(b"vendor\nThe bundle's text.\n").hexdigest()[:16]})
        r = p.run("import", str(v1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        local = p.root / "_echo" / "local"
        self.assertEqual(json.loads((local / "areas" / "billing.json").read_text(encoding="utf-8")),
                         {"description": "Payments and invoices."})
        self.assertTrue((local / "areas" / "legacy.json").is_file())
        self.assertFalse((local / "areas" / "vendor.json").exists())
        self.assertTrue((local / "tags" / "hotfix.json").is_file())
        self.assertEqual((local / "knowledge" / "billing" / "hotfix.md").read_text(encoding="utf-8"),
                         "billing\n\n## hotfix\nAmounts are cents.\n")
        self.assertFalse((local / "knowledge" / "vendor.md").exists())
        self.assertTrue((local / "catalog-skills" / "ledger" / "SKILL.md").is_file())
        doc = p.local_doc()
        self.assertEqual([c["value"] for c in doc["contrib"]["catalog:bindings"]],
                         [{"skill": "ledger", "area": "billing", "tag": "*"}])
        self.assertEqual(doc["configure"]["catalog"], {"nested_ignore": ["docs/**/CLAUDE.md"]})
        data = p.root / "_echo" / "data" / "catalog"
        self.assertEqual(json.loads((data / "records" / "h1.json").read_text(encoding="utf-8"))["text"], "use cents")
        self.assertEqual(sorted(x.name for x in (data / "hits").glob("*.jsonl")), ["hits.jsonl", "main.jsonl"])
        self.assertEqual(json.loads((data / "keys" / "billing" / "code.json").read_text(encoding="utf-8")), keys)
        self.assertEqual(json.loads((data / "keys" / "_all" / "code.json").read_text(encoding="utf-8"))["keys"],
                         ["any"])
        self.assertIn("1 events of echo 1's history not carried", r.stdout)
        self.assertNotIn("not carried: areas", r.stdout)
        self.assertNotIn("not carried: knowledge", r.stdout)
        r = p.run("catalog", "prompt", "--area", "billing", "--tag", "hotfix")
        self.assertIn("Amounts are cents.", r.stdout, r.stderr)

    def test_an_area_echo_1_removed_that_a_unit_gives_is_disabled(self):
        p = self.project(units=["catalog", "tasks"], local={"requires": {"catalog": ">=1", "tasks": ">=1"}})
        v1 = p.echo1({"areas/tasks.json": '{"removed": true}'})
        r = p.run("import", str(v1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(p.local_doc()["disable"], ["tasks:areas/tasks.json"])

    def test_an_unknown_shape_refuses_the_import(self):
        p = self.project(units=["catalog"], local={"requires": {"catalog": ">=1"}})
        v1 = p.echo1({"areas/odd.json": '{"text": "?"}'})
        r = p.run("import", str(v1))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("areas", r.stderr + r.stdout)
        self.assertFalse((p.root / "_echo" / "local" / "areas").exists())

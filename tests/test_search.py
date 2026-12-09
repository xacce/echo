import json
import unittest
from pathlib import Path

from catalog_lib import changes, search
from catalog_lib.stats import stats
from echo_lib.errors import EchoError
from echo_lib.project import Project
from tests.helpers import copy_of, make_repo, tags, template_of


def keys_for(proj, mapping: dict) -> None:
    """Fresh keys for the given (area, tag) sections, as `keys` would write them."""
    texts = {(a, t): text for a, t, text in search.sections(proj)}
    data = {search.section_id(a, t): {"hash": search.text_hash(texts[(a, t)]), "keys": k} for (a, t), k in mapping.items()}
    search.keys_path(proj).parent.mkdir(parents=True, exist_ok=True)
    search.keys_path(proj).write_text(json.dumps(data), encoding="utf-8")


class SearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.template = template_of(cls, lambda case: make_repo(case, tags=["code", "release"]))
        proj = Project(cls.template)
        for name, desc in (("billing", "Billing."), ("server", "Server."), ("server.net", "Networking.")):
            changes.area_add(proj, name, desc)
        changes.set_text(proj, "billing", "code", "amounts = int cents, type Money; !float for money")
        changes.set_text(proj, "server", "release", "ship from release branch only; tag vX.Y.Z")
        changes.set_text(proj, "server.net", "code", "relay sockets; one socket per client")
        changes.set_text(proj, "*", "code", "stdlib only; mention money in passing")

    def setUp(self):
        self.root = copy_of(self, self.template)
        self.proj = Project(self.root)

    @tags("fast")
    def test_keys_find_a_text_without_the_word(self):
        keys_for(self.proj, {("server", "release"): ["deploy", "release", "ship"]})
        out = search.search(self.proj, ["deploys"], count=False)
        self.assertIn("# area: server", out)
        self.assertIn("ship from release branch", out)
        self.assertNotIn("billing", out)

    @tags("fast")
    def test_text_only_matches_are_cut_when_a_key_matches(self):
        keys_for(self.proj, {("billing", "code"): ["money", "cents"]})
        out = search.search(self.proj, ["money"], count=False)
        self.assertIn("int cents", out)
        self.assertNotIn("stdlib only", out)  # the word is only in its text

    @tags("fast")
    def test_weak_text_matches_when_nothing_better(self):
        out = search.search(self.proj, ["sockets"], count=False)
        self.assertIn("weak", out)
        self.assertIn("relay sockets", out)

    @tags("fast")
    def test_names_match_and_two_words_must_both_match(self):
        self.assertIn("relay sockets", search.search(self.proj, ["net"], count=False))
        self.assertIn("relay sockets", search.search(self.proj, ["server", "client"], count=False))
        self.assertIn("nothing found", search.search(self.proj, ["server", "money"], count=False))

    @tags("fast")
    def test_stale_keys_still_match_by_name_and_text(self):
        keys_for(self.proj, {("server", "release"): ["deploy"]})
        changes.set_text(self.proj, "server", "release", "ship on fridays")
        self.assertEqual([s[:2] for s in search.stale(self.proj)],
                         [("*", "code"), ("billing", "code"), ("server", "release"), ("server.net", "code")])
        self.assertIn("nothing found", search.search(self.proj, ["deploy"], count=False))
        self.assertIn("fridays", search.search(self.proj, ["release"], count=False))

    @tags("fast")
    def test_nothing_found_lists_root_areas(self):
        out = search.search(self.proj, ["kubernetes"], count=False)
        self.assertIn('nothing found for "kubernetes"', out)
        self.assertIn("- `server`: Server.", out)
        self.assertNotIn("server.net", out)

    @tags("fast")
    def test_three_words_refused(self):
        with self.assertRaises(EchoError):
            search.search(self.proj, ["a", "b", "c"], count=False)

    @tags("medium")
    def test_many_matches_are_listed_not_printed(self):
        changes.area_add(self.proj, "cache", "Cache.")
        for i in range(8):
            changes.area_add(self.proj, f"cache.m{i}", f"Module {i}.")
            changes.set_text(self.proj, f"cache.m{i}", "code", f"layer {i}")
        out = search.search(self.proj, ["cache"], count=False)
        self.assertEqual(out.count("## tag: code"), search.FULL)
        self.assertIn("more:\n- cache.m", out)

    @tags("fast")
    def test_a_key_in_most_sections_does_not_count(self):
        keys_for(self.proj, {("billing", "code"): ["money", "common"], ("server", "release"): ["common"],
                             ("server.net", "code"): ["common"], ("*", "code"): ["common"]})
        self.assertIn("nothing found", search.search(self.proj, ["common"], count=False))

    @tags("fast")
    def test_stats(self):
        keys_for(self.proj, {("billing", "code"): ["money"]})
        search.search(self.proj, ["money"])
        search.search(self.proj, ["kubernetes"])
        search.search(self.proj, ["kubernetes"])
        q = stats(self.proj)["searches"]
        self.assertEqual(q["calls"], 3)
        self.assertEqual(q["nothing"], [("kubernetes", 2)])
        self.assertIn({"area": "server.net", "tag": "code"}, q["never"])
        self.assertNotIn({"area": "billing", "tag": "code"}, q["never"])
        self.assertEqual(q["stale_keys"], 3)


class KeysTests(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(self, areas=["billing"], tags=["code"])
        self.proj = Project(self.root)
        changes.set_text(self.proj, "billing", None, "Payments.")
        changes.set_text(self.proj, "billing", "code", "int cents")
        self.calls = []

    def batch(self, answers):
        def run(jobs, parallel):
            self.calls.append(jobs)
            out = []
            for j in jobs:
                code, text = answers(j)
                Path(j["log"]).write_text(text, encoding="utf-8")
                self.assertNotEqual(Path(j["cwd"]), self.root)  # the agent never sees the repo
                out.append({"id": j["id"], "code": code})
            return out
        return run

    @tags("fast")
    def test_makes_keys_for_stale_sections_only(self):
        ok = self.batch(lambda j: (0, "chat\n<<<KEYS\nMoney\n- cents\nthree word key\nmoney\nKEYS>>>\n"))
        self.assertEqual(search.make_keys(self.proj, batch=ok), {"made": 2, "failed": 0, "stale": 0})
        data = search.load_keys(self.proj)
        self.assertTrue((self.proj.echo_dir / "search" / "billing" / "code.json").exists())
        self.assertEqual(data["billing\tcode"]["keys"], ["money", "cents"])
        self.assertEqual(search.make_keys(self.proj, batch=ok)["made"], 0)
        changes.set_text(self.proj, "billing", "code", "int cents only")
        self.assertEqual(search.make_keys(self.proj, batch=ok)["made"], 1)
        self.assertEqual(search.make_keys(self.proj, everything=True, batch=ok)["made"], 2)

    @tags("fast")
    def test_failed_jobs_leave_the_section_stale(self):
        bad = self.batch(lambda j: (0, "no markers") if "code" in j["message"].split("\n")[1] else (1, "<<<KEYS\nx\nKEYS>>>"))
        self.assertEqual(search.make_keys(self.proj, batch=bad), {"made": 0, "failed": 2, "stale": 2})

    @tags("fast")
    def test_removed_sections_lose_their_keys(self):
        ok = self.batch(lambda j: (0, "<<<KEYS\nmoney\nKEYS>>>"))
        search.make_keys(self.proj, batch=ok)
        changes.unset_text(self.proj, "billing", "code")
        search.make_keys(self.proj, batch=ok)
        self.assertEqual(list(search.load_keys(self.proj)), ["billing\t"])
        self.assertFalse((self.proj.echo_dir / "search" / "billing" / "code.json").exists())


if __name__ == "__main__":
    unittest.main()

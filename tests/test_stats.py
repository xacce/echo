import json
import unittest

from catalog_lib.base import prompt
from echo_lib.errors import EchoError
from echo_lib.project import Project
from catalog_lib.stats import hit_lines, stats
from tests.helpers import make_repo, tags, write_md


class StatsTests(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(self, areas=["server", "client"], tags=["tests", "dots", "perf"])
        self.proj = Project(self.root)
        write_md(self.root, "server.md", "server\nRelay.\n## tests\nT\n## dots\nD\n")
        write_md(self.root, "client.md", "client\n## tests\nC\n")

    def hits(self):
        return [json.loads(l) for l in hit_lines(self.proj)]

    @tags("fast")
    def test_prompt_logs_served_and_missing(self):
        prompt(self.proj, ["server", "client"], ["tests", "perf"])
        [h] = self.hits()
        self.assertEqual(len(h["sha"]), 40)
        self.assertEqual(h["served"], [["server", None], ["server", "tests"], ["client", "tests"]])
        self.assertEqual(h["missing"], [["server", "perf"], ["client", "perf"]])

    @tags("fast")
    def test_prompt_without_count_logs_nothing(self):
        prompt(self.proj, ["server"], ["tests"], count=False)
        self.assertEqual(hit_lines(self.proj), [])

    @tags("fast")
    def test_failed_prompt_logs_nothing(self):
        with self.assertRaises(EchoError):
            prompt(self.proj, ["nope"], [])
        self.assertEqual(hit_lines(self.proj), [])

    @tags("fast")
    def test_stats_counts_sorted_ascending(self):
        prompt(self.proj, ["server"], ["tests"])
        prompt(self.proj, ["server"], ["tests"])
        prompt(self.proj, ["client"], ["tests", "perf"])
        s = stats(self.proj)
        self.assertEqual(s["sections"], [
            {"area": "server", "tag": "dots", "hits": 0},
            {"area": "client", "tag": "tests", "hits": 1},
            {"area": "server", "tag": None, "hits": 2},
            {"area": "server", "tag": "tests", "hits": 2},
        ])
        self.assertEqual(s["missing"], [{"area": "client", "tag": "perf", "hits": 1}])
        self.assertEqual(s["calls"], 3)

    @tags("medium")
    def test_stats_ignores_removed_sections(self):
        prompt(self.proj, ["server"], ["dots"])
        write_md(self.root, "server.md", "server\nRelay.\n## tests\nT\n")
        s = stats(self.proj)
        self.assertNotIn("dots", [x["tag"] for x in s["sections"]])

    @tags("fast")
    def test_stats_without_hits(self):
        s = stats(self.proj)
        self.assertEqual(s["calls"], 0)
        self.assertTrue(all(x["hits"] == 0 for x in s["sections"]))


if __name__ == "__main__":
    unittest.main()

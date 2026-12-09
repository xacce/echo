import json
import unittest

from echo_lib import history
from echo_lib.errors import EchoError
from echo_lib.gitinfo import head_sha
from echo_lib.project import Project
from catalog_lib.records import add_hint, add_request, list_records, resolve
from tests.helpers import make_repo, tags


def events(proj):
    return history.events(proj)


class RecordTests(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(self, areas=["server"], tags=["tests"])
        self.proj = Project(self.root)

    @tags("fast")
    def test_hint_has_sha_and_history(self):
        text = "Тесты сервера медленные, any language ok " * 50
        r = add_hint(self.proj, ["server"], ["tests"], text)
        self.assertEqual(r["sha"], head_sha(self.root))
        self.assertEqual((r["status"], r["kind"], r["text"]), ("open", "hint", text))
        stored = json.loads((self.proj.hints_dir / f"{r['id']}.json").read_text(encoding="utf-8"))
        self.assertEqual(stored, r)
        ev = events(self.proj)[-1]
        self.assertEqual((ev["event"], ev["id"], ev["sha"]), ("created", r["id"], r["sha"]))

    @tags("fast")
    def test_hint_records_uncommitted_files(self):
        (self.root / "README").write_text("changed\n", encoding="utf-8")
        (self.root / "new dir").mkdir()
        (self.root / "new dir" / "a.cs").write_text("x\n", encoding="utf-8")
        r = add_hint(self.proj, ["server"], [], "x")
        self.assertEqual(r["uncommitted"], ["README", "new dir/a.cs"])

    @tags("fast")
    def test_hint_with_explicit_sha_has_no_uncommitted(self):
        (self.root / "README").write_text("changed\n", encoding="utf-8")
        r = add_hint(self.proj, ["server"], [], "x", sha=head_sha(self.root))
        self.assertEqual(r["uncommitted"], [])

    @tags("fast")
    def test_hint_without_commit_fails_and_writes_nothing(self):
        proj0 = Project(make_repo(self, areas=["server"], commit=False))
        with self.assertRaises(EchoError):
            add_hint(proj0, ["server"], [], "x")
        self.assertEqual(list(proj0.hints_dir.iterdir()), [])
        self.assertEqual(history.events(proj0), [])

    @tags("fast")
    def test_hint_explicit_bad_sha(self):
        with self.assertRaises(EchoError):
            add_hint(self.proj, ["server"], [], "x", sha="deadbeef")

    @tags("fast")
    def test_hint_explicit_short_sha_expands(self):
        sha = head_sha(self.root)
        self.assertEqual(add_hint(self.proj, ["server"], [], "x", sha=sha[:8])["sha"], sha)

    @tags("fast")
    def test_hint_needs_known_area_and_text(self):
        for areas, tags, text in [([], [], "x"), (["nope"], [], "x"), (["server"], ["nope"], "x"), (["server"], [], " ")]:
            with self.assertRaises(EchoError):
                add_hint(self.proj, areas, tags, text)

    @tags("fast")
    def test_request_existing_name_fails(self):
        with self.assertRaises(EchoError):
            add_request(self.proj, "tag", "tests", "why")
        with self.assertRaises(EchoError):
            add_request(self.proj, "area", "сервер", "why")
        r = add_request(self.proj, "tag", "netcode", "why")
        self.assertEqual((r["kind"], r["name"], r["text"]), ("tag", "netcode", "why"))

    @tags("fast")
    def test_resolve_keeps_file_and_logs(self):
        r = add_hint(self.proj, ["server"], [], "x")
        resolve(self.proj, r["id"], "rejected", "dup")
        self.assertEqual(list_records(self.proj), [])
        done = list_records(self.proj, all_=True)[0]
        self.assertEqual((done["status"], done["resolution"]["comment"]), ("rejected", "dup"))
        self.assertEqual(events(self.proj)[-1]["event"], "resolved")
        with self.assertRaises(EchoError):
            resolve(self.proj, r["id"], "applied", "again")
        with self.assertRaises(EchoError):
            resolve(self.proj, "missing", "applied", "x")

    @tags("medium")
    def test_ids_unique(self):
        ids = {add_hint(self.proj, ["server"], [], "x")["id"] for _ in range(20)}
        self.assertEqual(len(ids), 20)


if __name__ == "__main__":
    unittest.main()

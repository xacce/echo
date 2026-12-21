"""catalog: areas, tags and knowledge of every unit; index, prompt, search, writes of the project's own knowledge,
hints and requests, stats, catalog skills, the checks."""
import json
import tempfile
from pathlib import Path

from echo.host import remove_tree
from echo.testkit import TestCase, module

search = module("catalog.search")
common = module("agents.adapters.common")
Cat = module("catalog.catalog").Catalog

CMD = "python _echo/client/echo.py catalog"
HUMAN = {k: "" for k in ("ECHO_AGENT_JOB", "CLAUDECODE", "AI_AGENT", "CODEX_SANDBOX", "OPENCODE")}

KB = {"name": "kb", "description": "a bundle with knowledge.", "api": 1, "requires": {"catalog": ">=1"},
      "contrib": {"catalog:bindings": [{"id": "deploy", "value": {"skill": "deploy", "area": "server", "tag": "*"}}],
                  "catalog:changed": [{"id": "seen", "run": "kb:seen"}]}}


def area(desc: str) -> str:
    return json.dumps({"description": desc})


class Catalog(TestCase):
    def tmpdir(self) -> Path:
        d = Path(tempfile.mkdtemp(prefix="echo-catalog-"))
        self.addCleanup(remove_tree, d)
        return d

    def kb(self, **files) -> Path:
        d = self.tmpdir() / "kb"
        base = {"unit.json": json.dumps(KB),
                "src/kb.py": "import json\ndef seen(api, p):\n"
                             "    (api.project.root / 'seen.json').write_text(json.dumps(p), encoding='utf-8')\n",
                "areas/server.json": area("Server code."),
                "tags/code.json": area("Task writes code."),
                "knowledge/server.md": "server\n\nSERVER COMMON\n\n## code\nSERVER CODE\n",
                "catalog-skills/deploy/SKILL.md": "---\ndescription: deploys the server\n---\nsteps\n"}
        for rel, text in {**base, **files}.items():
            if text is None:
                continue
            p = d / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        return d

    def proj(self, kb=None, local=None, files=None):
        local = {"requires": {"catalog": ">=1", "kb": ">=1"}, **(local or {})}
        return self.project(units=["catalog"], extra=[kb or self.kb()], local=local, files=files)

    def ok(self, p, *argv, env=None):
        r = p.run("catalog", *argv, env={**HUMAN, **(env or {})})
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def fails(self, p, *argv, env=None):
        r = p.run("catalog", *argv, env={**HUMAN, **(env or {})})
        self.assertNotEqual(r.returncode, 0, r.stdout)
        return r.stderr


class Reading(Catalog):
    def test_index_prompt_and_the_hits(self):
        p = self.proj(files={"_echo/local/areas/server.net.json": area("Networking."),
                             "_echo/local/tags/tests.json": area("Task runs tests."),
                             "_echo/local/knowledge/any.md": "*\n\n## code\nANY CODE\n",
                             "_echo/local/knowledge/server.md": "server\n\n## code\nLOCAL CODE\n"})
        index = self.ok(p, "index")
        self.assertIn(f"{CMD} prompt", index)
        self.assertIn("- `server`: Server code.", index)
        self.assertNotIn("server.net", index)  # roots only
        self.assertIn("- `tests`: Task runs tests.", index)
        out = self.ok(p, "prompt", "--area", "server", "--tag", "code")
        self.assertIn("# any area\n\n## tag: code\nANY CODE", out)
        self.assertLess(out.index("SERVER CODE"), out.index("LOCAL CODE"))  # the bundle's first, local last
        self.assertIn("SERVER COMMON", out)
        self.assertIn("- `server.net`: Networking.", out)
        self.assertIn("/catalog-skills/deploy/SKILL.md`: deploys the server", out)
        self.assertIn("unknown tag 'nope'", self.fails(p, "prompt", "--tag", "nope"))
        self.ok(p, "prompt", "--no-count", "--tag", "code")
        hits = (p.root / "_echo/data/catalog/hits/main.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(hits), 1)
        self.assertEqual(json.loads(hits[0])["served"], [["*", "code"], ["server", None], ["server", "code"]])
        stats = json.loads(self.ok(p, "stats", "--json"))
        self.assertEqual(stats["calls"], 1)

    def test_the_index_reaches_the_agent_session(self):
        p = self.proj()
        r = p.run("agents", "session", input='{"source": "startup"}', env=HUMAN)
        self.assertIn("# echo: project knowledge", r.stdout, r.stderr)

    def test_the_agent_index_comes_from_the_worktree_it_runs_in(self):
        p = self.proj(files={"_echo/local/areas/main.json": area("Main checkout area."),
                             "_echo/local/areas/gone.json": area("Area removed in a slot.")})
        slot = p.tmp / "slot"
        p.git("worktree", "add", "-q", "-b", "slot", str(slot))
        (slot / "_echo/local/areas/gone.json").unlink()
        (slot / "_echo/local/areas/slot.json").write_text(area("Slot area."), encoding="utf-8")
        p.git("-C", str(slot), "add", "-A")
        p.git("-C", str(slot), "commit", "-q", "-m", "slot area")
        api = p.api("agents")
        session = module("agents.session")
        main = session.context(api, p.root)
        self.assertIn("- `main`: Main checkout area.", main)
        self.assertIn("- `gone`: Area removed in a slot.", main)
        self.assertNotIn("- `slot`:", main)
        in_slot = session.context(api, slot)
        self.assertIn("- `slot`: Slot area.", in_slot)
        self.assertIn("- `main`: Main checkout area.", in_slot)
        self.assertNotIn("- `gone`:", in_slot)
        self.assertNotIn("Area removed in a slot.", in_slot)

    def test_a_fresh_task_prompt_from_a_subdirectory_uses_that_worktrees_index(self):
        p = self.proj(files={"_echo/local/areas/main.json": area("Main checkout area.")})
        slot = p.tmp / "slot"
        p.git("worktree", "add", "-q", "-b", "slot", str(slot))
        (slot / "_echo/local/areas/main.json").unlink()
        (slot / "_echo/local/areas/slot.json").write_text(area("Slot area."), encoding="utf-8")
        p.git("-C", str(slot), "add", "-A")
        p.git("-C", str(slot), "commit", "-q", "-m", "slot area")
        (p.root / "sub").mkdir()
        (slot / "sub").mkdir()
        prompt = p.tmp / "prompt.md"
        prompt.write_text("PROMPT", encoding="utf-8")
        api = p.api("agents")
        for cwd, want, absent in ((p.root / "sub", "Main checkout area.", "Slot area."),
                                  (slot / "sub", "Slot area.", "Main checkout area.")):
            with self.subTest(cwd=cwd):
                inst = {"_api": api}
                call = {"job": "task", "cwd": str(cwd), "prompt_file": str(prompt)}
                text = common.prompt(inst, call, None, include_context=True)
                self.assertNotIn("_warning", inst)
                self.assertIn(want, text)
                self.assertNotIn(absent, text)

    def test_a_fresh_task_prompt_from_another_clone_uses_the_apis_project_context(self):
        p = self.project(units=["catalog", "problems"],
                         local={"requires": {"catalog": ">=1", "problems": ">=1"}},
                         files={"_echo/local/areas/main.json": area("Main checkout area.")})
        other = p.tmp / "other"
        (other / "sub").mkdir(parents=True)
        p.git("-C", str(other), "init", "-q")
        prompt = p.tmp / "prompt.md"
        prompt.write_text("PROMPT", encoding="utf-8")
        api = p.api("agents")
        inst = {"_api": api}
        call = {"job": "task", "cwd": str(other / "sub"), "prompt_file": str(prompt)}
        text = common.prompt(inst, call, None, include_context=True)
        self.assertNotIn("_warning", inst)
        self.assertIn("- `main`: Main checkout area.", text)
        self.assertIn("echo itself failed", text)
        self.assertIn("PROMPT", text)

    def test_the_agent_index_without_a_root_in_the_payload_uses_the_apis_project(self):
        p = self.proj(files={"_echo/local/areas/main.json": area("Main checkout area.")})
        slot = p.tmp / "slot"
        p.git("worktree", "add", "-q", "-b", "slot", str(slot))
        (slot / "_echo/local/areas/slot.json").write_text(area("Slot area."), encoding="utf-8")
        api = p.api("catalog")
        index = module("catalog.index")
        self.assertEqual(index.context(api, {}), index.text(api, True))
        self.assertIn("- `main`: Main checkout area.", index.context(api, {}))
        self.assertNotIn("- `slot`:", index.context(api, {}))

    def test_the_agent_index_is_empty_when_the_worktree_has_no_areas_or_tags(self):
        p = self.project(units=["catalog"], local={"requires": {"catalog": ">=1"}})
        slot = p.tmp / "slot"
        p.git("worktree", "add", "-q", "-b", "slot", str(slot))
        self.assertEqual(module("agents.session").context(p.api("agents"), slot), "")

    def test_search_by_name_and_text_and_keys(self):
        p = self.proj()
        out = self.ok(p, "search", "server")
        self.assertIn("SERVER COMMON", out)
        self.assertIn('nothing found for "zebra"', self.ok(p, "search", "zebra"))
        api = p.api("catalog")
        cat = Cat(api)

        def batch(jobs, parallel):
            for j in jobs:
                self.assertEqual((j["agent_tags"], j["model_tag"], j["tools"]), (["local"], "text", False))
            return [{"id": j["id"], "code": 0, "reply": "<<<KEYS\nrollout\nKEYS>>>\n"} for j in jobs]

        r = search.make_keys(api, cat, False, ["local"], "text", 2, batch=batch)
        self.assertEqual((r["made"], r["failed"], r["stale"]), (2, 0, 0))
        self.assertIn("SERVER CODE", self.ok(p, "search", "rollout"))


class Writing(Catalog):
    def test_set_and_unset_write_only_the_local_unit(self):
        p = self.proj()
        rid = self.ok(p, "hint", "add", "--area", "server", "--tag", "code", "use x").strip()
        self.assertEqual(self.ok(p, "set", "server", "--tag", "code", "USE X", "--ref", rid).strip(),
                         "_echo/local/knowledge/server/code.md")
        self.assertIn("USE X", self.ok(p, "prompt", "--area", "server", "--tag", "code"))
        self.assertEqual(json.loads((p.root / "seen.json").read_text(encoding="utf-8"))["ref"], rid)
        self.assertIn("no open records", self.ok(p, "hint", "list"))
        self.assertIn("[applied]", self.ok(p, "hint", "list", "--all"))
        self.assertIn("English only", self.fails(p, "set", "server", "--tag", "code", "ТЕКСТ"))
        self.ok(p, "unset", "server", "--tag", "code")
        self.assertFalse((p.root / "_echo/local/knowledge").exists())

    def test_set_without_file_writes_where_the_section_is_read(self):
        """An area kept in one flat file is never split: a set without --file changes that file, a new section joins
        it; an area with no local file gets the section's own file."""
        p = self.proj(files={"_echo/local/knowledge/server.md": "server\n\nOLD COMMON\n\n## code\nOLD CODE\n"})
        self.assertEqual(self.ok(p, "set", "server", "NEW COMMON").strip(), "_echo/local/knowledge/server.md")
        self.assertEqual(self.ok(p, "set", "server", "--tag", "code", "NEW CODE").strip(),
                         "_echo/local/knowledge/server.md")
        self.assertFalse((p.root / "_echo/local/knowledge/server").exists())
        flat = (p.root / "_echo/local/knowledge/server.md").read_text(encoding="utf-8")
        self.assertEqual(flat, "server\n\nNEW COMMON\n\n## code\nNEW CODE\n")
        self.assertEqual(json.loads((p.root / "seen.json").read_text(encoding="utf-8"))["path"],
                         "_echo/local/knowledge/server.md")
        self.ok(p, "unset", "server", "--tag", "code")
        self.assertNotIn("NEW CODE", (p.root / "_echo/local/knowledge/server.md").read_text(encoding="utf-8"))

    def test_a_section_in_two_local_files_needs_file(self):
        p = self.proj(files={"_echo/local/knowledge/server.md": "server\n\nA\n",
                             "_echo/local/knowledge/server/_common.md": "server\n\nB\n"})
        self.assertIn("name one with --file", self.fails(p, "set", "server", "C"))
        self.assertEqual(self.ok(p, "set", "server", "C", "--file", "server.md").strip(),
                         "_echo/local/knowledge/server.md")

    def test_set_refuses_over_the_limit_and_writes_nothing(self):
        p = self.proj(local={"configure": {"catalog": {"max_lines": 3}}})
        err = self.fails(p, "set", "server", "--tag", "code", "a\nb")
        self.assertIn("lines > 3", err)
        self.assertFalse((p.root / "_echo/local/knowledge").exists())

    def test_no_local_unit_no_writes(self):
        p = self.project(units=["catalog"], extra=[self.kb()])
        self.assertIn("_echo/local/unit.json", self.fails(p, "set", "server", "x"))

    def test_areas_and_tags_of_the_project(self):
        p = self.proj()
        self.assertIn("add area 'a' first", self.fails(p, "area", "add", "a.b", "Child."))
        self.ok(p, "area", "add", "a", "Area a.")
        self.ok(p, "area", "add", "a.b", "Child b.")
        self.ok(p, "set", "a.b", "TEXT")
        self.assertIn("is kb's", self.fails(p, "area", "remove", "server"))
        self.assertIn("50 chars", self.fails(p, "tag", "add", "t", "x" * 60))
        self.assertEqual(self.ok(p, "area", "remove", "a").strip(), "removed: a.b, a")
        self.assertFalse((p.root / "_echo/local/areas").exists())
        self.assertFalse((p.root / "_echo/local/knowledge").exists())

    def test_requests(self):
        p = self.proj()
        self.assertIn("already exists", self.fails(p, "request", "area", "server", "why"))
        rid = self.ok(p, "request", "tag", "perf", "speed work").strip()
        self.ok(p, "tag", "add", "perf", "Task tunes speed.", "--ref", rid)
        self.assertIn("no open records", self.ok(p, "hint", "list"))


class Checks(Catalog):
    def problems(self, p) -> str:
        r = p.run("check", "catalog", env=HUMAN)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        return r.stdout + r.stderr

    def test_a_clean_catalog_passes(self):
        p = self.proj()
        r = p.run("check", "catalog", env=HUMAN)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_problems_of_names_files_and_skills(self):
        p = self.proj(kb=self.kb(**{"knowledge/bad.md": "nowhere\n\n## nope\nx\n",
                                    "areas/orphan.child.json": area("Orphan."),
                                    "catalog-skills/deploy/SKILL.md": "no frontmatter\n"}),
                      files={"_echo/local/areas/server.json": area("Again.")})
        out = self.problems(p)
        for want in ("unknown area 'nowhere'", "unknown tag 'nope'", "no parent area 'orphan'",
                     "given by both kb:areas/server.json and local:areas/server.json",
                     "SKILL.md has no description"):
            self.assertIn(want, out)

    def test_nested_agent_files(self):
        p = self.proj(files={"sub/CLAUDE.md": "rules\n"})
        self.assertIn("sub/CLAUDE.md", self.problems(p))
        q = self.proj(files={"sub/CLAUDE.md": "rules\n"},
                      local={"configure": {"catalog": {"nested_ignore": ["sub/*"]}}})
        self.assertEqual(q.run("check", "catalog", env=HUMAN).returncode, 0)

    def test_an_agent_does_not_commit_knowledge(self):
        p = self.proj()
        self.ok(p, "set", "server", "OWNER TEXT")
        p.git("add", "-A")
        r = p.run("git-hook", "pre-commit", env={**HUMAN, "CLAUDECODE": "1"})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("hint add", r.stdout + r.stderr)
        self.assertEqual(p.run("git-hook", "pre-commit", env=HUMAN).returncode, 0)

import os
import sys
from pathlib import Path

# the pipeline or agent session running these tests sets ECHO_* for this project's run, never for the repos the tests
# make: inherited, a fixture's `run tests run` skips its very-slow tests (ECHO_TESTS_NOT), its release keeps the slot
# (ECHO_PR_KEEP_SLOT), its tasks are scoped to ours (ECHO_TASK_SCOPE). A test that needs one passes it.
for name in [n for n in os.environ if n.upper().startswith("ECHO_")]:
    del os.environ[name]
# a repo a test makes is nobody's project, and its commits are its owner's: the knowledge guard reads these as "an
# agent session" and would refuse the knowledge, areas and tags a fixture's install, upgrade or merge writes
# (bundles/catalog/files/checks/catalog_knowledge_guard.py; test_knowledge_guard.py passes the env it wants itself)
for name in ("CLAUDECODE", "AI_AGENT", "CODEX_SANDBOX", "OPENCODE"):
    os.environ.pop(name, None)
# runners in tests never reach the machine's Studio (tests/test_studio.py runs its own)
os.environ["ECHO_STUDIO"] = "0"
# a `GIT_CONFIG_*` pair with an empty value (the session sets credential.helper that way) cannot survive os.environ on
# Windows: setting "" deletes the variable, so once a test restores os.environ (`patch.dict`) git fails to parse its
# command-line config for the rest of the process ("missing config value GIT_CONFIG_VALUE_0"). Such a pair is dropped
# here; the tests run git locally and need no credential helper.
_git_count = os.environ.get("GIT_CONFIG_COUNT", "")
if _git_count.isdigit():
    _pairs = [(f"GIT_CONFIG_KEY_{i}", f"GIT_CONFIG_VALUE_{i}") for i in range(int(_git_count))]
    if not all(os.environ.get(k) and os.environ.get(v) for k, v in _pairs):
        for _name in ("GIT_CONFIG_COUNT", *(n for _pair in _pairs for n in _pair)):
            os.environ.pop(_name, None)

# the catalog bundle's code (catalog_lib) is tested from its source, like echo_lib
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bundles" / "catalog" / "files" / "scripts"))

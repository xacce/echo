import os
import re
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

# the catalog bundle's code (catalog_lib) is tested from its source, like echo_lib
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bundles" / "catalog" / "files" / "scripts"))

# an agent session sets GIT_CONFIG_* for its `gh` (a credential helper pair); a pair without its value makes every
# git command of a fixture fail ("missing config value GIT_CONFIG_VALUE_0"), so the fixtures' git is nobody's gh.
# Only the environment-var config block goes: GIT_CONFIG_GLOBAL, SYSTEM and NOSYSTEM may be a suite's isolation.
os.environ.pop("GIT_CONFIG_COUNT", None)
for name in [n for n in os.environ if re.match(r"GIT_CONFIG_(KEY|VALUE)_\d+$", n)]:
    del os.environ[name]

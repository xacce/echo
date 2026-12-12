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
# command-line config for the rest of the process ("missing config value GIT_CONFIG_VALUE_0"). Only that pair is
# dropped and the pairs after it renumbered: a setting a pipeline pins through GIT_CONFIG_KEY_i stays.
_git_count = os.environ.get("GIT_CONFIG_COUNT", "")
if _git_count.isdigit():
    _kept = [(os.environ.get(f"GIT_CONFIG_KEY_{i}"), os.environ.get(f"GIT_CONFIG_VALUE_{i}"))
             for i in range(int(_git_count))]
    _kept = [(k, v) for k, v in _kept if k and v]
    if len(_kept) != int(_git_count):
        for _name in [n for n in os.environ if n.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))]:
            del os.environ[_name]
        os.environ.pop("GIT_CONFIG_COUNT", None)
        for _i, (_key, _value) in enumerate(_kept):
            os.environ[f"GIT_CONFIG_KEY_{_i}"] = _key
            os.environ[f"GIT_CONFIG_VALUE_{_i}"] = _value
        if _kept:
            os.environ["GIT_CONFIG_COUNT"] = str(len(_kept))

# the catalog bundle's code (catalog_lib) is tested from its source, like echo_lib
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bundles" / "catalog" / "files" / "scripts"))

# an agent session sets GIT_CONFIG_* for its `gh` (a credential helper pair); a pair without its value makes every
# git command of a fixture fail ("missing config value GIT_CONFIG_VALUE_0"), so the fixtures' git is nobody's gh
for name in [n for n in os.environ if n.startswith("GIT_CONFIG_")]:
    del os.environ[name]

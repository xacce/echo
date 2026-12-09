import os
import sys
from pathlib import Path

# the pipeline or agent session running these tests sets ECHO_* for this project's run, never for the repos the tests
# make: inherited, a fixture's `run tests run` skips its very-slow tests (ECHO_TESTS_NOT), its release keeps the slot
# (ECHO_PR_KEEP_SLOT), its tasks are scoped to ours (ECHO_TASK_SCOPE). A test that needs one passes it.
for name in [n for n in os.environ if n.upper().startswith("ECHO_")]:
    del os.environ[name]
# runners in tests never reach the machine's Studio (tests/test_studio.py runs its own)
os.environ["ECHO_STUDIO"] = "0"

# the catalog bundle's code (catalog_lib) is tested from its source, like echo_lib
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bundles" / "catalog" / "files" / "scripts"))

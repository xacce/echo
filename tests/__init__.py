import os
import sys
from pathlib import Path

# runners in tests never reach the machine's Studio (tests/test_studio.py runs its own)
os.environ["ECHO_STUDIO"] = "0"
# a pipeline running these tests sets them for this project's run (mattflow: ECHO_TESTS_NOT=very-slow), never for the
# repos the tests make: inherited, a fixture's `run tests run` would skip its own very-slow tests
for name in ("ECHO_TESTS_NOT", "ECHO_PR_BASE"):
    os.environ.pop(name, None)

# the catalog bundle's code (catalog_lib) is tested from its source, like echo_lib
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bundles" / "catalog" / "files" / "scripts"))

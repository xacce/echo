import os
import sys
from pathlib import Path

# runners in tests never reach the machine's Studio (tests/test_studio.py runs its own)
os.environ["ECHO_STUDIO"] = "0"

# the catalog bundle's code (catalog_lib) is tested from its source, like echo_lib
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bundles" / "catalog" / "files" / "scripts"))

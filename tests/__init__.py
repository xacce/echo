import sys
from pathlib import Path

# the catalog bundle's code (catalog_lib) is tested from its source, like echo_lib
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bundles" / "catalog" / "files" / "scripts"))

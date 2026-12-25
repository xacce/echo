"""The script validator max-crate-lines: `rust-limits gate`, which has the unit's settings, on the gate's own input and output."""
import subprocess
import sys

sys.exit(subprocess.run([sys.executable, "_echo/client/echo.py", "rust-limits", "gate"]).returncode)

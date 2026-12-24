"""The script validator max-assembly-lines: `unity-limits gate`, which has the unit's settings, on the gate's own input and output."""
import subprocess
import sys

sys.exit(subprocess.run([sys.executable, "_echo/client/echo.py", "unity-limits", "gate"]).returncode)

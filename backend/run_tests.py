"""Run pytest with the right PYTHONPATH.

Use this script when the rtk wrapper or PowerShell env vars don't propagate
the src path into the pytest subprocess. Mirrors `cd backend && PYTHONPATH=src pytest`.
"""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys

BACKEND = pathlib.Path(__file__).resolve().parent
src = BACKEND / "src"
env = os.environ.copy()
env["PYTHONPATH"] = str(src)
cmd = ["pytest", *sys.argv[1:]]
result = subprocess.run(cmd, cwd=BACKEND, env=env)
sys.exit(result.returncode)

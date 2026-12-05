"""Audit the existing comparison repository without creating or modifying it."""

import runpy
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.argv[1:1] = ["--repo", "XOmar/VEILIX-BankBench-clean"]
    runpy.run_path(str(Path(__file__).with_name("verify-hf-bankbench.py")), run_name="__main__")

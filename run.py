"""Absolute path entry point for clients with arbitrary working directories."""

import runpy
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    runpy.run_module("agenthub_memory", run_name="__main__")

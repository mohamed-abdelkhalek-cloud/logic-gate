"""logic-gate: a deterministic acceptance gate for AI-written code.

core/ holds flat scripts and rules: they are copied as they are into gated repos (see
install.py), so they import each other by bare name. lg puts core/ on sys.path and uses
the same modules.
"""
import pathlib
import sys

CORE = pathlib.Path(__file__).resolve().parent / "core"
sys.path.insert(0, str(CORE))

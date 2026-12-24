"""Legacy CLI and import alias. Prefer python -m scripts.benchmarks.drawing_review."""
import sys

if __name__ == "__main__":
    import runpy
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    runpy.run_module("scripts.benchmarks.drawing_review", run_name="__main__")
else:
    from scripts.benchmarks import drawing_review as _implementation

    sys.modules[__name__] = _implementation

"""Legacy CLI and import alias. Prefer python -m scripts.benchmarks.public_cases."""
import sys

if __name__ == "__main__":
    import runpy
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    runpy.run_module("scripts.benchmarks.public_cases", run_name="__main__")
else:
    from scripts.benchmarks import public_cases as _implementation

    sys.modules[__name__] = _implementation

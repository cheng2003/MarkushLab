"""Legacy CLI and import alias. Prefer python -m scripts.diagnostics.workspace_batches."""
import sys

if __name__ == "__main__":
    import runpy
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    runpy.run_module("scripts.diagnostics.workspace_batches", run_name="__main__")
else:
    from scripts.diagnostics import workspace_batches as _implementation

    sys.modules[__name__] = _implementation

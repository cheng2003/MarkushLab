"""Legacy CLI and import alias. Prefer python -m scripts.replays.fragment_choices."""
import sys

if __name__ == "__main__":
    import runpy
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    runpy.run_module("scripts.replays.fragment_choices", run_name="__main__")
else:
    from scripts.replays import fragment_choices as _implementation

    sys.modules[__name__] = _implementation

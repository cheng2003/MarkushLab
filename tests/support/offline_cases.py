"""Historical cases require an explicitly staged, read-only, local offline copy."""
import os
from pathlib import Path
import stat
import sys

import pytest


def historical_input(name):
    if name not in {"HZX_146.csv", "colleague_projects/1_30.xlsx"}:
        raise ValueError("unsupported historical input")
    folder = os.environ.get("MARKUSH_ISOLATED_CASES")
    if not folder:
        pytest.skip("requires a private offline copy outside the checkout")
    if (not sys.flags.isolated or os.environ.get("MARKUSH_LOCAL_ONLY") != "1"
            or not Path(folder).is_absolute() or folder.startswith(("\\\\", "//"))):
        raise RuntimeError("use an isolated offline test process")
    root = Path(folder).resolve(strict=True)
    raw = root / name
    path = raw.resolve(strict=True)
    if (path != raw or not path.is_relative_to(root)
            or any((p / ".git").exists() or p.name.casefold() == "datasets" for p in path.parents)
            or not path.is_file() or path.stat().st_nlink != 1 or path.stat().st_mode & stat.S_IWUSR):
        raise RuntimeError("a separate read-only historical copy is required")
    return path

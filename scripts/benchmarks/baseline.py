"""Scoped loader for trusted, local inputs in the single-threaded benchmark CLIs."""
from contextlib import contextmanager
import importlib
import importlib.util
from pathlib import Path
import sys

from markush import chemistry


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    if not spec or not spec.loader:
        raise ValueError("Expected a local Python source")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _modules():
    return {key: value for key, value in sys.modules.copy().items()
            if key in ("markush", "baseline_chemistry") or key.startswith("markush.")}


@contextmanager
def engine_for(source):
    """Keep relative and late absolute imports inside the selected package until evaluation ends."""
    if source is None or source.resolve() == Path(chemistry.__file__).resolve():
        yield chemistry
        return
    source = source.resolve(strict=True)
    package = source.parent / "__init__.py"
    previous = _modules()
    try:
        for key in previous:
            del sys.modules[key]
        if source.name == "chemistry.py" and source.parent.name == "markush" and package.is_file():
            _load("markush", package)
            engine = importlib.import_module("markush.chemistry")
            if Path(engine.__file__).resolve() != source:
                raise ValueError("Unexpected chemistry baseline")
        else:
            # Historical standalone files cannot silently pull helpers from today's checkout.
            sys.modules["markush"] = None
            engine = _load("baseline_chemistry", source)
        yield engine
    finally:
        for key in _modules():
            del sys.modules[key]
        sys.modules.update(previous)

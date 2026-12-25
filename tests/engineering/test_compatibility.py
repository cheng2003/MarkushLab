"""Exercise legacy import checks with synthetic drift, then verify the real checkout."""

import json
import os
from types import ModuleType, SimpleNamespace

import pytest

from scripts.diagnostics import compatibility as audit


def test_production_code_uses_canonical_modules():
    targets = audit.alias_targets()
    assert targets
    assert not audit.consumers(audit.ROOT, targets, ("markush",))["markush"].get("import")


def test_all_legacy_modules_share_identity():
    targets = audit.alias_targets()
    assert audit.verify_orders(targets) == {"legacy_first": len(targets), "canonical_first": len(targets)}


@pytest.mark.parametrize(
    "statement",
    [
        "import markush.old as alias",
        "from markush.old import fn, other",
        "from markush import old as name",
        "from .. import old",
        "from ..old import fn",
        "from markush._compat import old",
        "import importlib as lib\nlib.import_module('markush.old')",
        "from importlib import import_module as load\nload('..old', __package__)",
        "import importlib\nimportlib.import_module(name='.old', package='markush')",
        "__import__('markush.old')",
        "__import__('markush', fromlist=['old'])",
        "__import__('old', globals(), locals(), (), 2)",
        "from builtins import __import__ as load\nload('', globals(), fromlist=('old',), level=2)",
    ],
)
def test_detect_old_imports_even_inside_functions(statement):
    source = "def nested():\n    " + statement.replace("\n", "\n    ")
    assert list(audit.references(source, "markush.chem", {"markush.old"})) == [
        (statement.count("\n") + 2, "import", "markush.old")
    ]


def test_distinguish_metadata_patch_and_dynamic_imports():
    source = """\
from markush.chem import old
from markush import old_helper
from importlib import import_module
__module__ = 'markush.old'
monkeypatch.setattr('markush.old.fn', replacement)
import_module('markush.' + name)
impl = import_module('markush.old')
monkeypatch.setattr(impl, 'fn', replacement)
"""
    assert sorted(audit.references(source, "markush.chem", {"markush.old"})) == [
        (4, "metadata", "markush.old"),
        (5, "patch", "markush.old"),
        (6, "dynamic", "?"),
        (7, "import", "markush.old"),
        (8, "patch", "markush.old"),
    ]


def test_new_files_and_test_replacements_are_discovered(tmp_path):
    for folder in ("markush", "scripts", "tests"):
        path = tmp_path / folder / "nested" / "new.py"
        path.parent.mkdir(parents=True)
        path.write_text("from markush import old as impl\nmock.setattr(impl, 'fn', stub)", encoding="utf8")
    report = audit.consumers(tmp_path, {"markush.old"})
    for folder in ("markush", "scripts", "tests"):
        assert report[folder] == {
            "import": {"markush.old": [f"{folder}/nested/new.py:1"]},
            "patch": {"markush.old": [f"{folder}/nested/new.py:2"]},
        }


FORWARDER = (
    '"""Compatibility alias for markush.current."""\n'
    "import sys\nfrom markush import current as _implementation\n"
    "sys.modules[__name__] = _implementation\n"
)


def _alias_path(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/legacy_modules.json").write_text(json.dumps({"markush/old.py": []}))
    wrapper = tmp_path / "markush/_compat/old.py"
    wrapper.parent.mkdir(parents=True)
    return wrapper


def test_missing_or_chained_alias_is_rejected(tmp_path):
    wrapper = _alias_path(tmp_path)
    with pytest.raises(ValueError, match="old"):
        audit.alias_targets(tmp_path)
    (tmp_path / "markush/old.py").touch()  # A shadow file cannot legitimize a forwarding loop.
    wrapper.write_text(FORWARDER.replace("current", "old"))
    with pytest.raises(ValueError, match="old"):
        audit.alias_targets(tmp_path)


def test_copied_module_does_not_count_as_an_alias(monkeypatch):
    monkeypatch.setattr(audit, "alias_targets", lambda: {"markush.old": "markush.current"})
    monkeypatch.setattr(audit, "import_module", lambda name: ModuleType("markush.current"))
    with pytest.raises(RuntimeError, match="Different module objects"):
        audit._probe("legacy_first", ["markush.old"])


@pytest.mark.parametrize(
    "call",
    [
        "__import__('old', globals(), level=depth)",
        "__import__('markush', fromlist=names)",
        "__import__('old', context, level=2)",
    ],
)
def test_unknown_import_context_requires_review(call):
    assert list(audit.references(call, "markush.chem", {"markush.old"})) == [(1, "dynamic", "?")]


def test_known_fromlist_items_still_count_alongside_computed_names():
    source = "__import__('markush', fromlist=['old', unknown])"
    assert sorted(audit.references(source, "markush.chem", {"markush.old"})) == [
        (1, "dynamic", "?"),
        (1, "import", "markush.old"),
    ]


def test_alias_must_only_forward_the_implementation(tmp_path):
    wrapper = _alias_path(tmp_path)
    (tmp_path / "markush/current.py").touch()
    source = FORWARDER
    wrapper.write_text(source)
    assert audit.alias_targets(tmp_path) == {"markush.old": "markush.current"}
    for change in (
        source + "print('side effect')",
        source.replace("import sys", "import sys, os"),
        source.replace("_implementation", "impl"),
        source.replace("[__name__]", "['markush.old']"),
    ):
        wrapper.write_text(change)
        with pytest.raises(ValueError, match="old"):
            audit.alias_targets(tmp_path)


def test_probes_only_inherit_local_settings(monkeypatch):
    for key in ("MARKUSH_DATA", "MARKUSH_LOCAL_ONLY", "WORKBUDDY_API_KEY", "DEEPSEEK_API_KEY"):
        monkeypatch.setenv(key, "synthetic")

    def run(command, **kwargs):
        env = kwargs["env"]
        configured = {k: v for k, v in env.items() if k.startswith(("MARKUSH_", "WORKBUDDY_", "DEEPSEEK_"))}
        assert configured == {"MARKUSH_LOCAL_ONLY": "1"}
        return SimpleNamespace(stdout=kwargs["input"])

    monkeypatch.setattr(audit.subprocess, "run", run)
    audit.verify_orders(["markush.old"])
    assert os.environ["MARKUSH_LOCAL_ONLY"] == "synthetic"

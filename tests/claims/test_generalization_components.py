"""Classification can be used without a workspace or a document delivery stack."""

from pathlib import Path
import subprocess
import sys

import pytest


def test_classification_can_rejoin_a_bridge_without_loading_services():
    script = """
import sys
from markush.claims.fragment_classification import classify_fragment
bridge = classify_fragment("[*:1]CC[*:2]")
assert bridge["divalent"] and bridge["l3"] == "c1_6_alkyl"
assert classify_fragment("[*:1][*:2]")["kind"] == "bond"
assert classify_fragment("[2H][*:1]")["kind"] == "deuterium"
blocked = {"markush.storage", "markush.documents.ocr", "markush.claims.upper_layering",
           "markush.agents.providers.workbuddy_sdk", "docx", "fastapi"}
assert not blocked & sys.modules.keys(), sorted(blocked & sys.modules.keys())
"""
    subprocess.run([sys.executable, "-B", "-c", script], cwd=Path(__file__).parents[2], check=True)


def test_invalid_override_cannot_replace_a_published_rule_set(tmp_path):
    from markush import generalization as legacy
    from markush.claims import fragment_classification, generalization_rules as library

    assert legacy.classify_fragment is fragment_classification.classify_fragment
    assert legacy.DEFAULT_COMPILED is library.DEFAULT_COMPILED
    assert legacy.save_rule_config is library.save_rule_config
    config = legacy.default_rule_config()
    config["custom_rules"] = [dict(id="silicon", name="silyl", smarts="[#14]")]
    published = legacy.save_rule_config(tmp_path, config)
    config["custom_rules"][0]["id"] = config["l3_rules"][0]["id"]
    with pytest.raises(ValueError, match="重复"):
        library.save_rule_config(tmp_path, config)
    assert library.load_rule_config(tmp_path) == published
    compiled = library._compile_rule_set(published)
    assert legacy.classify_fragment("[*:1][SiH3]", rule_set=compiled)["l3"] == "silicon"
    assert not legacy.classify_fragment("[*:1][SiH3]")["covered"]
    assert legacy.load_rule_config(tmp_path / "other") == library.default_rule_config()


def test_upper_and_nested_operations_share_branch_identity():
    from markush import upper_layering
    from markush.chem import branches
    from markush.substituents.fragments import nested_peeling

    assert upper_layering.join_branch is branches.join_branch is nested_peeling.join_branch
    assert upper_layering.HYDROGEN is branches.HYDROGEN
    assert upper_layering.normalized_fragment is branches.normalized_fragment

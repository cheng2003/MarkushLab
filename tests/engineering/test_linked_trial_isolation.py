"""Linked trials must use the live reconstruction hook without loading a model."""

from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize("first", ["markush.linked_r_batch", "markush.substituents.matching.linked_graph"])
def test_linked_chain_uses_the_current_rebuild_in_either_import_order(first):
    script = """
from importlib import import_module
import sys

import_module(sys.argv[1])
from markush import linked_r_batch
from markush.chemistry import import_csv, normalize_markush_smiles
from markush.substituents.matching.candidates import solve_rows

group = dict(core=normalize_markush_smiles("Clc1nc([*:4][*:7])cc(F)c1"))
rows = import_csv(b"id,SMILES\\nA,Clc1nc(COC)cc(F)c1\\n")
normal = solve_rows(group, rows)
assert normal[0] or normal[1]["A"]["options"]
original = linked_r_batch.rebuild
calls = []
def fail_first(*args, **kwargs):
    calls.append(1)
    if len(calls) == 1:
        raise RuntimeError("internal detail")
    return original(*args, **kwargs)

linked_r_batch.rebuild = fail_first
auto, pending = solve_rows(group, rows)
assert calls and not auto
assert pending["A"]["code"] == "calculation_failed"
assert not pending["A"]["options"] and "internal detail" not in str(pending)
linked_r_batch.rebuild = original
assert solve_rows(group, rows) == normal
blocked = {"markush.storage", "markush.agents.providers.workbuddy_sdk", "httpx", "fastapi", "docx"}
assert not blocked & sys.modules.keys(), sorted(blocked & sys.modules.keys())
"""
    subprocess.run(
        [sys.executable, "-B", "-c", script, first],
        cwd=Path(__file__).parents[2],
        check=True,
    )


def test_transport_aliases_still_support_runtime_replacement(monkeypatch):
    import httpx
    from markush import linked_r_batch
    from markush.agents.providers import workbuddy_sdk

    assert linked_r_batch.workbuddy_sdk is workbuddy_sdk
    assert linked_r_batch.httpx is httpx
    sdk, client = Mock(), Mock()
    sdk.available.return_value = False
    sdk.api_keys.return_value = ["configured"]
    monkeypatch.setattr(linked_r_batch, "workbuddy_sdk", sdk)
    monkeypatch.setattr(linked_r_batch, "httpx", client)
    assert linked_r_batch._http_client() is client
    assert not linked_r_batch._ai_model_available()
    sdk.available.assert_called_once()
    sdk.api_keys.assert_called_once()
    client.post.assert_not_called()

"""Exercise real Node TAP under the same parser as the inventory."""
import json
import subprocess

import pytest

from scripts import check_contracts as contracts


@pytest.mark.parametrize("mode", ["skip", "todo"])
def test_nonexecuted_node_cases_do_not_become_names(tmp_path, monkeypatch, mode):
    root = tmp_path / "frontend" / "unit"
    root.mkdir(parents=True)
    monkeypatch.setattr(contracts, "ROOT", tmp_path)
    run = subprocess.check_output

    def collect(cmd, **options):
        if "--list" in cmd:
            case = dict(title="test", tests=[dict(projectName="local", expectedStatus="passed")])
            return json.dumps(dict(suites=[dict(file="ui", specs=[case])]))
        return run(cmd, **options)

    monkeypatch.setattr(subprocess, "check_output", collect)
    sample = root / "case.test.mjs"
    for kind in ("", "." + mode, ""):
        sample.write_text("import test from 'node:test'; test" + kind + "('fixed', () => {});", encoding="utf8")
        if kind:
            with pytest.raises(ValueError, match="Incomplete Node"):
                contracts._frontend_cases()
        else:
            assert contracts._frontend_cases()["node"] == ["fixed"]

"""Only a usable file and explicit PDF digests can grant DeepSeek access."""

import json

import pytest

from markush.agents.providers import deepseek_layering as ds
from markush.storage import digest


BATCH = {"sha256": "1" * 64}
CASE = "a" * 64
SUPPORT = "b" * 64


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKUSH_LOCAL_ONLY", "1")
    monkeypatch.setattr(ds, "deepseek_key", lambda: "synthetic")
    return tmp_path / "deepseek-layering.json"


def approval(documents):
    return json.dumps({"batch_sha256": BATCH["sha256"], "documents": documents})


INVALID = [
    None,
    False,
    True,
    0,
    1,
    1.0,
    [],
    [CASE],
    {},
    {"sha256": CASE},
    float("nan"),
    float("inf"),
    -float("inf"),
    "",
    " ",
    CASE + "\n",
    " " + CASE,
    CASE.upper(),
    "z" * 64,
    "７" * 64,
    CASE[:-1],
    CASE + "0",
]


@pytest.mark.parametrize("value", INVALID)
def test_approval_required_case_rejects_invalid_values(config, value):
    config.write_text(approval({"case": value, "support": SUPPORT}), encoding="utf8")
    assert ds.approved_documents(BATCH, config.parent) is None
    assert not ds.available(BATCH, config.parent)


@pytest.mark.parametrize("value", INVALID)
def test_approval_invalid_optional_support_never_expands_scope(config, value):
    config.write_text(approval({"case": CASE, "support": value}), encoding="utf8")
    assert ds.approved_documents(BATCH, config.parent) == {"case": CASE}
    assert ds.available(BATCH, config.parent)


@pytest.mark.parametrize(
    "raw",
    [
        b"\xff",
        b"{",
        b"null",
        b"[]",
        b'{"documents":{}}',
        b"[" * 2000 + b"]" * 2000,
        approval(None).encode(),
        approval([]).encode(),
        approval({"support": SUPPORT}).encode(),
        approval({"case": CASE, "prior": SUPPORT}).encode(),
        approval({"case": CASE}).replace(BATCH["sha256"], "2" * 64).encode(),
        approval({"case": CASE}).replace('"case":', '"case": null, "case":').encode(),
        approval({"case": CASE}).replace('"documents":', '"documents": {}, "documents":').encode(),
        approval({"case": CASE}).replace('"batch_sha256":', '"batch_sha256": null, "batch_sha256":').encode(),
    ],
)
def test_approval_malformed_or_ambiguous_grants_fail_closed(config, raw):
    config.write_bytes(raw)
    assert ds.approved_documents(BATCH, config.parent) is None
    assert not ds.available(BATCH, config.parent)


def test_approval_duplicate_support_cannot_override_or_remove_case(config):
    raw = approval({"case": CASE, "support": SUPPORT})
    config.write_text(raw.replace('"support":', '"support": null, "support":'), encoding="utf8")
    assert ds.approved_documents(BATCH, config.parent) == {"case": CASE}


def test_approval_requires_real_batch_digest_and_regular_config(config):
    assert ds.approved_documents(BATCH, config.parent) is None
    config.write_text(approval({"case": CASE}).replace(BATCH["sha256"], "short"), encoding="utf8")
    assert ds.approved_documents({"sha256": "short"}, config.parent) is None
    config.unlink()
    config.mkdir()
    assert ds.approved_documents(BATCH, config.parent) is None


def test_approval_preserves_explicit_grants_and_demo_mapping(config, monkeypatch):
    documents = {"case": CASE, "support": SUPPORT}
    config.write_text(approval(documents), encoding="utf8")
    assert ds.approved_documents(BATCH, config.parent) == documents
    assert ds.approved_documents({"sha256": digest(ds.DEMO_CSV)}, None) == ds.SYNTHETIC_DOCUMENTS
    monkeypatch.setattr(ds, "deepseek_key", lambda: "")
    assert not ds.available(BATCH, config.parent)


def test_approval_changed_during_read_is_not_current(config, monkeypatch):
    from pathlib import Path

    config.write_text(approval({"case": CASE}), encoding="utf8")
    read = Path.read_text
    changed = []

    def revoke(path, *args, **kwargs):
        raw = read(path, *args, **kwargs)
        if path == config and not changed:
            path.write_text("{}", encoding="utf8")
            changed.append(True)
        return raw

    monkeypatch.setattr(Path, "read_text", revoke)
    assert ds.approved_documents(BATCH, config.parent) is None
    assert changed


def test_approval_unknown_top_level_field_is_not_an_instruction(config):
    raw = approval({"case": CASE}).replace('"documents":', '"allow_all": true, "documents":')
    config.write_text(raw, encoding="utf8")
    assert ds.approved_documents(BATCH, config.parent) is None


def test_approval_optional_oversized_number_does_not_disable_case(config):
    raw = approval({"case": CASE, "support": None}).replace("null", "9" * 5000)
    config.write_text(raw, encoding="utf8")
    assert ds.approved_documents(BATCH, config.parent) == {"case": CASE}

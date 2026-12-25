"""The binary codecs stand alone and the export path still verifies reopened objects."""

from io import BytesIO
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

from docx import Document
import pytest
from rdkit import Chem

from markush import chemdraw
from markush.exports import cdx_codec, chemdraw_ole


def test_binary_round_trip_without_word_or_chemistry_stack():
    script = """
import sys
from markush.exports.cdx_codec import cdxml_to_cdx, verify_drawing
from markush.exports.chemdraw_ole import pack_chemdraw_ole, read_cdx_stream

xml = b'<CDXML id="1"><page id="2"/></CDXML>'
binary = cdxml_to_cdx(xml)
restored = read_cdx_stream(pack_chemdraw_ole(binary))
assert binary == restored
verify_drawing(restored, xml)
blocked = {"markush.exports.chemdraw", "markush.exports.word_objects", "docx", "rdkit", "fastapi"}
assert not blocked & sys.modules.keys(), sorted(blocked & sys.modules.keys())
"""
    subprocess.run([sys.executable, "-B", "-c", script], cwd=Path(__file__).parents[2], check=True)


def test_legacy_hooks_check_both_the_packed_and_the_reopened_fragment(monkeypatch):
    assert chemdraw.cdxml_to_cdx is cdx_codec.cdxml_to_cdx
    assert chemdraw.pack_chemdraw_ole is chemdraw_ole.pack_chemdraw_ole
    assert chemdraw.read_cdx_stream is chemdraw_ole.read_cdx_stream
    stream = Mock(wraps=chemdraw.read_cdx_stream)
    fragment = Mock(wraps=chemdraw.read_fragment)
    monkeypatch.setattr(chemdraw, "read_cdx_stream", stream)
    monkeypatch.setattr(chemdraw, "read_fragment", fragment)

    figures = chemdraw.EditableFigures()
    doc = Document()
    figures.draw(
        doc,
        Chem.MolFromSmiles("OC[*:1]"),
        320,
        180,
        1.8,
        substituent=True,
        paragraph=doc.add_paragraph(),
    )
    template = BytesIO()
    doc.save(template)
    result = figures.checked_embed(template.getvalue())
    assert stream.call_count == 2
    fragment.assert_called_once()
    chemdraw.verify_word(result, 1)
    assert stream.call_count == 3

    fragment.side_effect = chemdraw.DrawingIntegrityError("altered")
    with pytest.raises(chemdraw.DrawingIntegrityError, match="altered"):
        figures.checked_embed(template.getvalue())
    assert figures._sealed is None

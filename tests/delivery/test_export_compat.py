"""Runtime replacements on the legacy export module must reach both Word formats."""
from docx import Document
import pytest
from rdkit import Chem

from markush import chemdraw, export


@pytest.mark.parametrize("editable", [False, True], ids=["image", "chemdraw"])
def test_old_drawing_hook_reaches_word_previews_and_restores(monkeypatch, editable):
    draw = chemdraw.EditableFigures().draw if editable else export.add_structure_image
    mol = Chem.MolFromSmiles("CC")

    def fail(*args):
        raise export.DraftRenderingError("drawing probe")

    with monkeypatch.context() as override:
        override.setattr(export, "_draw_structure", fail)
        with pytest.raises(export.DraftRenderingError, match="drawing probe"):
            draw(Document(), mol, 120, 80, 1)
    assert draw(Document(), mol, 120, 80, 1) is not None

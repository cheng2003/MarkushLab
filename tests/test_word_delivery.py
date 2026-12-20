"""Format policy for system Word downloads, independent of installed desktop software."""
import pytest
from fastapi import HTTPException

from markush.export import DraftRenderingError
from markush.word_delivery import render_word, word_attachment


class Figures:
    draw = object()

    def embed(self, data):
        return b"objects:" + data


@pytest.mark.parametrize("editable,fallback,available,expected", [
    (False, False, False, "images"),
    (True, True, False, "images"),
    (True, False, False, None),
    (True, True, True, "chemdraw"),
    (True, False, True, "chemdraw"),
])
def test_receipt_tracks_actual_render(editable, fallback, available, expected):
    def render(title, *, draw=None):
        assert title == "synthetic"
        assert (draw is Figures.draw) == (expected == "chemdraw")
        return b"document"

    def download():
        return render_word(render, "synthetic", chemdraw=editable, image_fallback=fallback,
                           available=lambda: available, figure_factory=Figures)

    if not expected:
        with pytest.raises(HTTPException) as error:
            download()
        assert error.value.status_code == 409
        return
    data, mode = download()
    response = word_attachment(data, "sample", mode)
    assert response.headers["X-Markush-Word-Format"] == expected
    assert response.headers["Content-Disposition"] == "attachment; filename=sample.docx"
    assert data == (b"objects:document" if expected == "chemdraw" else b"document")


def test_failed_embedding_rerenders_only_when_requested_and_preserves_validation():
    class Broken(Figures):
        def embed(self, data):
            raise RuntimeError("internal failure")

    calls = []

    def render(*, draw=None):
        calls.append(draw)
        if not draw:
            raise DraftRenderingError("缺少正文结构图")
        return b"template"

    for fallback in (False, True):
        calls.clear()
        with pytest.raises(HTTPException) as error:
            render_word(render, chemdraw=True, image_fallback=fallback, available=lambda: True, figure_factory=Broken)
        assert error.value.status_code == 409
        assert error.value.detail == ("缺少正文结构图" if fallback else "ChemDraw Word 生成失败。")
        assert calls == ([Figures.draw, None] if fallback else [Figures.draw])

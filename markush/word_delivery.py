"""Word transport for system drafts. Manual selections have stricter format checks."""
import logging

from fastapi import HTTPException, Response

from .export import DraftRenderingError
from .cdx_audit import DrawingIntegrityError


def render_word(render, *args, chemdraw, image_fallback, available, figure_factory, **kwargs):
    """Only fall back when requested. Re-render images without the failed object collector."""
    if chemdraw:
        try:
            if not available():
                raise DraftRenderingError("当前无法生成包含可编辑 ChemDraw 对象的 Word。")
            figures = figure_factory()
            embed = getattr(figures, "checked_embed", figures.embed)
            return embed(render(*args, draw=figures.draw, **kwargs)), "chemdraw"
        except DrawingIntegrityError as exc:
            raise HTTPException(409, str(exc)) from exc
        except Exception as exc:
            if not image_fallback:
                if isinstance(exc, (ValueError, RuntimeError)):
                    raise HTTPException(409, str(exc) if isinstance(exc, ValueError) else "ChemDraw Word 生成失败。") from exc
                raise
            logging.getLogger(__name__).warning("ChemDraw export used the image fallback (%s).", type(exc).__name__)
    try:
        return render(*args, **kwargs), "images"
    except (DrawingIntegrityError, DraftRenderingError) as exc:
        raise HTTPException(409, str(exc)) from exc


def system_word(*args, chemdraw=False, image_fallback=False, **kwargs):
    from .chemdraw import EditableFigures, word_available
    from .export import draft_docx

    return render_word(draft_docx, *args, chemdraw=chemdraw, image_fallback=image_fallback,
                       available=word_available, figure_factory=EditableFigures, **kwargs)


def word_attachment(data, name, word_format):
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": f"attachment; filename={name}.docx",
                             "X-Markush-Word-Format": word_format})

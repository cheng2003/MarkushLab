"""HTTP adapter. Selection and validation are shared with offline design tools."""
from markush.errors import InvalidInput
from fastapi import Depends
from rdkit import rdBase

from markush.formulas.selection import (
    CanvasSelection, Choices, Index, StructurePin, preview_selection,
    selection_candidate as _candidate, split_selection as _split,
)


def install_selection(api, current):
    @api.post("/api/structure/selection")
    def select_scaffold(body: CanvasSelection, user=Depends(current)):
        try:
            with rdBase.BlockLogs():
                return preview_selection(body)
        except (RuntimeError, OverflowError, IndexError):
            raise InvalidInput("本机未能核对选区，请确认连接位置和立体标记后重试。") from None

"""Structural types shared by local trials and their optional adviser.

The complete local proposal also contains structures and ownership data.
Only the ranking inputs belong here. The adapter builds a smaller anonymous
payload explicitly, never by serializing this entire mapping.
"""

from collections.abc import Callable, Sequence
from typing import Literal, NotRequired, TypedDict


class NextMove(TypedDict):
    id: str
    operation: Literal["X", "R"]
    atom: NotRequired[int]
    bond: NotRequired[list[int]]


class RankingCandidate(TypedDict):
    id: str
    operation: str
    atoms: list[int]
    matched: list[str]
    ambiguous: list[str]
    gained: list[str]
    lost: list[str]
    fixed: int
    labels: list[str]
    lost_baseline: NotRequired[list[str]]
    unresolved: NotRequired[list[str]]
    boundary: NotRequired[list[list[int]]]
    x_atoms: NotRequired[list[int]]
    next_moves: NotRequired[list[NextMove]]


class VerifiedStep(TypedDict):
    turn: int
    previous: str
    action: str
    move: str
    gained: list[str]
    remaining: int


class Recommendation(TypedDict):
    action: str
    reason: str
    model: str
    next: str | None
    previous: NotRequired[str]
    gained: NotRequired[list[str]]
    trace: NotRequired[list[VerifiedStep]]
    stopped: NotRequired[str]
    followup_warning: NotRequired[str]


class Unavailable(TypedDict):
    warning: str


Advice = Recommendation | Unavailable
Chooser = Callable[[Sequence[RankingCandidate]], Advice]
BeforeSend = Callable[[], bool]

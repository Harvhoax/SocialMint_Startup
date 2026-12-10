"""Reel lifecycle state machine. Every transition is validated and logged."""

from enum import StrEnum


class ReelState(StrEnum):
    INGESTED = "ingested"
    ANALYZED = "analyzed"
    DRAFTED = "drafted"
    EDITOR_REVIEW = "editor_review"
    CLIENT_REVIEW = "client_review"
    CHANGES_REQUESTED = "changes_requested"
    APPROVED = "approved"
    SCHEDULED = "scheduled"
    PUBLISHED = "published"
    MEASURED = "measured"


S = ReelState
ALLOWED: dict[ReelState, frozenset[ReelState]] = {
    S.INGESTED: frozenset({S.ANALYZED}),
    S.ANALYZED: frozenset({S.DRAFTED}),
    S.DRAFTED: frozenset({S.EDITOR_REVIEW}),
    S.EDITOR_REVIEW: frozenset({S.CLIENT_REVIEW, S.DRAFTED}),
    S.CLIENT_REVIEW: frozenset({S.APPROVED, S.CHANGES_REQUESTED}),
    S.CHANGES_REQUESTED: frozenset({S.EDITOR_REVIEW}),
    S.APPROVED: frozenset({S.SCHEDULED, S.PUBLISHED}),
    S.SCHEDULED: frozenset({S.PUBLISHED, S.APPROVED}),
    S.PUBLISHED: frozenset({S.MEASURED}),
    S.MEASURED: frozenset(),
}


class InvalidTransition(ValueError):
    pass


def check_transition(current: ReelState, target: ReelState) -> None:
    if target not in ALLOWED[current]:
        raise InvalidTransition(f"Cannot move reel from {current} to {target}")

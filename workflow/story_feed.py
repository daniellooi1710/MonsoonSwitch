"""Synthetic dispatch evidence, in feed order. Minutes use Malaysia local time."""

from dataclasses import dataclass
from typing import Literal

from agent import IncidentDraft
from data.flood_story import story_messages


@dataclass(frozen=True)
class FeedMessage:
    id: str
    source: str
    text: str
    kind: Literal["question", "confirmation", "estimate"]
    reported_minute: int
    effective_minute: int
    hub: str
    gates: tuple[str, ...]
    access: Literal["open", "closed"] | None

    def access_draft(self, *, gate=None):
        if self.kind == "estimate":
            raise ValueError("An estimate cannot confirm access.")
        return IncidentDraft(hub_id=self.hub, gate_id=gate,
                             event_type="reopening" if self.access == "open" else "restriction",
                             access_direction="both", reported_minute=self.reported_minute,
                             effective_minute=self.effective_minute, evidence=self.text)


FLOOD_FEED = tuple(FeedMessage(**{**row, "gates": tuple(row["gates"])}) for row in story_messages(1439))


def ordered_feed(messages):
    """Retransmission of the same envelope is harmless. Conflicting evidence fails closed."""
    by_id = {}
    for msg in messages:
        if msg.id in by_id and by_id[msg.id] != msg:
            raise ValueError(f"Conflicting messages share ID {msg.id}.")
        by_id[msg.id] = msg
    rows = tuple(by_id.values())
    if [(row.kind, row.access) for row in rows] != [
        ("question", None), ("confirmation", "closed"), ("estimate", "open"), ("confirmation", "open"),
    ]:
        raise ValueError("Expected a report, closure confirmation, estimate and verified reopening.")
    if any(row.hub != "A" or set(row.gates) != ({"A-east"} if row.kind == "question" else {"A-east", "A-west"})
           for row in rows):
        raise ValueError("Story expects the A-east driver followed by depot-wide supervisor updates.")
    if any(type(t) is not int or not 0 <= t < 1440 for row in rows
           for t in (row.reported_minute, row.effective_minute)):
        raise ValueError("Feed times must be integer minutes within the operating day.")
    if any(a.reported_minute > b.reported_minute for a, b in zip(rows, rows[1:])):
        raise ValueError("Feed messages must be in reporting order.")
    if any(row.effective_minute > row.reported_minute for row in rows if row.kind != "estimate"):
        raise ValueError("Access confirmations must describe effective access.")
    return rows

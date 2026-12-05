"""Synthetic dispatch evidence, in feed order. Minutes use Malaysia local time."""

from dataclasses import dataclass
from typing import Literal

from agent import IncidentDraft


@dataclass(frozen=True)
class FeedMessage:
    id: str
    source: str
    text: str
    kind: Literal["question", "closure", "estimate", "reopening"]
    reported_minute: int
    effective_minute: int

    def access_draft(self, *, gate=None):
        if self.kind == "estimate":
            raise ValueError("An estimate cannot confirm access.")
        return IncidentDraft(hub_id="A", gate_id=gate,
                             event_type="reopening" if self.kind == "reopening" else "restriction",
                             access_direction="both", reported_minute=self.reported_minute,
                             effective_minute=self.effective_minute, evidence=self.text)


FLOOD_FEED = (
    FeedMessage("driver-a-east", "Driver at A-east",
                "Air banjir dah naik di pintu timur Depot A. Lori tak boleh lalu sini. "
                "Pintu barat saya tak pasti.", "question", 500, 500),
    FeedMessage("depot-a-closure", "Depot A dispatcher",
                "Disahkan, pintu timur dan barat Depot A ditutup. Lori tak boleh masuk atau keluar.",
                "closure", 500, 500),
    FeedMessage("depot-a-estimate", "Depot A dispatcher",
                "Anggaran boleh buka semula pukul 10 pagi. Tunggu pengesahan depot.",
                "estimate", 560, 600),
    FeedMessage("depot-a-reopening", "Depot A dispatcher",
                "Disahkan sekarang, kedua-dua pintu Depot A dibuka. Lori boleh masuk dan keluar.",
                "reopening", 635, 635),
)


def ordered_feed(messages):
    """Retransmission of the same envelope is harmless. Conflicting evidence fails closed."""
    by_id = {}
    for msg in messages:
        if msg.id in by_id and by_id[msg.id] != msg:
            raise ValueError(f"Conflicting messages share ID {msg.id}.")
        by_id[msg.id] = msg
    rows = tuple(by_id.values())
    if [row.kind for row in rows] != ["question", "closure", "estimate", "reopening"]:
        raise ValueError("Expected a report, closure confirmation, estimate and verified reopening.")
    if any(type(t) is not int or not 0 <= t < 1440 for row in rows
           for t in (row.reported_minute, row.effective_minute)):
        raise ValueError("Feed times must be integer minutes within the operating day.")
    if any(a.reported_minute > b.reported_minute for a, b in zip(rows, rows[1:])):
        raise ValueError("Feed messages must be in reporting order.")
    if any(row.effective_minute > row.reported_minute for row in rows if row.kind != "estimate"):
        raise ValueError("Access confirmations must describe effective access.")
    return rows

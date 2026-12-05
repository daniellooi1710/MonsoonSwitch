"""Dispatcher sample report for the workflow reopening rehearsal."""

from agent import IncidentDraft


def sample_reopening_draft() -> IncidentDraft:
    return IncidentDraft(
        hub_id="Hub A",
        event_type="reopening",
        access_direction="inbound",
        effective_minute=735,
        reported_minute=735,
        evidence="Akses masuk ke Hub A disahkan dibuka semula pada pukul 12:15 tengah hari.",
    )
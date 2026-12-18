"""Read-only selection of a Guide recording action from accepted evidence."""

from __future__ import annotations

from dataclasses import dataclass

from .normalization import DataState
from .recording_commands import MAX_LEAD, MIN_LEAD


@dataclass(frozen=True)
class RecordingAction:
    label: str = 'guide_record'
    enabled: bool = False
    job_id: str | None = None
    reason: str | None = None
    # Use the publication key to retire old native activations after a refresh.
    publication: tuple | None = None


def recording_action(event, jobs, now, *, create_allowed, owned=None):
    if event is None or not event.action_qualified or event.start <= now:
        return RecordingAction()
    lead = event.start - now
    eligible = bool(event.id and event.end is not None and 1 <= event.end - event.start <= 43200
                    and MIN_LEAD <= lead <= MAX_LEAD)
    if (jobs is None or jobs.loading or jobs.stale or jobs.updated_at is None
            or jobs.state not in (DataState.READY, DataState.EMPTY)):
        return RecordingAction(enabled=eligible, reason='guide_record_jobs_unavailable')
    publication = (id(jobs.items), jobs.updated_at)
    possible = []
    for job in jobs.items:
        if (job.start != event.start or (job.event_ids and event.id not in job.event_ids)
                or (job.candidates and event.channel not in job.candidates)):
            continue
        possible.append(job)
    if len(possible) > 1:
        return RecordingAction(enabled=True, reason='guide_record_ambiguous', publication=publication)
    if possible:
        job = possible[0]
        exact = job.event_ids == (event.id,) and (
            job.candidates == (event.channel,)
            or (not job.candidates and owned is not None and owned.owned_job_id == job.id
                and owned.owned_airing == (event.id, event.start) and owned.event == event))
        if exact:
            return RecordingAction('guide_cancel_rec', True, job.id, publication=publication)
        return RecordingAction(enabled=True, reason='guide_record_scope_unverified', publication=publication)
    return RecordingAction(enabled=eligible and create_allowed, publication=publication)

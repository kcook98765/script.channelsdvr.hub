"""Stable DVR tab copy."""

STATUS_MESSAGES = {'verified': 'dvr_series_verified', 'unsent': 'dvr_series_unsent'}

ROWS = (
    ('dvr_passes', 30960, 'Passes'),
    ('dvr_manage', 30961, 'Pass actions'),
    ('dvr_series_status', 30962, 'Pass status'),
    ('dvr_pass_state', 30963, 'Paused: {paused}; jobs reported: {jobs}'),
    ('dvr_pass_observed', 30964, 'Snapshot grants no control.'),
    ('dvr_pass_stale', 30965, 'Stale: refresh DVR data in Settings before editing.'),
    ('dvr_empty_passes', 30966, 'Last good read: no saved passes.'),
    ('dvr_pass_readonly', 30967, 'Read-only rule'),
    ('dvr_series_review', 30968, 'Series rule: recheck to manage.'),
    ('dvr_series_pending', 30969, 'Outcome unknown. Check Pass status in Settings. Do not retry.'),
    ('dvr_series_verified', 30985, 'Series result verified.'),
    ('dvr_pass_changed', 30986, 'Pass changed. Review refreshed list first.'),
    ('dvr_series_unsent', 30987, 'Intent cleared; not sent.'),
    ('dvr_pass_review_refresh', 30998, 'Pass review unavailable. Check the DVR connection and refresh DVR data in Settings.'),
    ('dvr_pass_review_unsupported', 30999, 'Pass Studio is read-only on this DVR build. Use the Channels web pass editor.'),
)

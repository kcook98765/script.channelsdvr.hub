"""Exact, read-only job/pass association for deliberate Guide review."""
from .dvr_write_controls import PASS_REMOVE
from .recording_commands import internal_jobs, public_jobs, text
from .recording_http import ChannelsRecordingClient
from .series_http import SeriesHTTP
from .series_manager_models import rule_rows
from .series_models import pass_family
from .ui_menu import command
from .ui_modal import dialog_for


def _job_airs(row, event):
    details = row.get('Airing')
    return (type(details) is dict and details.get('ProgramID') == event.id
            and type(details.get('Time')) is int and details.get('Time') == event.start)


def _public_job_airs(row, event):
    item = row.get('item')
    return (type(item) is dict and item.get('program_id') == event.id
            and type(row.get('start_time')) is int and row.get('start_time') == event.start)


def _source_exact(row, event, unique_number):
    airing = row['Airing']
    source = airing.get('DeviceID')
    channel = airing.get('ChannelID')
    if source is not None or channel is not None:
        return source == event.channel.source_id and channel == event.channel.channel_id
    return bool(unique_number and row.get('Channels') == [unique_number]
                and airing.get('Channel', unique_number) == unique_number)


def related_series_rule(recording, series, event, unique_number, now):
    """Return a RuleRow for review only, never an authority to modify it."""
    if event is None or event.start <= now:
        return None
    first = recording.verify_status()
    actual = series.verify_status()
    if type(first) is not dict or first.get('version') != actual:
        return None
    inside = internal_jobs(recording.jobs())
    public = public_jobs(recording.public_jobs())
    if set(inside) != set(public):
        return None
    candidates = tuple(iden for iden,row in inside.items() if _job_airs(row,event))
    if len(candidates) != 1:
        return None
    ident = candidates[0]
    if not _source_exact(inside[ident], event, unique_number) or not _public_job_airs(public[ident], event):
        return None
    rule_id = text(inside[ident].get('RuleID'))
    detail = recording.job_detail(ident)
    public_detail = recording.public_job_detail(ident)
    if (type(detail) is not dict or detail.get('ID') != ident or not _job_airs(detail,event)
            or not _source_exact(detail,event,unique_number) or detail.get('RuleID') != rule_id
            or type(public_detail) is not dict or public_detail.get('id') != ident
            or not _public_job_airs(public_detail,event)):
        return None
    if any(isinstance(obj,dict) and obj.get(k,rule_id) != rule_id
           for obj in (public[ident], public_detail, public[ident].get('item'), public_detail.get('item'))
           for k in ('RuleID','rule_id')):
        return None
    rows = tuple(row for row in rule_rows(series.rules()) if row.key == rule_id)
    if len(rows) != 1 or not rows[0].supported or pass_family(rows[0].payload()) != 'series':
        return None
    row = rows[0]
    exact = rule_rows([series.rule_detail(rule_id)])
    return row if exact == rows else None


def _read(config, event, number, now):
    record = ChannelsRecordingClient(config.origin, namespace=config.namespace,
        expected_version=config.expected_version, timeout=2, request_budget=5)
    return related_series_rule(record, SeriesHTTP(config), event, number, now)


def review_pass_cancellation(w, gui, event, action, config):
    """Safe bridge into the existing exact pass review; no Skip wire endpoint."""
    if (config is None or event is None or event.facts.kind != 'series'
            or not w.dvr_write_allowed(PASS_REMOVE) or
            (action.job_id is None and action.reason != 'guide_record_scope_unverified')):
        return False
    product = w.guide.current_product
    anchor = w._chrome.selection
    session = w._live_session
    if product is None or anchor is None or session is None:
        return False
    ids = [ch for ch in product.channels if ch.key == event.channel]
    number = ids[0].number if len(ids) == 1 and sum(ch.number == ids[0].number for ch in product.channels) == 1 else None
    def source_current():
        return w._live_session is session and w._recording_ui._current_config() == config
    def current():
        return (source_current() and w._owns_playback_foreground()
                and w._chrome.selection_current(anchor) and w.selected_indexed_event() is event
                and w._recording_ui.pane_action(event) == action and w.dvr_write_allowed(PASS_REMOVE))
    now = w.utc_now()
    row = w._library_actions._read(w, lambda _: _read(config,event,number,now))
    if row is None or not current():
        return False
    dialog = dialog_for(w, gui)
    options = (('episode', w.t('guide_skip_this_airing')), ('pass', w.t('guide_cancel_entire_pass')))
    answer = command(options, dialog.select(w.t('cancel_question'), [label for _,label in options], preselect=0))
    if not current():
        return True
    if answer == 'episode':
        dialog.ok(w.t('guide_skip_this_airing'), w.t('guide_skip_channels_help'))
    elif answer == 'pass':
        def finished(_result):
            if source_current():
                w._paint_pending = True
        w._series_manager(gui).request_dvr(row, current, finished, source_current=source_current)
    return True

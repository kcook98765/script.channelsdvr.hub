"""Read-only bounded DVR checks and a cancellable Kodi report."""
from queue import Empty, Queue
from threading import Event, Thread
from time import monotonic, time

from .dashboard_http import DashboardStatusReadClient
from .metadata_http import ChannelsMetadataClient
from .metadata_models import public_channels, guide_window
from .normalization import DataState
from .recording_commands import public_jobs
from .ui_modal import dialog_for, modal_input

CHECKS = ('server', 'dvr', 'activity', 'sources', 'passes', 'lineup', 'guide', 'jobs')
NOT_TESTED = ('reception', 'external')


def _metadata(c):
    return ChannelsMetadataClient(c.origin, namespace=c.namespace, expected_version=c.expected_version,
                                  timeout=2, request_budget=4)


def collect(config, cancelled, update, *, dashboard=DashboardStatusReadClient,
            metadata=_metadata, wall=time):
    """No remote object leaves this worker; only named, tri-state results."""
    states = dict.fromkeys(CHECKS, 'skip')

    def observed(name, result):
        states[name] = result
        update(name, result)

    def resource(name, value):
        fields = dict(value or ())
        verdict = ('fail' if value is None else 'skip' if (
            (name == 'dvr' and fields.get('storage') is None)
            or (name == 'activity' and fields.get('streams') is None
                and fields.get('recordings') is None)
        ) else 'pass')
        observed(name, verdict)

    try:
        sample = dashboard(config, cancelled).read(progress=resource)
    except Exception:
        sample = None
    if cancelled():
        return ()
    if sample is None or sample.coherent is not True:
        states = dict.fromkeys(CHECKS, 'skip')
        observed('server', 'fail')
        return tuple(states.items())
    try:
        client = metadata(config)
        version = client.verify_status()['version']
        if version != sample.version:
            raise ValueError('changed version')
    except Exception:
        states = dict.fromkeys(CHECKS, 'skip')
        observed('server', 'fail')
        return tuple(states.items())

    stations = ()
    if not cancelled():
        try:
            batch = public_channels(client.public_channels(), config.namespace)
            stations = batch.items
            observed('lineup', 'fail' if batch.state not in (DataState.READY, DataState.EMPTY) else 'pass')
        except Exception:
            observed('lineup', 'fail')
    if stations and not cancelled():
        try:
            start = int(wall()) // 1800 * 1800
            batch = guide_window(client.guide_window(start, 1800), stations, config.namespace, start)
            observed('guide', 'fail' if batch.state not in (DataState.READY, DataState.EMPTY) else 'pass' if batch.items else 'skip')
        except Exception:
            observed('guide', 'fail')
    if not cancelled():
        try:
            public_jobs(client.scheduled_jobs())
            observed('jobs', 'pass')
        except Exception:
            observed('jobs', 'fail')
    return () if cancelled() else tuple(states.items())


class HealthRun:
    def __init__(self, config):
        self.cancel = Event()
        self.messages = Queue(maxsize=len(CHECKS)+2)

        def run():
            try:
                result = collect(config, self.cancel.is_set, lambda *status: self.messages.put_nowait(status))
            except Exception:
                result = tuple((name, 'fail' if name == 'server' else 'skip') for name in CHECKS)
            self.messages.put_nowait(result)

        self.thread = Thread(target=run, name='channels-health-read', daemon=True)


def show(w, gui):
    w._dispatcher.assert_owner()
    heading = w.t('dvr_health')
    dialog = dialog_for(w, gui)
    config = w._recording_ui._current_config()
    if config is None:
        dialog.ok(heading, w.t('connect_first'))
        return
    old_run = getattr(w, '_dvr_health_run', None)
    if old_run is not None and old_run.thread.is_alive():
        dialog.ok(heading, w.t('pending_operation'))
        return
    run = w._dvr_health_run = HealthRun(config)
    progress = gui.DialogProgress()
    deadline = monotonic() + 39
    result = None

    def line(name, status):
        return w.t('dvr_health_row', label=w.t('dvr_health_' + name), result=w.t('dvr_health_' + status))

    with modal_input(w):
        try:
            progress.create(heading, w.t('dvr_health_working'))
            run.thread.start()
            seen = {}
            while not progress.iscanceled() and monotonic() < deadline:
                try:
                    message = run.messages.get(timeout=.15)
                except Empty:
                    continue
                if not message or isinstance(message[0], tuple):
                    result = message
                    break
                name, status = message
                seen[name] = status
                progress.update(len(seen)*100//len(CHECKS), '\n'.join(line(k, seen[k]) for k in tuple(seen)[-3:]))
        finally:
            run.cancel.set()
            progress.close()
    if not w._owns_input() or w._recording_ui._current_config() != config:
        return
    if result:
        rows = (*result, *((key, 'skip') for key in NOT_TESTED))
        dialog.textviewer(heading, '\n'.join(line(*row) for row in rows) + '\n\n' + w.t('dvr_health_limit'))
    elif monotonic() >= deadline:
        dialog.ok(heading, w.t('dvr_health_timeout'))

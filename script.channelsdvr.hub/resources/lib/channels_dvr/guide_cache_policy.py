"""Owner-side policy for the standard cache. Neither SDK file I/O nor HTTP here."""
from .guide_archive_page import ArchiveSource
from .guide_disk_cache import browse_until, guide_days
from .guide_limits import SLOT, refresh_interval


def archive_source(runtime, config):
    w=runtime.window
    session=getattr(w,'_live_session',None)
    if not runtime.standard_cache or config is None or session is None or not session.actual_version:
        return None
    if runtime._disk_profile is None:
        try:
            runtime._disk_profile=w._recording_ui._programme_profile()
        except (AttributeError,RuntimeError,ValueError):
            return None
    return ArchiveSource(runtime._disk_profile,session.actual_version,w.repository.channels,
                         w.utc_now(),guide_days(w.get_setting('guide_cache_days')),True)


def warm(runtime, tick):
    w=runtime.window
    if not runtime.standard_cache or tick<runtime._next_disk_check:
        return
    runtime._next_disk_check=tick+1
    config=w._recording_ui._current_config() if not w._closed and w._live_session is not None else None
    source=archive_source(runtime,config)
    if source is None:
        runtime._disk_cache.tick(tick,None,None,0,0)
        return
    if (not runtime.ready or runtime.context is not None or not w._metadata_loader.work_quiet
            or w.view not in ('Guide','Dashboard') or not w._owns_input()
            or w._route.parent is not None or tick-runtime._last_input<3
            or (w.view=='Guide' and w._chrome.guide_region!='grid')):
        runtime._disk_cache.cancel()
        return
    runtime._disk_cache.tick(tick,config,source.profile,source.now,
                            refresh_interval(w.get_setting('guide_refresh_hours')),source.days)


def time_range(runtime):
    source=archive_source(runtime,getattr(runtime.window,'_development_config',None))
    if source is None:
        return None
    return source.now-source.now%SLOT,browse_until(source.now,source.days)


def request_page(runtime, start, focus):
    bounds=time_range(runtime)
    if bounds is None or not bounds[0]<=focus<bounds[1]:
        return False
    runtime.request(max(bounds[0],start),focus=focus,background=True,prefer_cache=True)
    return True

"""Worker-only bridge from local preview rows to a bounded Guide index."""
from .guide_disk_cache import BLOCK, GuideDiskCache, cache_scope
from .models import Event
from .python_compat import dataclass


@dataclass(frozen=True)
class ArchiveSource:
    profile: str
    version: str
    channels: tuple
    now: int


def read_page(config, source, start, check):
    """A complete window or a miss. These DTOs are display-only."""
    stop = start + BLOCK
    keys = { (c.key.source_id, c.key.channel_id): c.key for c in source.channels }
    if not keys:
        return None
    scope = cache_scope(config, {'identity_verified': True, 'version': source.version}, keys.values())
    cache = GuideDiskCache(source.profile)
    rows = cache.page(scope, start, stop, source.now, check)
    if rows is None:
        return None
    events=[]
    for i, (device, channel, program, begin, end, title, description) in enumerate(rows):
        if i % 128 == 0:
            check()
        key = keys.get((device,channel))
        if key is not None:
            events.append(Event(program,key,begin,end,title,description))
    return tuple(events), (start, stop)


def adopt_archive(self, result, context):
    """Owner admission for browse-only data; never call LiveDataSession.apply."""
    from .guide_index import matches_input
    from .live_loader import RetirementBundle
    w = self.window
    src = result.index_source
    page = result.index_product
    if (context is not None and context.archive is result.archive and src is not None and page is not None
            and self._same_context(context) and w._metadata_loader.owns_result(result, context.receipt)
            and w._recording_ui._current_config() == context.config
            and result.archive.channels is w.repository.channels
            and w._live_session.actual_version == result.archive.version
            and self._archive_source(context.config) is not None
            and matches_input(page, src)):
        anchor = self._staged_anchor(context, src.horizon)
        if anchor is not None:
            w._intended_anchor = anchor
            return self._adopt(result, page, src)
    token = w._metadata_loader.offer_retirement(RetirementBundle(result=result))
    if token is not None:
        self.result = self.context = None
        self._needs_prepare = False
        w._metadata_loader.commit_retirement(token)
    return False

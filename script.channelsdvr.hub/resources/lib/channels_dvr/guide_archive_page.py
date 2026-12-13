"""Worker-only bridge from local preview rows to a bounded Guide index."""
from .artwork_refs import cache_poster_reference
from .guide_disk_cache import BLOCK, MAX_DAYS, GuideDiskCache, browse_until, cache_scope
from .models import Event
from .python_compat import dataclass


@dataclass(frozen=True)
class ArchiveSource:
    profile: str
    version: str
    channels: tuple
    now: int
    days: int = MAX_DAYS
    cache_only: bool = False


def read_page(config, source, start, check):
    """A complete window or a miss. These DTOs are display-only."""
    stop = min(start + BLOCK, browse_until(source.now,source.days))
    if stop <= start:
        return None
    keys = { (c.key.source_id, c.key.channel_id): c.key for c in source.channels }
    if not keys:
        return None
    scope = cache_scope(config, {'identity_verified': True, 'version': source.version}, keys.values())
    cache = GuideDiskCache(source.profile,source.days)
    rows = cache.page(scope, start, stop, source.now, check, include_art=True)
    if rows is None:
        return None
    events=[]
    for i, (device, channel, program, begin, end, title, description, poster) in enumerate(rows):
        if i % 128 == 0:
            check()
        key = keys.get((device,channel))
        if key is not None:
            events.append(Event(program,key,begin,end,title,description,
                                archive_art=cache_poster_reference(poster)))
    return tuple(events), (start, stop)


def adopt_archive(self, result, context):
    """Owner admission for browse-only data; never call LiveDataSession.apply."""
    from .guide_index import matches_input
    from .live_loader import RetirementBundle
    w = self.window
    src = result.index_source
    page = result.index_product
    current = self._archive_source(context.config) if context is not None else None
    if (context is not None and context.archive is result.archive and src is not None and page is not None
            and self._same_context(context) and w._metadata_loader.owns_result(result, context.receipt)
            and w._recording_ui._current_config() == context.config
            and result.archive.channels is w.repository.channels
            and w._live_session.actual_version == result.archive.version
            and current is not None and current.days == result.archive.days
            and matches_input(page, src)):
        if context.viewport_scroll:
            # A rapid reversal or burst may already have passed this result.
            if src.horizon[0] <= w.guide.viewport < src.horizon[1]:
                return self._adopt(result, page, src)
        else:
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


def fill_page(config, source, start, make_client, check):
    from .guide_cache_refresh import refresh_one
    end = min(start+BLOCK,browse_until(source.now,source.days))
    cache = GuideDiskCache(source.profile,source.days)
    if start>=end:
        return None
    for block in range(start-start%BLOCK,end,BLOCK):
        check()
        refresh_one(cache,config,make_client(config),source.now,check=check,preferred=block)
    return read_page(config,source,start,check)

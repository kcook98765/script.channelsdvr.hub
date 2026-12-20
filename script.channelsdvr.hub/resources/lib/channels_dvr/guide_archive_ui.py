"""Explicit local-only Guide lookups; never create actionable programme rows."""
from threading import Event, Thread
from time import monotonic

from .guide_disk_cache import GuideDiskCache, browse_until, cache_scope
from .guide_limits import SLOT
from .pass_browser import display_text
from .ui_modal import dialog_for, modal_input


def archive_binding(w):
    try:
        config = w._recording_ui._current_config()
        source = w._guide_runtime._archive_source(config)
        return (config, source) if source is not None else None
    except (AttributeError, RuntimeError, ValueError):
        return None


def _same_binding(w, capture, view, route, selected):
    current = archive_binding(w)
    if current is None or w.view != view or w._route is not route or not w._owns_input():
        return False
    (config, source), (live, live_source) = capture, current
    return (live == config and source.profile == live_source.profile and source.version == live_source.version
            and source.channels is live_source.channels and source.days == live_source.days
            and (selected is None or w.selected_indexed_event() is selected))


def show_saved_guide(w, gui, selected=None):
    capture = archive_binding(w)
    if capture is None or (selected is not None and w.selected_indexed_event() is not selected):
        return
    view, route = w.view, w._route
    heading = w.t('guide_archive_other' if selected is not None else 'guide_archive_search')
    dialog = dialog_for(w,gui)
    text = (selected.title if selected is not None else dialog.input(
        w.t('search_input'), defaultt=getattr(w,'search_query',''), type=gui.INPUT_ALPHANUM))
    text = text.strip() if isinstance(text,str) else ''
    if not text or not _same_binding(w,capture,view,route,selected):
        return
    # Other Times may have a long provider title; better to show insufficient match
    # than silently truncate it and call the result exact.
    if len(text)>128:
        dialog.ok(heading,w.t('search_limit'))
        return
    config, source = capture
    only = None if selected is None else (
        selected.channel.source_id,selected.channel.channel_id,selected.id,selected.start)
    # Capture plain objects only. No Kodi APIs run on the archive worker.
    done, stop = Event(), Event()
    outputs=[]
    if getattr(w,'_guide_archive_lookup',None) is not None and not w._guide_archive_lookup.is_set():
        return
    w._guide_archive_lookup=done
    def query():
        try:
            scope=cache_scope(config,{'identity_verified':True,'version':source.version},
                              (c.key for c in source.channels))
            store=GuideDiskCache(source.profile,source.days)
            result=store.search_with_coverage(scope,text,source.now,32,same=only,interrupted=stop.is_set,
                                              fill_slots=True)
            if not stop.is_set():
                outputs.append(result)
        except Exception:
            pass
        finally:
            done.set()
    with modal_input(w):
        progress=None
        try:
            Thread(target=query,name='channels-saved-guide-search',daemon=True).start()
            if not done.wait(.12):
                progress=gui.DialogProgress()
                progress.create(heading,w.t('guide_archive_searching'))
                limit=monotonic()+3
                while not done.wait(.08):
                    if progress.iscanceled():
                        stop.set()
                        return
                    if monotonic()>=limit:
                        stop.set()
                        break
        except (AttributeError,RuntimeError):
            stop.set()
        finally:
            if progress is not None:
                progress.close()
    if not _same_binding(w,capture,view,route,selected):
        return
    if stop.is_set() or not outputs:
        dialog.ok(heading,w.t('guide_archive_unavailable'))
        return
    rows, more, count=outputs[0]
    names={(c.key.source_id,c.key.channel_id):c.number+' '+c.name for c in source.channels}
    first, last = source.now-source.now%SLOT, browse_until(source.now,source.days)
    lines=[w.t('guide_archive_slots',count=count,total=(last-first)//SLOT)]
    if selected is not None:
        lines.append(w.t('guide_archive_exact'))
    if more:
        lines.append(w.t('guide_archive_more',count=len(rows)))
    lines.append('')
    for device,channel,_program,start,_end,title in rows:
        name=display_text(names.get((device,channel),''),150,w.strings) or w.t('unknown')
        name_title=display_text(title,150,w.strings) or w.t('unknown')
        lines.append(f'{w.time_display.stamp(start)}  ·  {name}  ·  {name_title}')
    if not rows:
        lines.append(w.t('guide_archive_none'))
    dialog.textviewer(heading,'\n'.join(lines))

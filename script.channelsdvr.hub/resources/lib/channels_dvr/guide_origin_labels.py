"""Optional imported display labels, never DVR identity or playback routing."""
from functools import lru_cache
import json
import re
from types import MappingProxyType

from .guide_source_filter import _server
from .source_labels import clean_source_name

SETTING = "hub_guide_origin_labels"
MAX_BYTES = 64 * 1024
MAX_ROWS = 750
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_EMPTY = MappingProxyType({})


def _object(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("duplicate field")
        result[k] = v
    return result


def _id(v):
    return type(v) is str and _ID.fullmatch(v) is not None


def _parse(raw):
    if type(raw) is not str or not 0 < len(raw.encode("utf-8")) <= MAX_BYTES:
        raise ValueError("label map size")
    return json.loads(raw, object_pairs_hook=_object)


def _manifest(obj):
    if (type(obj) is not dict or set(obj) != {"schema","lineup","channels"}
            or type(obj["schema"]) is not int or obj["schema"] != 1 or not _id(obj["lineup"])
            or type(obj["channels"]) is not list or not 0 < len(obj["channels"]) <= MAX_ROWS):
        raise ValueError("label map shape")
    result, seen = {}, set()
    for row in obj["channels"]:
        if (type(row) is not dict or set(row) != {"id","number","label"} or not _id(row["id"])
                or not _id(row["number"]) or row["id"] in seen):
            raise ValueError("label map row")
        label = clean_source_name(row["label"], obj["lineup"])
        if not label or any(c in label for c in "/\\@|?#"):
            raise ValueError("invalid display label")
        seen.add(row["id"])
        result[(obj["lineup"],row["id"],row["number"])] = label
    return result


def prepare(raw, config, catalog):
    obj = _parse(raw)
    identities = _manifest(obj)
    # Never accept a file for a different lineup or a changed alias. A later
    # lineup change simply leaves those unmatched rows on their native label.
    listed = {(c.key.source_id,c.key.channel_id,c.number) for c in catalog if c.key.namespace==config.namespace}
    if not set(identities) <= listed:
        raise ValueError("label map does not match connected lineup")
    stored = json.dumps({"server":_server(config),"map":obj},ensure_ascii=False,separators=(",",":"))
    if len(stored.encode("utf-8"))>MAX_BYTES:
        raise ValueError("stored label map size")
    return stored, len(identities)


@lru_cache(maxsize=3)
def _labels(raw, server):
    try:
        obj = _parse(raw)
        if type(obj) is dict and set(obj)=={"server","map"} and obj["server"]==server:
            return MappingProxyType(_manifest(obj["map"]))
    except (ValueError, RecursionError):
        pass
    return _EMPTY


def labels_for(raw, config):
    if config is None or type(raw) is not str or not raw or len(raw)>MAX_BYTES:
        return _EMPTY
    return _labels(raw,_server(config))


def label_for(labels, channel):
    return labels.get((channel.key.source_id,channel.key.channel_id,channel.number))


def manage(window, gui):
    import xbmcvfs  # Kodi-only picker/file read, not a dependency of parsing.
    from .ui_modal import dialog_for, modal_call

    runtime, guide, config = window._guide_runtime, window.guide, window._development_config
    route, layout = window._route, window._chrome.layout

    def current():
        return (config is not None and not window._closed and window._route is route
                and window._chrome.layout is layout and window.guide is guide
                and runtime.ready and window._owns_input() and window._development_blocked is None
                and window.get_setting("development_metadata_enabled") is True and window._saved_config()==config)

    if not current():
        return
    raw = window.get_setting(SETTING)
    dialog = dialog_for(window,gui)
    title = window.t("guide_origin_labels")
    existing = labels_for(raw,config)
    entries = [window.t("guide_origin_import")] + ([window.t("guide_origin_clear")] if existing else [])
    selected = dialog.select(title,entries)
    if not current() or window.get_setting(SETTING)!=raw:
        return
    if selected==1 and existing:
        if window.save_guide_origin_labels(""):
            dialog.ok(title,window.t("guide_origin_cleared"))
        else:
            dialog.ok(title,window.t("guide_origin_error"))
        return
    if selected!=0:
        return
    path = modal_call(window,gui.Dialog().browseSingle,1,title,"files",".json")
    if not path or not current() or window.get_setting(SETTING)!=raw:
        return
    try:
        if not (type(path) is str and len(path)<=4096 and path.lower().endswith(".json")
                and not any(ord(c)<32 or c in "|?#" for c in path)
                and re.match(r"^(?:/(?!/)|[A-Za-z]:[/\\]|special://|smb://|nfs://)",path)):
            raise ValueError("unsupported path")
        handle = xbmcvfs.File(path,"r")
        try:
            data = handle.readBytes(MAX_BYTES+1)
        finally:
            handle.close()
        if not 0 < len(data)<=MAX_BYTES:
            raise ValueError("label map unreadable")
        stored,count = prepare(data.decode("utf-8-sig"),config,guide.repository.channels)
        if not current() or window.get_setting(SETTING)!=raw:
            return
        if not window.save_guide_origin_labels(stored):
            raise ValueError("label map save")
    except (ValueError, OSError, RuntimeError, RecursionError):
        dialog.ok(title,window.t("guide_origin_error"))
        return
    dialog.ok(title,window.t("guide_origin_saved",count=count))

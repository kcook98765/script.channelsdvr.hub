"""Kodi native player adapter. All SDK work is owner-only.

Callbacks only enqueue bounded plain events. Playing-item and locator readbacks
are passive observations. Never control media.
"""

from __future__ import annotations

from collections import deque
from enum import Enum
from threading import Lock

import xbmc
import xbmcgui

from .live_inputstreams import ADAPTIVE_ID, FFMPEGDIRECT_ID
from .playback_descriptors import HLS_PLAYERS, LIVE_STREAM_FORMATS


_ATTEMPT_PROPERTY = 'ChannelsDvrHub.PlaybackAttempt'


class RecordingReadback(str, Enum):
    EXACT_VIDEO = 'recording_exact_video'
    HANDOFF_ITEM = 'recording_handoff_item_observed'
    IDLE = 'recording_player_idle'
    OTHER_ACTIVE = 'recording_other_active'
    UNKNOWN = 'recording_readback_unknown'


class NativePlayer:
    def __init__(self, assert_owner):
        assert_owner()
        self._owner = assert_owner
        self._events: deque[tuple[str, str]] = deque(maxlen=32)
        self._lock = Lock()
        self._closed = False
        self._dispatch_attempted = False
        self._descriptor = None
        self._player = None
        self._observed_handoff = False
        self._retired_handoff = False

    def handoff(self, descriptor, *, admit=lambda: True, windowed: bool = False,
                timeshift: bool = False, kodi_major: int | None = None) -> bool | None:
        """False if refused, True if sent, None if SDK send outcome is unknown."""
        self._owner()
        if self._closed or self._dispatch_attempted:
            return False
        adapter = self
        token = descriptor.attempt

        class Observer(xbmc.Player):
            def onAVStarted(self):
                adapter._enqueue(token, 'av_started')

            def onPlayBackStopped(self):
                adapter._enqueue(token, 'stopped')

            def onPlayBackEnded(self):
                adapter._enqueue(token, 'ended')

            def onPlayBackError(self):
                adapter._enqueue(token, 'error')

        selection = descriptor.selection
        live = selection.kind == 'live'
        hls = live and selection.live_format == 'hls'
        if hls and (type(selection.live_hls_player) is not str or selection.live_hls_player not in HLS_PLAYERS
                    or timeshift is not False or descriptor.source_pinned is not True
                    or descriptor.mime != LIVE_STREAM_FORMATS['hls'].mime):
            return False
        if selection.uses_adaptive:
            if type(kodi_major) is not int or kodi_major < 19:
                return False
        elif kodi_major is not None:
            return False
        if timeshift and (timeshift is not True or not live or descriptor.selection.live_format != 'ts'
                          or descriptor.selection.live_timeshift is not True
                          or descriptor.mime != LIVE_STREAM_FORMATS['ts'].mime):
            return False
        label = descriptor.resolved_label if live else descriptor.selection.title
        if type(label) is not str or not label:
            return False
        item = xbmcgui.ListItem(label=label, offscreen=True)
        item.setPath(descriptor.url)
        item.setMimeType(descriptor.mime)
        item.setContentLookup(False)
        offset = descriptor.start_offset
        if (type(offset) is not int or offset < 0 or type(descriptor.selection.resume) is not bool
                or (descriptor.selection.resume and (live or offset == 0))
                or (not descriptor.selection.resume and offset != 0)):
            return False
        item.setProperty('StartOffset', str(offset))
        item.setProperty(_ATTEMPT_PROPERTY, token)
        if selection.uses_adaptive:
            item.setProperty('inputstream', ADAPTIVE_ID)
            if kodi_major in (19, 20):
                item.setProperty(ADAPTIVE_ID + '.manifest_type', 'hls')
            if selection.live_hls_start_oldest is True:
                item.setProperty('inputstream.adaptive.play_timeshift_buffer', 'true')
        elif timeshift:
            item.setProperty('inputstream', FFMPEGDIRECT_ID)
            item.setProperty(FFMPEGDIRECT_ID + '.is_realtime_stream', 'true')
            item.setProperty(FFMPEGDIRECT_ID + '.stream_mode', 'timeshift')
        if descriptor.art and not live:
            item.setArt(dict(descriptor.art))
        player = Observer()
        if admit() is not True:  # atomic plain-state admission AFTER SDK item preparation
            return False
        # Script context: exactly one API, no plugin handle/resolver/builtin.
        self._dispatch_attempted = True  # do not repeat an ambiguous send if the SDK raises
        self._descriptor, self._player = descriptor, player
        try:
            player.play(descriptor.url, item, windowed=windowed is True)
        except Exception:
            # Kodi may already have accepted the async message. Retain only the
            # same owner-scoped readback and never emit the SDK exception text.
            return None
        return True  # handed off, NOT AV/audio/seek/stop acceptance

    def _enqueue(self, token, kind):
        with self._lock:
            if not self._closed:
                self._events.append((token, kind))

    def recording_readback(self) -> RecordingReadback | None:
        """Owner checkpoint after an admitted recording send; no locator leaves here."""
        self._owner()
        descriptor, player = self._descriptor, self._player
        if descriptor is None or descriptor.selection.kind != 'recording' or player is None:
            return None
        return self._readback()

    def _readback(self):
        result = self._sample()
        if result is RecordingReadback.HANDOFF_ITEM:
            if self._retired_handoff:
                return RecordingReadback.OTHER_ACTIVE
            self._observed_handoff = True
        elif self._observed_handoff and result in (RecordingReadback.IDLE, RecordingReadback.OTHER_ACTIVE):
            self._retired_handoff = True
        return result

    def _sample(self):
        descriptor, player = self._descriptor, self._player
        if descriptor is None or player is None:
            return RecordingReadback.UNKNOWN
        try:
            playing = player.isPlaying()
            if playing is False:
                if (player.isPlayingVideo() is False and player.isPlayingAudio() is False
                        and player.isPlaying() is False):
                    return RecordingReadback.IDLE
                return RecordingReadback.UNKNOWN
            if playing is not True or player.isExternalPlayer() is not False:
                return RecordingReadback.UNKNOWN
            video = player.isPlayingVideo()
            if type(video) is not bool or (not video and player.isPlayingAudio() is not True):
                return RecordingReadback.UNKNOWN
            get_item = getattr(player, 'getPlayingItem', None)
            token = get_item().getProperty(_ATTEMPT_PROPERTY) if video and callable(get_item) else None
            locator = player.getPlayingFile()
            if type(locator) is not str or not locator:
                return RecordingReadback.UNKNOWN
            confirmed_locator = player.getPlayingFile()
            if video and callable(get_item):
                if type(token) is not str or get_item().getProperty(_ATTEMPT_PROPERTY) != token:
                    return RecordingReadback.UNKNOWN
            if (type(confirmed_locator) is not str or confirmed_locator != locator
                    or player.isPlayingVideo() is not video
                    or (not video and player.isPlayingAudio() is not True)
                    or player.isExternalPlayer() is not False or player.isPlaying() is not True):
                return RecordingReadback.UNKNOWN
            if video and locator == descriptor.url:
                if token is None:
                    # Matrix only supports a passive exact-locator observation.
                    return RecordingReadback.EXACT_VIDEO
                if token and token == descriptor.attempt:
                    return RecordingReadback.HANDOFF_ITEM
            return RecordingReadback.OTHER_ACTIVE
        except Exception:
            return RecordingReadback.UNKNOWN  # do not expose SDK exception text

    def poll(self):
        self._owner()
        with self._lock:
            events = tuple(self._events)
            self._events.clear()
        descriptor = self._descriptor
        accepted = []
        sampled = False
        for token, kind in events:
            if descriptor is None or token != descriptor.attempt:
                continue
            if kind == 'av_started':
                if not sampled:
                    sampled = True
                    result = self._readback()
                    if result is RecordingReadback.HANDOFF_ITEM:
                        accepted.append('av_started' if descriptor.selection.kind == 'live' else 'av_started_observed')
                    elif result is RecordingReadback.EXACT_VIDEO and descriptor.selection.kind == 'recording':
                        accepted.append('av_started_observed')
            else:
                # Terminal callbacks are advisory: Kodi's global callbacks cannot
                # prove which URL stopped/errored. No popup or playback operation.
                accepted.append(kind + '_observed')
        return tuple(accepted)

    def close(self):
        self._owner()
        with self._lock:
            self._closed = True
            self._events.clear()
        self._descriptor = None
        self._player = None

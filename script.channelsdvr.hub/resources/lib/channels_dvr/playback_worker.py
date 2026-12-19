"""One serial read worker with a latest-pending slot. Close signals, never joins."""

from __future__ import annotations

from dataclasses import dataclass, replace
from functools import partial
from threading import Condition, Thread

from .playback_descriptors import PlaybackDescriptor, PlaybackError, PlaybackSelection
from .playback_http import PlaybackMetadataClient
from .recording_files import probe_recording


@dataclass(frozen=True)
class PlaybackResult:
    selection: PlaybackSelection
    attempt: str
    descriptor: PlaybackDescriptor | None = None
    error: str | None = None
    direct_fallback: bool = False
    error_stage: str | None = None
    http_status: int | None = None


class PlaybackWorker:
    def __init__(self, config, *, client_factory=PlaybackMetadataClient):
        self.config = config
        self._factory = client_factory
        self._condition = Condition()
        self._closed = False
        self._current = None
        self._pending = None
        self._result = None
        self._thread = Thread(target=self._run, name='channels-playback-metadata', daemon=True)
        self._thread.start()

    def submit(self, selection, attempt, *, recordings_root=''):
        with self._condition:
            if self._closed:
                return False
            self._current = attempt
            self._pending = (selection, attempt, recordings_root)
            self._result = None
            self._condition.notify()
            return True

    def _cancelled(self, attempt):
        with self._condition:
            return self._closed or self._current != attempt

    def cancel(self):
        with self._condition:
            self._current = self._pending = self._result = None

    def close(self):
        with self._condition:
            self._closed = True
            self._current = self._pending = self._result = None
            self._condition.notify()

    def poll(self):
        with self._condition:
            result, self._result = self._result, None
            return result

    def _run(self):
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._closed or self._pending is not None)
                if self._closed:
                    return
                assert self._pending is not None
                selection, attempt, root = self._pending
                self._pending = None
            try:
                cancelled = partial(self._cancelled, attempt)
                client = self._factory(self.config, cancelled)
                direct = selection.kind == 'recording' and type(root) is str and bool(root)
                path = None
                if direct:
                    descriptor = client.prepare(selection, attempt, include_recording_path=True)
                    path = probe_recording(root, descriptor.recording_path, cancelled)
                    descriptor = replace(descriptor, recording_path=None)
                    if path is not None:
                        url, mime = path
                        descriptor = replace(descriptor, url=url, mime=mime, transport='native_file')
                else:
                    descriptor = client.prepare(selection, attempt)
                result = PlaybackResult(selection, attempt, descriptor, direct_fallback=direct and path is None)
            except PlaybackError as exc:
                result = PlaybackResult(selection, attempt, error=exc.code, error_stage=exc.stage,
                                        http_status=exc.http_status)
            except Exception:
                result = PlaybackResult(selection, attempt, error='metadata_rejected')
            with self._condition:
                if not self._closed and self._current == attempt:
                    self._result = result

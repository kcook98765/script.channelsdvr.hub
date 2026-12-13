"""Bounded plain-command mailbox; only its creating thread may drain it."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from threading import Lock, get_ident
from time import monotonic
from typing import Optional, Tuple, Union

from .ui_activation import ButtonActivation, ShortcutActivation

Command = Tuple[str, Optional[Union[int, ButtonActivation, ShortcutActivation]]]
GUIDE_BURST_LIMIT = 4
GUIDE_DIRECTION_MAX_AGE = 0.15
CONFIRMATION_INPUT_QUIET = 0.6


@dataclass(eq=False)
class GuideBurst:
    scope: object
    revoked: bool = False


@dataclass(frozen=True)
class GuideDirection:
    burst: GuideBurst
    posted_at: float


@dataclass(frozen=True, eq=False)
class PlaybackInput:
    revision: int


class UiDispatcher:
    def __init__(self, *, guide_directions=(), back_actions=(), clock=monotonic) -> None:
        self._owner = get_ident()
        self._lock = Lock()
        self._commands: deque[tuple[int, int, Command, GuideDirection | None]] = deque()
        self._guide_directions = frozenset(guide_directions)
        self._back_actions = frozenset(back_actions)
        self._clock = clock
        self._guide_scope = None
        self._guide_token = None
        self._guide_burst = None
        self._closed = False
        self._dropped = 0
        self._revision = 0
        self._active_revision: int | None = None
        self._dispatch_pending = 0
        self._playback_input: PlaybackInput | None = None
        self._guide_recording_input = None
        self._guide_recording_armed = False
        self._live_review_input: PlaybackInput | None = None
        self._input_epoch = 0
        self._modal_depth = 0
        self._matrix_review_active = False
        self._matrix_activation_until = None

    def assert_owner(self) -> None:
        if get_ident() != self._owner:
            raise RuntimeError("GUI owner thread required")

    @property
    def dropped(self) -> int:
        with self._lock:
            return self._dropped

    def post(self, command: Command) -> bool:
        if (type(command) is not tuple or len(command) != 2
                or command[0] not in ("initialize", "action", "click", "chrome")
                 or (command[0] == "initialize" and command[1] is not None)
                 or (command[0] == 'click' and type(command[1]) is not int)
                 or (command[0] == 'action' and type(command[1]) not in (int, ShortcutActivation))
                or (command[0] == 'chrome' and command[1] is not None and type(command[1]) is not ButtonActivation)):
            raise ValueError("Plain UI command required")
        with self._lock:
            # Even a full-mailbox input invalidates a pending playback intent.
            # No GUI, domain command cancellation or SDK work on posting threads.
            self._revision += 1
            if (self._closed or (self._modal_depth and command[0] != 'initialize')
                    or (command[0] in ('click', 'chrome') and self._fence_matrix_repeat())):
                self._dropped += 1
                return False
            kind, value = command
            direction = None
            if kind == 'action' and type(value) is int and value in self._guide_directions and self._guide_token is not None:
                if self._guide_burst is None:
                    self._guide_burst = GuideBurst(self._guide_token)
                direction = GuideDirection(self._guide_burst, self._clock())
                # Keep the newest moves (including reversals) within this run.
                # Ordinary commands are FIFO barriers and are never removed here.
                if (len(self._commands) >= GUIDE_BURST_LIMIT
                        and (oldest := self._commands[-GUIDE_BURST_LIMIT][3]) is not None
                        and oldest.burst is direction.burst):
                    del self._commands[-GUIDE_BURST_LIMIT]
                    self._dropped += 1
            else:
                burst = self._guide_burst
                if burst is not None and kind == 'action' and type(value) is int and value in self._back_actions:
                    # The owner may already have taken part of this run. Revoke
                    # that portion too, without crossing a click/Select barrier.
                    burst.revoked = True
                    while self._commands and (tail := self._commands[-1][3]) is not None and tail.burst is burst:
                        self._commands.pop()
                        self._dropped += 1
                self._guide_burst = None
            if kind == 'initialize':
                self._input_epoch += 1
                if len(self._commands) >= 128:
                    self._dropped += len(self._commands)
                    self._commands.clear()  # a lifecycle fence must not be shed
            elif len(self._commands) >= 128:
                self._dropped += 1
                return False
            self._commands.append((self._revision, self._input_epoch, command, direction))
            return True

    def set_guide_grid(self, scope) -> None:
        """Publish the owner-observed Guide grid for subsequent callbacks."""
        self.assert_owner()
        with self._lock:
            if scope != self._guide_scope:
                self._guide_scope = scope
                self._guide_token = object() if scope is not None else None
                self._guide_burst = None

    def leave_guide_grid(self) -> None:
        """A native focus callback may revoke ingress before the owner polls."""
        with self._lock:
            self._guide_scope = self._guide_token = self._guide_burst = None

    def note_raw_activation(self) -> None:
        """Ignore a raw companion as a command but revoke an armed live review."""
        with self._lock:
            self._fence_matrix_repeat()
            if (self._matrix_review_active or self._guide_recording_armed or
                    (self._live_review_input is not None and self._playback_input is self._live_review_input)):
                self._revision += 1

    def _fence_matrix_repeat(self):
        if self._matrix_activation_until is None:
            return False
        now = self._clock()
        if now >= self._matrix_activation_until:
            self._matrix_activation_until = None
            return False
        self._matrix_activation_until = now + CONFIRMATION_INPUT_QUIET
        return True

    @contextmanager
    def matrix_confirmation_input(self):
        """Revoke consent on parent input and fence activation bursts after close."""
        self.assert_owner()
        with self._lock:
            if not self._modal_depth or self._closed or self._matrix_review_active:
                raise RuntimeError('Matrix input fence requires an active modal')
            revision = self._revision
            self._matrix_review_active = True

        def current():
            self.assert_owner()
            with self._lock:
                return not self._closed and revision == self._revision

        try:
            yield current
        finally:
            with self._lock:
                self._matrix_review_active = False
                self._matrix_activation_until = self._clock() + CONFIRMATION_INPUT_QUIET

    def fence_input(self):
        self.assert_owner()
        with self._lock:
            self._input_epoch += 1
            self._guide_burst = None
            self._guide_recording_input = None
            self._guide_recording_armed = False

    def capture_guide_recording_input(self):
        """Bind the Guide review to the activating input across worker and modal steps."""
        self.assert_owner()
        with self._lock:
            active = self._active_revision
            if (self._closed or self._commands or self._dispatch_pending > int(active is not None)
                    or (active is not None and active != self._revision)):
                return None
            revision, lease = self._revision, object()
            self._guide_recording_input = lease
            self._guide_recording_armed = False

        def current():
            # Also checked on the serial worker. Never call Kodi under this lock.
            with self._lock:
                return (not self._closed and self._guide_recording_input is lease
                        and self._revision == revision)

        return current

    def arm_guide_recording_input(self):
        self.assert_owner()
        with self._lock:
            # The initiating click can have a native raw Select companion.
            # Once the worker result is ready, raw activations also revoke.
            self._guide_recording_armed = self._guide_recording_input is not None

    def release_guide_recording_input(self):
        self.assert_owner()
        with self._lock:
            self._guide_recording_input = None
            self._guide_recording_armed = False

    def startup_idle(self) -> bool:
        """Already-posted input gets a turn before a delayed startup redirect."""
        self.assert_owner()
        with self._lock:
            return self._startup_idle()

    def _startup_idle(self) -> bool:
        return not (self._closed or self._commands or self._dispatch_pending or self._modal_depth)

    @contextmanager
    def startup_transition(self):
        """Claim a quiet transition atomically; never run SDK code under the lock."""
        self.assert_owner()
        with self._lock:
            claimed = self._startup_idle()
            if claimed:
                self._input_epoch += 1
                self._modal_depth += 1
        try:
            yield claimed
        finally:
            if claimed:
                with self._lock:
                    self._modal_depth -= 1
                    self._input_epoch += 1

    @contextmanager
    def modal_input(self):
        self.assert_owner()
        with self._lock:
            self._input_epoch += 1
            self._guide_burst = None
            self._modal_depth += 1
        try:
            yield
        finally:
            with self._lock:
                self._modal_depth -= 1
                self._input_epoch += 1

    @property
    def modal_active(self):
        self.assert_owner()
        return self._modal_depth != 0

    def drain(self, max_commands: int = 16) -> tuple[Command, ...]:
        """Legacy plain snapshot consumer. Runtime command execution uses dispatch."""
        return tuple(command for _, _, command, _ in self._take(max_commands))

    def _take(self, max_commands):
        self.assert_owner()
        if type(max_commands) is not int or not 1 <= max_commands <= 16:
            raise ValueError("Drain limit must be 1..16")
        with self._lock:
            return tuple(self._commands.popleft()
                          for _ in range(min(max_commands, len(self._commands))))

    def dispatch(self, max_commands: int = 16) -> Iterator[Command]:
        """At most 16 commands, with the current command's posting revision.

        Locks only protect short plain-state transitions, never a yielded owner
        handler/modal. All popped-but-not-yet-applied commands remain a barrier.
        """
        self.assert_owner()
        with self._lock:
            if self._dispatch_pending or self._modal_depth:
                return  # nested owner pumps cannot overtake an active batch
        batch = self._take(max_commands)
        with self._lock:
            self._dispatch_pending = len(batch)
        try:
            for revision, epoch, command, direction in batch:
                with self._lock:
                    active = not self._closed and (epoch == self._input_epoch or command[0] == 'initialize')
                    if active and direction is not None:
                        active = (not direction.burst.revoked and direction.burst.scope is self._guide_token
                                  and self._clock() - direction.posted_at <= GUIDE_DIRECTION_MAX_AGE)
                        if not active:
                            self._dropped += 1
                    self._active_revision = revision if active else None
                if active:
                    yield ('guide_direction', command[1]) if direction is not None else command
                with self._lock:
                    self._active_revision = None
                    self._dispatch_pending -= 1
        finally:
            with self._lock:
                self._active_revision = None
                self._dispatch_pending = 0

    def capture_playback_input(self) -> PlaybackInput:
        self.assert_owner()
        with self._lock:
            # Bind to the explicit Play command, NOT a later already-posted input.
            revision = self._active_revision if self._active_revision is not None else self._revision
            lease = PlaybackInput(revision)
            self._playback_input = lease
            self._live_review_input = None
            return lease

    def _playback_current(self, lease: PlaybackInput | None):
        return (lease is not None and not self._closed and self._playback_input is lease
                and lease.revision == self._revision and not self._commands
                and self._dispatch_pending == 0)

    def playback_input_current(self, lease: PlaybackInput) -> bool:
        self.assert_owner()
        with self._lock:
            return self._playback_current(lease)

    def arm_live_review(self, lease: PlaybackInput) -> bool:
        """Require ordinary and raw activation callbacks to invalidate this live lease."""
        self.assert_owner()
        with self._lock:
            if not self._playback_current(lease):
                return False
            self._live_review_input = lease
            return True

    def commit_playback(self, lease: PlaybackInput) -> bool:
        """One-shot linearization point immediately before native Player.play.

        Posts before this atomic point prevent handoff; posts after it are later
        user input and never cause an automatic playback stop. No SDK under lock.
        """
        self.assert_owner()
        with self._lock:
            if not self._playback_current(lease):
                return False
            self._playback_input = None
            self._live_review_input = None
            return True

    def cancel_playback_input(self, lease: PlaybackInput) -> None:
        self.assert_owner()
        with self._lock:
            if self._playback_input is lease:
                self._playback_input = None
                self._live_review_input = None

    def close(self) -> None:
        self.assert_owner()
        with self._lock:
            self._closed = True
            self._playback_input = None
            self._live_review_input = None
            self._commands.clear()

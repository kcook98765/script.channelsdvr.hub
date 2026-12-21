"""Exact response-row coverage for Guide presentation."""

from __future__ import annotations

from dataclasses import dataclass

from .models import ChannelKey


def airing_key(event):
    return event.channel, event.id, event.start


@dataclass(frozen=True)
class GuideDelivery:
    start: int
    end: int
    delivered: frozenset[ChannelKey]
    suppressed: frozenset[ChannelKey]
    clean: bool = False
    airings: frozenset[tuple[ChannelKey, str, int]] | None = None

    @classmethod
    def from_rows(cls, start, duration, coverage, visible, *, page=None, clean=False):
        delivered = frozenset(coverage.delivered & visible)
        return cls(start, start + duration, delivered,
                   frozenset(coverage.suppressed & visible), clean and bool(delivered),
                   None if page is None else frozenset(airing_key(event) for event in page if event.channel in visible))

    def gap_label(self, members):
        usable = sum(key in self.delivered and key not in self.suppressed for key in members)
        if usable:
            return 'no_listing' if usable == len(members) else 'guide_gap_partial'
        if any(key in self.suppressed for key in members):
            return 'guide_gap_unusable'
        return 'guide_gap_omitted'

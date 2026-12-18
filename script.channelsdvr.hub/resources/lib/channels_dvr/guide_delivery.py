"""Exact response-row coverage for Guide presentation."""

from __future__ import annotations

from dataclasses import dataclass

from .models import ChannelKey


@dataclass(frozen=True)
class GuideDelivery:
    start: int
    end: int
    delivered: frozenset[ChannelKey]
    suppressed: frozenset[ChannelKey]

    @classmethod
    def from_rows(cls, start, duration, coverage, visible):
        return cls(start, start + duration, frozenset(coverage.delivered & visible),
                   frozenset(coverage.suppressed & visible))

    def gap_label(self, members):
        usable = sum(key in self.delivered and key not in self.suppressed for key in members)
        if usable:
            return 'no_listing' if usable == len(members) else 'guide_gap_partial'
        if any(key in self.suppressed for key in members):
            return 'guide_gap_unusable'
        return 'guide_gap_omitted'

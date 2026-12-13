"""Closed Hub routes and owner-only transitions; never a transport or settings API."""

from __future__ import annotations

from dataclasses import dataclass, field
from .models import Job
from .ui_menu import SETTINGS_GROUPS
from .search_projection import SearchCategory, SearchId
from .ui_modal import modal_input

PRIMARY = ('Dashboard', 'Guide', 'Recordings', 'DVR', 'Search', 'Settings')
VIEW_KEYS = dict(zip(PRIMARY, ('dashboard', 'guide', 'recordings', 'dvr_view', 'search', 'settings')))


def launch_view(value: str) -> str:
    if value == 'Scheduled':
        return 'DVR'
    return value if value in PRIMARY else 'Dashboard'


@dataclass(frozen=True)
class Route:
    view: str
    parent: str | None = None
    settings_group: str | None = None

    def __post_init__(self):
        if self.view not in PRIMARY or (self.parent is not None and not (
                self.view == 'Search' and self.parent in ('Guide', 'Recordings', 'DVR')
                or self.parent == 'Search' and self.view in ('Guide', 'DVR'))):
            raise ValueError('Unknown Hub route')
        if self.settings_group is not None and (self.view != 'Settings' or self.settings_group not in SETTINGS_GROUPS):
            raise ValueError('Unknown Settings group')

    @property
    def back(self) -> str | None:
        if self.settings_group is not None:
            return 'Settings'
        return self.parent or ('Dashboard' if self.view != 'Dashboard' else None)


@dataclass(frozen=True)
class ScheduledReveal:
    job: Job
    observation: tuple = field(repr=False)


@dataclass(frozen=True)
class SearchReturn:
    identity: SearchId
    category: SearchCategory
    query: str
    position: int  # Also determines the page when the result order is unchanged.
    focus: int
    scheduled: ScheduledReveal | None = None


@dataclass(frozen=True)
class SearchOrigin:
    view: str
    focus: int
    bookmark: tuple | None


def route_fence(w, *, guide=True):
    # A queued Back/Select is not navigation in the next logical frame, even
    # when a child and its parent share the same physical WindowXML controls.
    w._dispatcher.fence_input()
    w._chrome.layout = object()
    w._playback_ui.cancel()
    if guide:
        w._guide_runtime.invalidate_view()


def presentation_scope(w):
    """Owner scalar for presentation only, never backend/journal authority."""
    return getattr(getattr(w, '_chrome', None), 'layout', None)


def enter(w, target, *, guide_return=None, dvr_return=None, search_return=None,
          search_context=None, settings_group=None, returning=False, automatic=False):
    w._dispatcher.assert_owner()
    if w._closed:
        return
    hub = getattr(w, '_hub_session', None)
    if not automatic and hub is not None:
        hub.cancel_startup()
    old = w._route
    origin = getattr(w, '_search_origin', None)
    from_result = returning and old.parent == target == 'Search'
    from_context = returning and old.view == 'Search' and old.parent == target
    parent = ('Search' if search_return is not None else old.view if search_context is not None
              else origin.view if from_result and origin is not None else None)
    route = Route(target, parent, settings_group)
    if old == route and target in ('Dashboard', 'Settings'):
        return
    with modal_input(w):  # no ingress during native control rebinding
        if old.parent == 'Search' and w._guide_return is not None:
            w.guide.restore_bookmark(w._guide_return)
            w._intended_anchor = None
        if old.parent == 'Search' and w._dvr_return is not None:
            w._dvr.restore_bookmark(w._dvr_return)
        # Return to the destination the user just left, rather than restarting
        # at the left edge of the Dashboard nav. No bookmark is persisted.
        preferred = (200 + PRIMARY.index(old.view)
                     if returning and route.view == 'Dashboard' and old.parent is None
                     else None)
        if from_result and w._search_return is not None:
            bookmark = w._search_return
            w._search_ui.category = bookmark.category
            w.search_query = bookmark.query
            w.search_selection = bookmark.identity
            w.positions['Search'] = bookmark.position
            w._search_ui.invalidate()
            preferred = bookmark.focus
        if target == 'Search' and not w.search_query and not from_result:
            preferred = 306  # Search, not Coverage, on an empty page.
        if search_context is not None:
            category, focus = search_context
            owner = {'Guide': w.guide, 'Recordings': w.library, 'DVR': w._dvr}[old.view]
            w._search_origin = SearchOrigin(old.view, focus, owner.bookmark())
            w._search_ui.set_category(category)
            preferred = 306
        elif search_return is None and not from_result:
            if from_context and origin is not None:
                preferred = origin.focus
                if origin.bookmark is not None:
                    owner = {'Guide': w.guide, 'Recordings': w.library, 'DVR': w._dvr}[target]
                    owner.restore_bookmark(origin.bookmark)
            w._search_origin = None
        if old.settings_group is not None and returning:
            preferred = 100
        w._guide_return = guide_return
        w._dvr_return = dvr_return
        w._search_return = search_return
        if old.view == 'Dashboard' and route.view != 'Dashboard':
            w._dashboard_ui.suspend()
        w._route = route
        if (target == 'Guide' and parent is None and not from_context and hub is not None):
            hub.enter_guide_now()
        chrome = w._chrome
        if target == 'Guide' or old.view == 'Guide':
            chrome.reset_guide(preferred if target == 'Guide' else None)
            if from_context and target == 'Guide' and preferred in range(200, 200 + len(PRIMARY)):
                chrome.guide_region = 'tabs'
        route_fence(w)
        if from_context and target == 'DVR':
            w._dvr.resume_search_origin()
        w.render()
        if search_context is not None and w._search_ui.actionable():
            preferred = 100
        w._chrome.initialize_focus(preferred)


def back(w):
    w._dispatcher.assert_owner()
    if w._closed:
        return
    if w.view == 'Recordings':
        with w._dispatcher.modal_input():
            if w.library.back():
                route_fence(w)
                w.render()
                w._chrome.initialize_focus()
                return
    if w._route.back is not None:
        enter(w, w._route.back, returning=True)
    else:
        w.close()

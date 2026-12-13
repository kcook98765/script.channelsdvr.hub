"""Deny-by-default DVR settings; worker reads only an immutable permission snapshot."""
from .kodi_compat import default_no_button

RECORD_CREATE = 'dvr_allow_record_create'
# Internal operation gate sharing the existing recording-create setting.
MANUAL_RECORD_CREATE = 'manual_schedule'
RECORD_CANCEL = 'dvr_allow_record_cancel'
GUIDE_RECORD_CREATE = 'guide_record_create'
GUIDE_RECORD_CANCEL = 'guide_record_cancel'
PASS_CREATE = 'dvr_allow_pass_create'
PASS_CHANGE = 'dvr_allow_pass_changes'
PASS_REMOVE = 'dvr_allow_pass_remove'
WRITE_KEYS = (RECORD_CREATE, RECORD_CANCEL, PASS_CREATE, PASS_CHANGE, PASS_REMOVE)


class DvrWritePolicy:
    def __init__(self, *, writable=True, matrix_timer=False):
        self._enabled = frozenset()
        self._settings = WRITE_KEYS if writable is True else (RECORD_CREATE,) if matrix_timer is True else ()
        self._writable = writable is True
        self._matrix_timer = matrix_timer is True
        self._guide_grants = {}

    def refresh(self, read, matrix_guide=False):
        matrix_guide = matrix_guide is True and self._matrix_timer and not self._writable
        enabled = set()
        for key in (*self._settings, RECORD_CANCEL) if matrix_guide else self._settings:
            try:
                if read(key) is True:
                    enabled.add(key)
            except (AttributeError, RuntimeError, TypeError, ValueError):
                continue
        updated = frozenset(enabled)
        grants = {}
        if matrix_guide:
            for operation, setting in ((GUIDE_RECORD_CREATE, RECORD_CREATE), (GUIDE_RECORD_CANCEL, RECORD_CANCEL)):
                if setting in updated:
                    grants[operation] = self._guide_grants.get(operation, object())
        changed = updated != self._enabled or grants != self._guide_grants
        self._enabled = updated
        self._guide_grants = grants
        return changed

    def allows(self, key):
        if type(key) is not str:
            return False
        if key == MANUAL_RECORD_CREATE:
            return (self._writable or self._matrix_timer) and RECORD_CREATE in self._enabled
        return key in self._guide_grants or (self._writable and key in self._enabled)

    def guide_grant(self, key):
        return self._guide_grants.get(key)

    def revoke(self):
        self._enabled = frozenset()
        self._guide_grants = {}


def gui_policy(gui, *, matrix_timer=False):
    return DvrWritePolicy(writable=default_no_button(gui) is not None, matrix_timer=matrix_timer)

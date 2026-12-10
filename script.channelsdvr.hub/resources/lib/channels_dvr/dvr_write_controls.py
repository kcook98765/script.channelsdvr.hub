"""Deny-by-default DVR settings; worker reads only an immutable permission snapshot."""
RECORD_CREATE = 'dvr_allow_record_create'
RECORD_CANCEL = 'dvr_allow_record_cancel'
PASS_CREATE = 'dvr_allow_pass_create'
PASS_CHANGE = 'dvr_allow_pass_changes'
PASS_REMOVE = 'dvr_allow_pass_remove'
WRITE_KEYS = (RECORD_CREATE, RECORD_CANCEL, PASS_CREATE, PASS_CHANGE, PASS_REMOVE)


class DvrWritePolicy:
    def __init__(self):
        self._enabled = frozenset()

    def refresh(self, read):
        enabled = set()
        for key in WRITE_KEYS:
            try:
                if read(key) is True:
                    enabled.add(key)
            except (AttributeError, RuntimeError, TypeError, ValueError):
                continue
        updated = frozenset(enabled)
        changed = updated != self._enabled
        self._enabled = updated
        return changed

    def allows(self, key):
        return type(key) is str and key in self._enabled

    def revoke(self):
        self._enabled = frozenset()

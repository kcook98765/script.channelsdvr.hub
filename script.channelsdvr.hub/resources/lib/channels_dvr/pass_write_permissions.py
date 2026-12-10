"""Closed operation-to-setting vocabulary shared by pass owners and workers."""
CREATE = 'dvr_allow_pass_create'
CHANGE = 'dvr_allow_pass_changes'
REMOVE = 'dvr_allow_pass_remove'
PROGRAMME_WRITES = {'save': CREATE, 'remove': REMOVE}
SERIES_WRITES = {'create': CREATE, 'rename': CHANGE, 'padding': CHANGE, 'scope': CHANGE, 'pause': CHANGE, 'resume': CHANGE,
                 'adopt': CHANGE, 'refresh_consent': CHANGE, 'remove': REMOVE}


def pass_allowed(reader, key):
    if reader is None:  # Standalone transport/coordinator harnesses only; Hub wires its explicit policy.
        return True
    try:
        return reader(key) is True
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return False

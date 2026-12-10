"""Pure Series contracts shared by future production commands and v3 fixture.

Full GET records never lose null/default/unknown fields. Sparse mutation replies
have a deliberately different contract. No network, store or GUI is implemented.
"""
from .series_models import (RuleSnapshot, SparseMutationReply, RuleRef, RuleAuthority,
    Provenance, SeriesContractError, OPTIONAL_NULL, OPTIONAL_ZERO, MAPS, OPTIONS,
    canonical, body_fields, require, text, identity)


def assert_fresh(ref, snapshot, binding):
    require(type(ref) is RuleRef and type(snapshot) is RuleSnapshot, 'stale_reference')
    require(ref == RuleRef.from_snapshot(snapshot, binding), 'stale_reference')


def adopt(snapshot, binding, *, confirmed, receipt_id):
    require(confirmed is True, 'consent_required')
    return RuleAuthority(RuleRef.from_snapshot(snapshot, binding), Provenance.ADOPTED, receipt_id)


def validate_create(body, returned_id, reply, after, binding, *, receipt_id):
    require(type(body) is dict and set(body) == {'Name', *MAPS, *OPTIONS}, 'shape')
    canonical(body); body_fields(body); identity(returned_id)
    complete_reply = RuleSnapshot.parse(reply)
    require(type(after) is RuleSnapshot, 'shape')
    a, r = after.payload(), complete_reply.payload()
    require(a['ID'] == r['ID'] == returned_id)
    require(all(k in a and canonical(a[k]) == canonical(v) for k, v in body.items()))
    require(a['Paused'] is False and a['Priority'] == 0)
    # NumJobs can be positive for actual future Series. Fixture containment is a
    # separate zero-match admission rule, not a product single-airing restriction.
    require(complete_reply._json == after._json)
    return RuleAuthority(RuleRef.from_snapshot(after, binding), Provenance.CREATED, receipt_id)


def validate_sparse_reply(reply, after, owned_id):
    require(type(reply) is SparseMutationReply and type(after) is RuleSnapshot, 'shape')
    r, a = reply.payload(), after.payload()
    require(r['ID'] == a['ID'] == identity(owned_id))
    require(set(r) <= set(a))
    for name, value in a.items():
        if name in r:
            require(canonical(r[name]) == canonical(value))
        elif name in OPTIONAL_NULL:
            require(value is None)
        elif name in OPTIONAL_ZERO:
            require(type(value) is int and value == 0)
        else:
            require(False)  # Unknown fields may NOT be silently omitted.


def validate_readback(before, after, operation, *, planned_name=None, planned_body=None):
    require(type(before) is RuleSnapshot and type(after) is RuleSnapshot, 'shape')
    require(operation in ('pause', 'resume', 'rename', 'padding', 'scope'), 'shape')
    b, a = before.payload(), after.payload()
    require(set(a) == set(b))
    require(a['UpdatedAt'] >= b['UpdatedAt'])
    if operation in ('padding', 'scope'):
        validator = validate_padding_payload if operation == 'padding' else validate_scope_payload
        expected = validator(before, planned_body)
        expected['UpdatedAt'] = a['UpdatedAt']
        if operation == 'scope':
            expected['NumJobs'] = a['NumJobs']
        require(canonical(a) == canonical(expected))
        return
    changed = 'Name' if operation == 'rename' else 'Paused'
    if operation == 'rename':
        text(planned_name, 4096); require(a['Name'] == planned_name)
    else:
        require(planned_name is None and a['Paused'] is (operation == 'pause'))
    require(all(canonical(a[k]) == canonical(b[k]) for k in b if k not in (changed, 'UpdatedAt')))


def validate_mutation(before, reply, after, operation, *, planned_name=None, planned_body=None):
    validate_readback(before, after, operation, planned_name=planned_name, planned_body=planned_body)
    validate_sparse_reply(reply, after, before.payload()['ID'])


def rename_payload(ref, before, binding, planned_name):
    assert_fresh(ref, before, binding); text(planned_name, 4096)
    result = before.payload()
    require(planned_name != result['Name'])
    result['Name'] = planned_name  # Preserve even server/unknown fields in the PUT.
    return result


def validate_remove_reply(reply, before=None):
    """Validate a deleted-rule receipt, never ownership or backend absence.

    Object replies require the complete, independently owned before snapshot.
    Unlike an update readback, even UpdatedAt must equal that snapshot exactly.
    None preserves the legacy caller-qualified empty/JSON-null transport case;
    this does not infer an empty reply from an arbitrary/missing response.
    """
    if reply is None:
        require(before is None or type(before) is RuleSnapshot, 'shape')
        return
    require(type(before) is RuleSnapshot, 'shape')
    sparse = reply if type(reply) is SparseMutationReply else SparseMutationReply.parse(reply)
    validate_sparse_reply(sparse, before, before.payload()['ID'])

PADDING = frozenset(('PaddingStart', 'PaddingEnd'))


def padding_payload(before, values):
    # Qualified signed Series padding only. A fresh full snapshot, not
    # JSON from the GUI, supplies every field outside this allowlist.
    require(type(before) is RuleSnapshot and type(values) is dict and 0 < len(values) <= 2
            and set(values) <= PADDING, 'shape')
    require(all(type(value) is int and -18000 <= value <= 18000 for value in values.values()), 'shape')
    payload = before.payload()
    require(any(payload[key] != value for key, value in values.items()))
    payload.update(values)
    return payload

def validate_padding_payload(before, planned):
    original = before.payload()
    require(type(planned) is dict and set(planned) == set(original), 'shape')
    expected = padding_payload(before, {k: planned[k] for k in PADDING
                                         if canonical(planned[k]) != canonical(original[k])})
    require(canonical(planned) == canonical(expected), 'shape')
    return expected


def scope_payload(before, new_only, channel):
    from .series_models import channel_number, pass_family
    require(type(before) is RuleSnapshot and type(new_only) is bool
            and type(channel) is str and (channel == '' or channel_number(channel)), 'shape')
    payload = before.payload()
    family = pass_family(payload)
    require(family in {'series','team'}, 'shape')
    old = payload['EQ']
    key = 'SeriesID' if family == 'series' else 'TeamIDs'
    eq = {key: old[key]}
    if new_only:
        eq['Tags'] = 'New'
    if channel:
        eq['Channel'] = channel
    require(canonical(old) != canonical(eq))
    payload['EQ'] = eq
    return payload


def title_scope_payload(before, title):
    from .series_models import pass_family
    require(type(before) is RuleSnapshot, 'shape')
    payload = before.payload()
    require(pass_family(payload) == 'advanced' and type(title) is str and title.isprintable()
            and title == title.strip() and 0 < len(title) <= 128 and title != payload['EQ']['Title'], 'shape')
    payload['EQ']['Title'] = title
    return payload


def validate_scope_payload(before, planned):
    require(type(planned) is dict and type(planned.get('EQ')) is dict, 'shape')
    eq = planned['EQ']
    from .series_models import pass_family
    initial = before.payload()
    family = pass_family(initial)
    require(family == 'series' or (initial['KeepOnly'] == '' and initial['KeepNum'] == 0), 'shape')
    expected = (title_scope_payload(before, eq.get('Title')) if family == 'advanced'
                else scope_payload(before, eq.get('Tags') == 'New', eq.get('Channel', '')))
    require(canonical(planned) == canonical(expected), 'shape')
    return expected

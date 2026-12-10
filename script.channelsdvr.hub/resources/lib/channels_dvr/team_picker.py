"""Bounded projection of exact team groups from the connected DVR."""
import re

TEAM_ROWS = 24


def search_term(value):
    if (type(value) is not str or value != value.strip() or not 1 <= len(value) <= 80
            or not any(c.isalnum() for c in value) or not value.isprintable()
            or any(not (c.isalnum() or c in " .'-&’") for c in value)):
        raise ValueError('invalid team query')
    return value


def team_options(rows):
    if type(rows) is not list or len(rows) > 10000 or not all(type(row) is dict for row in rows):
        raise ValueError('invalid team results')
    by_id, conflicts = {}, set()
    for row in rows:
        identity, name = row.get('ID'), row.get('Name')
        if (type(identity) is not str or not re.fullmatch(r'TEAM-[A-Za-z0-9_.:-]{1,128}', identity)
                or type(name) is not str or not 0 < len(name) <= 128 or not name.isprintable() or not name.strip()):
            continue
        key = identity[5:]
        clean = name.strip()
        if key in by_id and by_id[key] != clean:
            conflicts.add(key)
        by_id[key] = clean
    return tuple(sorted(((key, name) for key, name in by_id.items() if key not in conflicts),
                        key=lambda row: (row[1].casefold(), row[0]))[:TEAM_ROWS])

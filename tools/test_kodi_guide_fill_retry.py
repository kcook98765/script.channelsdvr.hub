"""Two-process stock Kodi replay of the durable Guide retry scheduler."""

from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import sys
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET

from guide_fill_fixture import SLOT, guide_rows

SLOTS = 5
SWEEP_OUTCOMES = ['partial', 'listings', 'known_empty', 'row_gap', 'transport']
HOME = Path('/home/kodi')
ADDON = 'script.channelsdvr.hub'
PROFILE = HOME / '.kodi/userdata/addon_data' / ADDON
STORE = PROFILE / 'guide-preview-v1.sqlite3'
RECEIPT = HOME / 'retry-before.json'
ARM = HOME / 'retry-endpoint-recovers'


def shorten_disposable_sweep(addon):
    """Change just the scheduler horizon in the extracted fixture install."""
    assert addon.parent.name == 'addons' and (addon.parents[2] / 'retry-fixture').is_file()
    path = addon / 'resources/lib/channels_dvr/guide_fill_store.py'
    original = 'return now-now%SLOT, browse_until(now, self.cache.days)'
    contents = path.read_text()
    assert contents.count(original) == 1
    path.write_text(contents.replace(original, f'return now-now%SLOT, now-now%SLOT+{SLOTS}*SLOT'))


def retry_route(target, opening, fallback):
    section = urlsplit(target)
    if section.path != '/devices/ANY/guide':
        return fallback(target, opening, False)
    try:
        query = parse_qs(section.query)
        start, = map(int, query['time'])
        duration, = map(int, query['duration'])
    except (KeyError, ValueError):
        return 400, None
    if duration != SLOT or query.get('raw') != ['false'] or start % SLOT:
        return 400, None
    offset = (start - opening) // SLOT
    if offset == SLOTS - 1 and not ARM.exists():
        return 503, None
    if offset == 0 and not (HOME / 'retry-swept').exists():
        return 200, [*guide_rows(start, SLOT, opening, incomplete=False), None]
    if offset == 2:
        return 200, []
    rows = guide_rows(start, SLOT, opening, incomplete=False)
    if offset == 3:
        return 200, [dict(row, Airings=[]) for row in rows]
    return 200, rows


def read_attempts():
    if not STORE.exists():
        return []
    with closing(sqlite3.connect(STORE.as_uri() + '?mode=ro', uri=True, timeout=.3)) as db:
        try:
            return db.execute('SELECT start,attempted,owner,stage,outcome,segment,populated '
                              'FROM guide_fill_attempts ORDER BY start').fetchall()
        except sqlite3.OperationalError as exc:
            if 'locked' not in str(exc) and 'no such table' not in str(exc):
                raise
            return []


def snapshot(predicate):
    rows = read_attempts()
    return rows if len(rows) == SLOTS and predicate(rows) else None


def before_restart():
    from time import time
    from ui import fixture, flag, label, launch, rpc, wait

    fixture('omega')
    now = int(time())
    assert SLOT - now % SLOT > 330, 'Run more than 330 seconds before a half-hour boundary'
    first = now - now % SLOT
    launch('Guide')
    wait(lambda: 'Incomplete Guide preview' in label(114), 'Cold preview')
    wait(lambda: flag('Control.IsVisible(114)') and '2/5 checked' in label(114), 'Visible paced progress', 45)

    sweep = wait(lambda: snapshot(lambda rows: all(row[3] == 0 for row in rows)),
                 'All five initial slots committed before any retry', 75)
    assert [row[0] for row in sweep] == [first + i * SLOT for i in range(SLOTS)], sweep
    assert [row[4] for row in sweep] == SWEEP_OUTCOMES, sweep
    assert len({row[2] for row in sweep}) == 1, sweep
    assert all(b[1] - a[1] >= 10 for a, b in zip(sweep, sweep[1:])), sweep
    (HOME / 'retry-swept').touch()
    wait(lambda: flag('Control.IsVisible(114)') and '5/5 checked' in label(114) and
         '2 to retry' in label(114) and 'Saved Guide has gaps' in label(114),
         'Finished sweep shows pending repairs')
    repaired = wait(lambda: snapshot(lambda rows: rows[-1][3] == 1),
                    'First transport retry committed', 100)
    failed = repaired[-1]
    assert failed[4:] == ('transport', None, 0) and failed[2] == sweep[-1][2], repaired
    assert failed[1] - sweep[-1][1] >= 60, (sweep, repaired)
    assert repaired[0][3:5] == (1, 'listings') and repaired[1:4] == sweep[1:4], repaired
    wait(lambda: '5/5 checked' in label(114) and '1 to retry' in label(114), 'First retry still reports a gap')
    assert not rpc('Player.GetActivePlayers')
    RECEIPT.write_text(json.dumps({'sweep': sweep, 'before_restart': repaired}, indent=2) + '\n')
    print(f'All {SLOTS} slots swept. First transport retry stayed pending after {failed[1] - sweep[-1][1]} seconds.', flush=True)


def hide_progress():
    from time import time

    settings = PROFILE / 'settings.xml'
    tree = ET.parse(settings)
    show = tree.find("./setting[@id='show_sync_progress']")
    if show is None:
        show = ET.SubElement(tree.getroot(), 'setting', id='show_sync_progress')
    show.attrib.pop('default', None)
    show.text = 'false'
    tree.write(settings, encoding='utf-8')
    assert int(time()) - json.loads(RECEIPT.read_text())['before_restart'][-1][1] < 65
    ARM.touch()


def after_restart():
    from ui import fixture, flag, label, launch, rpc, wait

    fixture('omega')
    assert ET.parse(PROFILE / 'settings.xml').findtext("./setting[@id='show_sync_progress']") == 'false'
    persisted = [tuple(row) for row in json.loads(RECEIPT.read_text())['before_restart']]
    assert read_attempts() == persisted
    launch('Guide')
    hidden = wait(lambda: (notice if flag('Control.IsVisible(114)') and 'Saved Guide has gaps' in
                           (notice := label(114)) else ''), 'Gap warning stays visible with progress disabled', 35)
    assert 'checked' not in hidden and 'to retry' not in hidden, hidden
    assert read_attempts() == persisted
    recovered = wait(lambda: snapshot(lambda rows: rows[-1][3] == 2), 'Second transport retry after restart', 145)
    final = recovered[-1]
    previous = persisted[-1]
    assert recovered[:-1] == persisted[:-1], recovered
    assert final[0] == previous[0] and final[1] - previous[1] >= 120 and final[2] != previous[2], recovered
    assert final[4] == 'listings' and final[5] < 0 and final[6] == 1, final
    wait(lambda: not any(text in label(114) for text in ('Saved Guide has gaps', 'checked', 'to retry')),
         'Gap warning clears after the recovered listing is saved')
    with closing(sqlite3.connect(STORE.as_uri() + '?mode=ro', uri=True)) as db:
        assert db.execute('PRAGMA quick_check').fetchone() == ('ok',)
        count = db.execute('SELECT count(*) FROM airings WHERE block=?', (final[5],)).fetchone()[0]
        assert count == 2, count
    trace = (HOME / 'fixture.log').read_text()
    request = f'GET /devices/ANY/guide?time={final[0]}&duration=1800&raw=false HTTP/1.1'
    assert re.findall(re.escape(request) + r'" (\d+)', trace) == ['503', '503', '200'], trace
    assert not re.search(r'"(?:POST|PUT|PATCH|DELETE) |channels\.m3u|stream\.mpg', trace)
    assert not rpc('Player.GetActivePlayers')
    (HOME / 'retry-after.json').write_text(json.dumps({'notice_before_retry': hidden,
                                                       'after_restart': recovered}, indent=2) + '\n')
    print(f'Second retry committed two saved airings under a different fill owner after {final[1] - previous[1]} seconds. The warning remained visible with progress disabled.', flush=True)


if __name__ == '__main__':
    from ui import expect_home, key, rpc, window

    phase, = sys.argv[1:]
    assert Path.home() == HOME and (HOME / 'retry-fixture').is_file()
    if phase == 'hide':
        hide_progress()
    else:
        {'before': before_restart, 'after': after_restart}[phase]()
        for _ in range(3):
            if window() == 10000:
                break
            key('Back')
        expect_home()
        assert rpc('Application.Quit') == 'OK'

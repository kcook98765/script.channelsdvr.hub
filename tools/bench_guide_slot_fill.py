"""Replay a dense Guide on the staged slot writer without Kodi or network."""
from contextlib import closing
import json
from pathlib import Path
import resource
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import perf_counter

from channels_dvr.guide_disk_cache import BLOCK, GuideDiskCache, cache_scope
from channels_dvr.guide_fill_store import CADENCE, SlotFillStore
from channels_dvr.guide_limits import SLOT
from channels_dvr.guide_slot_fill import fill_next
from channels_dvr.guide_storage_budget import StoragePaused, footprint
from channels_dvr.live_loader import DevelopmentConfig
from channels_dvr.metadata_http import MetadataError
from channels_dvr.models import ChannelKey
from channels_dvr.operation_storage import sqlite3

CHANNELS = 7828
START = 1_800_000_000 // BLOCK * BLOCK
CONFIG = DevelopmentConfig('http://192.0.2.1:8089', namespace='synthetic')
VERSION = '2026.10.24.0621'


class DenseGuide:
    def __init__(self, long_text):
        self.namespace = CONFIG.namespace
        self.channels = tuple(dict(id=str(i), number=str(i), name=f'Channel {i}', station_id=f's{i}',
                                   source_id='fixture-source') for i in range(CHANNELS))
        self.calls = 0
        self.long_text = long_text

    def verify_status(self):
        return dict(identity_verified=True, version=VERSION)

    def public_channels(self):
        return list(self.channels)

    def guide_window(self, start, duration):
        assert duration == SLOT
        self.calls += 1
        if self.calls == 2:
            raise MetadataError('network_error')
        return [dict(Channel=dict(DeviceID='fixture-source', ChannelID=row['id'], Station=row['station_id']),
                     Airings=[dict(ProgramID=f'p{row["id"]}-{start}', Time=start, Duration=duration,
                                   Title=f'Synthetic listing {row["id"]} at {start}',
                                   Summary=(f'Unique summary for {row["id"]} at {start}. ' * 30
                                            if self.long_text else 'A synthetic listing.'))])
                for row in self.channels]


def replay(mode):
    dense = DenseGuide(long_text=mode == '128')
    keys = frozenset(ChannelKey(CONFIG.namespace, row['source_id'], row['id']) for row in dense.channels)
    scope = cache_scope(CONFIG, dense.verify_status(), keys)
    started = perf_counter()
    with TemporaryDirectory() as profile:
        cache = GuideDiskCache(profile, 2, storage_mode=mode)
        high = 0
        stop = Event()

        def sample():
            nonlocal high
            while not stop.wait(.005):
                high = max(high, footprint(cache.path).used)

        sampler = Thread(target=sample)
        sampler.start()
        state = 'completed'
        try:
            for index in range(97):  # The complete 48-hour ramp and one repair.
                now = START+index*CADENCE
                try:
                    fill_next(cache, CONFIG, (VERSION, keys), dense, now, 0, 'standard',
                              'replay', lambda: None)
                except StoragePaused as exc:
                    state = exc.reason
                    break
        finally:
            stop.set()
            sampler.join()
        progress = SlotFillStore(cache, scope, 'replay', 'standard').progress(now)
        with closing(sqlite3.connect(cache.path.as_uri() + '?mode=ro', uri=True)) as db:
            check = db.execute('PRAGMA quick_check').fetchone()[0]
            airings = db.execute('SELECT count(*) FROM airings').fetchone()[0]
            first_outcomes = db.execute('SELECT outcome FROM guide_fill_attempts ORDER BY start LIMIT 3').fetchall()
        read_started = perf_counter()
        rows = cache.page(scope, START, START+4*SLOT, now, fill_slots=True)
        elapsed = perf_counter()-started
        return dict(channels=CHANNELS, guide_reads=dense.calls, storage_mode=mode,
                    stop_reason=state, checked=progress.checked, slots_with_listings=progress.available,
                    pending=progress.pending, airings=airings, first_outcomes=first_outcomes,
                    database_bytes=Path(cache.path).stat().st_size,
                    sampled_cache_family_peak=max(high, footprint(cache.path).used),
                    process_peak_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                    four_slot_read_rows=len(rows), four_slot_read_ms=round((perf_counter()-read_started)*1000, 2),
                    quick_check=check, elapsed_seconds=round(elapsed, 2))


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('128', '512'))
    print(json.dumps(replay(parser.parse_args().mode), indent=2))

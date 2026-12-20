"""Synthetic reproduction of the post #31 Guide response shape."""

from guide_parity_fixture import SLOT, START, VERSION

VISIBLE = 7828
DELIVERED_FIRST = 7368
WITH_LISTINGS_FIRST = 5661
VALID_FIRST = 7174
QUARANTINED = 15
SOURCE = 'HDHR-fixture'


def catalog():
    rows = [dict(source_id=SOURCE, id=str(number), number=str(number),
                 name=f'Fixture channel {number}', hidden=number > VISIBLE,
                 station_id=f'fixture-{number}')
            for number in range(1, VISIBLE + 8 + QUARANTINED + 1)]
    for row in rows[5044:WITH_LISTINGS_FIRST]:
        del row['station_id']
    rows.extend(dict(row, name='Conflicting channel') for row in rows[-QUARANTINED:])
    rows.append(dict(rows[0]))
    return rows


def guide_rows(start, duration, opening, *, incomplete=True):
    def airing(number, when, length=SLOT):
        return dict(ProgramID=f'fixture-{number}-{when}',
                    Title=f'Fixture listing {number} at slot {(when-opening)//SLOT}',
                    Time=when, Duration=length)

    def row(number, airings):
        return dict(Channel=dict(DeviceID=SOURCE, ChannelID=str(number)), Airings=airings)

    if incomplete and start == opening and duration == SLOT:
        rows = []
        for number in range(1, DELIVERED_FIRST + 1):
            airings = []
            if number <= WITH_LISTINGS_FIRST:
                split = 3 <= number <= 1515
                airings.append(airing(number, start, SLOT // 2 if split else SLOT))
                if split:
                    airings.append(airing(number, start + SLOT // 2, SLOT // 2))
                if number <= 1881 or 5045 <= number <= WITH_LISTINGS_FIRST:
                    airings.append(airing(number, start - SLOT))
            rows.append(row(number, airings))
        rows.extend(row(VISIBLE + 8 + offset, []) for offset in range(1, QUARANTINED + 1))
        rows.extend((None, {'Channel': {}}, {'Channel': {'DeviceID': SOURCE}, 'Airings': []},
                     {'Channel': {'DeviceID': SOURCE, 'ChannelID': 'unjoined-fixture'}, 'Airings': {}}))
        return rows
    return [row(number, [airing(number, when) for when in range(start, start + duration, SLOT)])
            for number in (1, 2)]


class FillFixture:
    def __init__(self, namespace, opening=START):
        self.namespace = namespace
        self.opening = opening
        self.incomplete = True
        self.requested_windows = []

    def verify_status(self):
        return dict(identity_verified=True, version=VERSION)

    def public_channels(self):
        return catalog()

    def guide_window(self, start, duration):
        self.requested_windows.append((start, duration))
        return guide_rows(start, duration, self.opening, incomplete=self.incomplete)

    def scheduled_jobs(self):
        return []

    def files_page(self, limit=100, offset=0):
        return dict(items=[], total=0)

    def recording_episodes(self):
        return []


FORUM33_VISIBLE = 7774
FORUM33_EVENTS = 15122


def forum33_catalog():
    rows = [dict(source_id=SOURCE, id=str(number), number=str(number),
                 name=f'Fixture channel {number}', hidden=number > FORUM33_VISIBLE,
                 station_id=f'fixture-{number}')
            for number in range(1, FORUM33_VISIBLE + 8 + QUARANTINED + 1)]
    for row in rows[4650:5348]:
        del row['station_id']
    rows.extend(dict(row, name='Conflicting channel') for row in rows[-QUARANTINED:])
    rows.append(dict(rows[0]))
    return rows


def forum33_rows(start, opening, *, incomplete=True, suffix=''):
    slot = (start - opening) // SLOT
    if not incomplete:
        return [dict(Channel=dict(DeviceID=SOURCE, ChannelID=str(number)),
                     Airings=[dict(ProgramID=f'fixture-{number}-{start}', Time=start, Duration=SLOT,
                                   Title=f'Fixture listing {number} at slot {slot}{suffix}')])
                for number in (1, 2)]

    def row(number, airings):
        return dict(Channel=dict(DeviceID=SOURCE, ChannelID=str(number)), Airings=airings)

    def airing(number, when):
        return dict(ProgramID=f'fixture-{number}-{when}', Time=when, Duration=SLOT,
                    Title=f'Fixture listing {number} at slot {slot}{suffix}')

    station_listings = 412 if slot == 2 else 411
    qualified_listings = 5040 - station_listings if slot == 2 else 5041 - station_listings
    excluded_station_airings = 617
    filtered_count = 2226 if slot == 2 else 2227
    rows = []
    for number in range(1, 7351):
        airings = []
        if number <= qualified_listings or 4650 < number <= 4650 + station_listings:
            airings.append(airing(number, start))
        if (number <= filtered_count - excluded_station_airings
                or 4650 < number <= 4650 + excluded_station_airings):
            airings.append(airing(number, start - 2 * SLOT))
        rows.append(row(number, airings))
    rows.extend(row(FORUM33_VISIBLE + 8 + offset, []) for offset in range(1, QUARANTINED + 1))
    # Three illustrative field failures. The actual reporter fields are unknown.
    rows.extend((None, row(7, {}), {'Channel': {'DeviceID': SOURCE, 'ChannelID': 4}, 'Airings': []}))
    return rows


class Forum33Fixture(FillFixture):
    def __init__(self, namespace):
        super().__init__(namespace)
        self.suffix = ''
        self.requests_this_read = 0

    def verify_status(self):
        self.requests_this_read = 0
        return super().verify_status()

    def public_channels(self):
        return forum33_catalog()

    def guide_window(self, start, duration):
        assert duration == SLOT
        self.requested_windows.append((start, duration))
        self.requests_this_read += 1
        return forum33_rows(start, self.opening, incomplete=self.incomplete, suffix=self.suffix)

    def monotonic(self):
        return 5 if self.incomplete and self.requests_this_read >= 3 else 0

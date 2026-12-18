"""Generated, source-distinct metadata shared by the offline and native Guide tests."""

SLOT = 1800
BLOCK = 12 * SLOT
START = 1_800_000_000 // BLOCK * BLOCK
NUMBERS = ('2.1', '2.2', '2.3', '2.4', '2.5')
SOURCE_A, SOURCE_B = 'HDHR-fixture-a', 'HDHR-fixture-b'
VERSION = '2026.10.24.0621'


def catalog():
    def channel(source, number):
        antenna = 'A' if source == SOURCE_A else 'B'
        return dict(source_id=source, id=f'{antenna}-{number}', number=number, name=f'Fixture {number}',
                    source_name=f'Fixture HDHR {antenna}', station_id=f'station-{number}')

    # The lineup is A-first and in reverse display order. The Guide feed is B-first.
    rows = [channel(source, number) for source in (SOURCE_A, SOURCE_B) for number in reversed(NUMBERS)]
    rows.extend((channel(SOURCE_A, '2.10'), channel(SOURCE_A, '88.1')))
    return rows


def titles(source, number, slot):
    if number == '2.1' and source == SOURCE_B:
        return 'Fixture B only'
    if number == '2.2' and (slot % 2 == 0) == (source == SOURCE_A):
        return 'Fixture A complement' if source == SOURCE_A else 'Fixture B stationless complement'
    if number == '2.3':
        return 'Fixture B wins' if source == SOURCE_B else 'Fixture A conflicting'
    if number == '2.10':
        return 'Fixture distinct minor ten'
    return None


def guide_rows(start, duration, *, empty_source=None):
    rows = []
    for channel in reversed(catalog()):
        source, number = channel['source_id'], channel['number']
        if number == '88.1' or (source, number) == (SOURCE_B, '2.4'):
            continue  # One number wholly omitted, another supplied by only one source.
        fields = dict(DeviceID=source, ChannelID=channel['id'], Number=number, Name=channel['name'],
                      Station='' if (source, number) == (SOURCE_B, '2.2') else channel['station_id'])
        airings = []
        for when in range(start, start + duration, SLOT):
            title = titles(source, number, when // SLOT)
            if title and source != empty_source:
                airings.append(dict(ProgramID=f'fixture-{number}-{when}', Title=title, Time=when,
                                    Duration=SLOT, Summary='Generated Guide parity fixture.',
                                    Categories=['Series'], SeriesID='SH-fixture'))
        rows.append(dict(Channel=fields, Airings=airings))
    return rows


class MetadataFixture:
    def __init__(self, namespace, *, empty_source=None):
        self.namespace = namespace
        self.empty_source = empty_source
        self.requested_windows = []

    def verify_status(self):
        return dict(identity_verified=True, version=VERSION)

    def public_channels(self):
        return catalog()

    def guide_window(self, start, duration):
        self.requested_windows.append((start, duration))
        return guide_rows(start, duration, empty_source=self.empty_source)

    def scheduled_jobs(self):
        return []

    def files_page(self, limit=100, offset=0):
        return dict(items=[], total=0)

    def recording_episodes(self):
        return []

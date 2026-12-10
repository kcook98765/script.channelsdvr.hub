from datetime import datetime
from unittest import TestCase
from zoneinfo import ZoneInfo

from channels_dvr.manual_timer import ManualTimer, resolve_local_start


def _assert_fixed_utc_parity():
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    stamp = datetime(2026, 12, 10, 8, 15)
    assert resolve_local_start(stamp, timezone.utc) == resolve_local_start(stamp, ZoneInfo('UTC'))
from channels_dvr.recording_commands import MAX_LEAD, MIN_LEAD, RecordingError


class ManualTimerTests(TestCase):
    utc = ZoneInfo("UTC")
    wall = datetime(2026, 12, 10, 9, 7)
    start = 1796893620

    def timer(self, **overrides):
        options = dict(channel="28.1", title="Kodi Hub manual timer qualification", wall=self.wall,
                       zone=self.utc, duration_minutes=3,
                       public_channels=[{"number": "28.1", "id": "28.1"}],
                       now=self.start - 3600)
        return ManualTimer.build(**(options | overrides))

    def test_relative_preview_fixed_utc_has_no_false_fold(self):
        _assert_fixed_utc_parity()

    def test_gap_and_fold(self):
        zone = ZoneInfo("America/Los_Angeles")
        with self.assertRaisesRegex(ValueError, "skipped"):
            resolve_local_start(datetime(2026, 3, 8, 2, 15), zone)
        repeated = datetime(2026, 11, 1, 1, 15)
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            resolve_local_start(repeated, zone)
        self.assertEqual(resolve_local_start(repeated, zone, fold=1)
                         - resolve_local_start(repeated, zone, fold=0), 3600)
        with self.assertRaisesRegex(ValueError, "invalid"):
            resolve_local_start(datetime(2026, 11, 1, 4), zone, fold=1)
        with self.assertRaisesRegex(ValueError, "invalid"):
            resolve_local_start(repeated.replace(tzinfo=zone), zone)

    def test_qualified_exact_payload_and_round_trip(self):
        timer = self.timer()
        expected = {"Name": "Kodi Hub manual timer qualification", "Time": self.start,
                    "Duration": 180, "Channels": ["28.1"],
                    "Airing": {"Channel": "28.1", "Duration": 180, "Source": "manual",
                               "Time": self.start, "Title": "Kodi Hub manual timer qualification"}}
        self.assertEqual(timer.payload(), expected)
        timer.payload()["Airing"]["Time"] = 0
        self.assertEqual(timer.payload(), expected)
        self.assertEqual(timer.job_id, "1796893620-ch28.1")

    def test_input_and_future_limits(self):
        for bad in (False, 0, 241, 1.0):
            with self.assertRaisesRegex(ValueError, "invalid_duration"):
                self.timer(duration_minutes=bad)
        for count in (1, 240):
            self.assertEqual(self.timer(duration_minutes=count).duration, count * 60)
        for lead in (MIN_LEAD, MAX_LEAD):
            self.timer(now=self.start - lead)
        for lead in (MIN_LEAD - 1, MAX_LEAD + 1):
            with self.assertRaisesRegex(RecordingError, "near_start"):
                self.timer(now=self.start - lead)
        for channels in ([], [{"number": "28.1", "id": "another"}],
                         [{"number": "28.1", "id": "28.1"}] * 2):
            with self.assertRaisesRegex(ValueError, "unqualified_channel"):
                self.timer(public_channels=channels)

    def test_exact_calendar_and_preflight(self):
        timer = self.timer()
        proof = timer.payload() | {"ID": timer.job_id, "Channel": "", "Failed": False}
        public = {"id": timer.job_id, "start_time": timer.start, "end_time": timer.end}
        before = {"ID": "prior", "Time": timer.start - 180, "Duration": 180}
        before_public = {"id": "prior", "start_time": timer.start - 180, "end_time": timer.start}
        timer.preflight([before], [before_public], now=self.start - 3600)
        options = dict(response=proof, detail=proof, internal_before=[before],
                       public_before=[before_public], internal_after=[before, proof],
                       public_after=[before_public, public], now=self.start - 3600)
        self.assertTrue(timer.calendar_matches(**options))
        for changes in (dict(response=None), dict(detail=proof | {"Running": True}),
                        dict(detail=proof | {"FileID": "linked"}),
                        dict(public_after=[before_public, public | {"end_time": timer.end + 1}]),
                        dict(internal_after=[before, proof, proof]),
                        dict(detail=proof | {"Channel": "28.2"}),
                        dict(detail=proof | {"Airing": proof["Airing"] | {"ProgramID": "epg"}})):
            self.assertFalse(timer.calendar_matches(**(options | changes)))
        with self.assertRaisesRegex(RecordingError, "baseline_conflict"):
            timer.preflight([proof], [public], now=self.start - 3600)
        with self.assertRaisesRegex(RecordingError, "baseline_conflict"):
            timer.preflight([before | {"Duration": 181}],
                            [before_public | {"end_time": timer.start + 1}],
                            now=self.start - 3600)

    def test_cleanup_needs_fresh_future_detail_and_returned_new_id(self):
        timer = self.timer()
        row = timer.payload() | {"ID": timer.job_id}
        clean = dict(response=row, detail=row, internal_before=[], public_before=[], now=self.start - 3600)
        self.assertTrue(timer.can_clean_up(**clean))
        self.assertFalse(timer.can_clean_up(**(clean | {"response": None})))
        self.assertFalse(timer.can_clean_up(**(clean | {"now": self.start - 90})))
        self.assertFalse(timer.can_clean_up(**(clean | {"detail": row | {"ID": "unrelated"}})))
        self.assertFalse(timer.can_clean_up(**(clean | {"internal_before": [row]})))

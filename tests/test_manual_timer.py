from datetime import datetime, timezone
from unittest import TestCase, skipIf
from unittest.mock import Mock

from channels_dvr.manual_timer import ManualTimer, resolve_local_start
from channels_dvr.python_compat import ZoneInfo
from channels_dvr.recording_commands import MAX_LEAD, MIN_LEAD, RecordingError


class ManualTimerTests(TestCase):
    utc = timezone.utc
    wall = datetime(2026, 12, 10, 9, 7)
    start = 1796893620

    def timer(self, **overrides):
        options = dict(channel="28.1", title="Kodi Hub manual timer qualification", wall=self.wall,
                       zone=self.utc, duration_minutes=3,
                       public_channels=[{"number": "28.1", "id": "28.1"}],
                       now=self.start - 3600)
        return ManualTimer.build(**{**options, **overrides})

    def test_relative_preview_fixed_utc_has_no_false_fold(self):
        stamp = datetime(2026, 12, 10, 8, 15)
        epoch = resolve_local_start(stamp, timezone.utc)
        self.assertEqual(epoch, int(stamp.replace(tzinfo=timezone.utc).timestamp()))
        if ZoneInfo is not None:
            self.assertEqual(epoch, resolve_local_start(stamp, ZoneInfo('UTC')))

    def test_exact_build_gate_uses_live_status_not_configured_version(self):
        import io
        import json
        from email.message import Message

        from channels_dvr.recording_http import ChannelsRecordingClient

        for build, allowed in (("2026.10.24.0621", True), ("2026.12.10.1340", True),
                               ("2026.12.10.1341", False), ("2026.12.10.1340-rc1", False)):
            with self.subTest(build=build):
                headers = Message()
                headers["Content-Type"] = "application/json"
                reply = io.BytesIO(json.dumps({"version": build}).encode("ascii"))
                reply.headers, reply.status = headers, 200
                opener = Mock()
                opener.open.return_value = reply
                client = ChannelsRecordingClient("http://192.0.2.10:8089",
                    namespace="test", expected_version="2026.10.24.0621", opener=opener)
                with self.assertRaisesRegex(RecordingError, "schema_unqualified"):
                    client.require_manual_build()
                self.assertEqual(client.verify_status()["version"], build)
                if allowed:
                    client.require_manual_build()
                else:
                    with self.assertRaisesRegex(RecordingError, "schema_unqualified"):
                        client.create_manual_job(self.timer(), confirmed=True)
                self.assertEqual([call.args[0].get_method() for call in opener.open.call_args_list], ["GET"])

    @skipIf(ZoneInfo is None, "requires stdlib IANA timezone support")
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
        proof = {**timer.payload(), "ID": timer.job_id, "Channel": "", "Failed": False}
        public = {"id": timer.job_id, "start_time": timer.start, "end_time": timer.end}
        before = {"ID": "prior", "Time": timer.start - 180, "Duration": 180}
        before_public = {"id": "prior", "start_time": timer.start - 180, "end_time": timer.start}
        timer.preflight([before], [before_public], now=self.start - 3600)
        options = dict(response=proof, detail=proof, internal_before=[before],
                       public_before=[before_public], internal_after=[before, proof],
                       public_after=[before_public, public], now=self.start - 3600)
        self.assertTrue(timer.calendar_matches(**options))
        for changes in (dict(response=None), dict(detail={**proof, "Running": True}),
                        dict(detail={**proof, "FileID": "linked"}),
                        dict(public_after=[before_public, {**public, "end_time": timer.end + 1}]),
                        dict(internal_after=[before, proof, proof]),
                        dict(detail={**proof, "Channel": "28.2"}),
                        dict(detail={**proof, "Airing": {**proof["Airing"], "ProgramID": "epg"}})):
            self.assertFalse(timer.calendar_matches(**{**options, **changes}))
        with self.assertRaisesRegex(RecordingError, "baseline_conflict"):
            timer.preflight([proof], [public], now=self.start - 3600)
        with self.assertRaisesRegex(RecordingError, "baseline_conflict"):
            timer.preflight([{**before, "Duration": 181}],
                            [{**before_public, "end_time": timer.start + 1}],
                            now=self.start - 3600)

    def test_cleanup_needs_fresh_future_detail_and_returned_new_id(self):
        timer = self.timer()
        row = {**timer.payload(), "ID": timer.job_id}
        clean = dict(response=row, detail=row, internal_before=[], public_before=[], now=self.start - 3600)
        self.assertTrue(timer.can_clean_up(**clean))
        self.assertFalse(timer.can_clean_up(**{**clean, "response": None}))
        self.assertFalse(timer.can_clean_up(**{**clean, "now": self.start - 90}))
        self.assertFalse(timer.can_clean_up(**{**clean, "detail": {**row, "ID": "unrelated"}}))
        self.assertFalse(timer.can_clean_up(**{**clean, "internal_before": [row]}))

    def test_scheduled_row_cancellation_checks_exact_saved_job_and_time(self):
        from channels_dvr.live_loader import DevelopmentConfig
        from channels_dvr.recording_worker import RecordingWorker

        timer = self.timer()
        config = DevelopmentConfig.from_address('192.0.2.10')
        worker = RecordingWorker(config, '/unused-fixture', clock=lambda: self.start - 3600)
        self.addCleanup(worker.close)
        worker._storage = Mock()
        worker._transport = Mock()
        worker._restore = Mock()
        worker._client = Mock()
        worker._command = Mock()
        worker._command.private_checkpoint.return_value = {'returned_id': timer.job_id}
        worker._command.cancel_owned.return_value = 'cancelled'
        worker._plan = timer
        for job_id, start in ((timer.job_id, timer.start + 1), ('another-job', timer.start)):
            with self.subTest(job_id=job_id, start=start), self.assertRaisesRegex(RecordingError, 'ownership_unverified'):
                worker._execute('cancel', None, worker._token, True, job_id=job_id, job_start=start)
        worker._command.cancel_owned.assert_not_called()
        result = worker._execute('cancel', None, worker._token, True, job_id=timer.job_id, job_start=timer.start)
        self.assertEqual(result.state, 'cancelled')
        worker._client.client.require_manual_build.assert_called()
        worker._command.cancel_owned.assert_called_once_with(confirmed=True)

    def test_persisted_manual_type_and_exact_receipt_survive_reopen(self):
        from channels_dvr.recording_commands import RecordingCommand
        from channels_dvr.recording_journal import journal_state

        timer = self.timer()
        self.assertEqual(ManualTimer.from_checkpoint(timer.checkpoint_data()).payload(), timer.payload())

        class Client:
            server_binding_sha256 = "1" * 64
            row = None
            attempts = 0
            deletes = 0
            valid_receipt = True

            def verify_status(self):
                return None

            def jobs(self):
                return [self.row] if self.row else []

            def public_jobs(self):
                return [{"id": timer.job_id, "start_time": timer.start, "end_time": timer.end}] if self.row else []

            def job_detail(self, job_id):
                assert job_id == timer.job_id
                return self.row

            def create_job(self, plan, *, confirmed):
                assert confirmed is True and plan is timer
                self.attempts += 1
                self.row = {**timer.payload(), "ID": timer.job_id}
                return self.row if self.valid_receipt else {"ID": timer.job_id}

            def cancel_job(self, job_id, *, expected_start, confirmed):
                assert (job_id, expected_start, confirmed) == (timer.job_id, timer.start, True)
                self.deletes += 1
                self.row = None

        clock = lambda: timer.start - 3600
        for good in (False, True):
            with self.subTest(exact_receipt=good):
                client, saved = Client(), []
                client.valid_receipt = good

                def checkpoint(state):
                    active = {"command": state, "manual_timer": timer.checkpoint_data(), "lifecycle_seq": 1}
                    journal_state(dict(version=2, active=active, history=[],
                                       server_binding_sha256=client.server_binding_sha256))
                    saved.append(state)

                command = RecordingCommand(client, timer, clock=clock, checkpoint=checkpoint,
                                           baseline_check=timer.preflight, exact_receipt=True)
                self.assertEqual(command.schedule(confirmed=True), "owned" if good else "create_unknown")
                self.assertEqual(saved[0]["state"], "create_unknown")
                self.assertIsNone(saved[0]["returned_id"])
                restored = RecordingCommand.resume_for_reconciliation(client, timer, saved[-1], clock=clock)
                if good:
                    self.assertEqual(restored.cancel_owned(confirmed=True), "cancelled")
                    self.assertEqual(client.deletes, 1)
                else:
                    self.assertIsNone(saved[-1]["returned_id"])
                    self.assertEqual(restored.reconcile(), "create_unknown")
                    with self.assertRaisesRegex(RecordingError, "ownership"):
                        restored.cancel_owned(confirmed=True)
                    self.assertEqual(client.deletes, 0)
                self.assertEqual(client.attempts, 1)

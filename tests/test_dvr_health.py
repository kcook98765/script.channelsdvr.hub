import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from channels_dvr.dvr_health import CHECKS, collect

CONFIG = SimpleNamespace(namespace='host')


def dashboard(resources=None, coherent=True):
    sample = SimpleNamespace(version='test', coherent=coherent)
    def read(*, progress):
        for name, value in resources or ():
            progress(name, value)
        return sample
    return Mock(return_value=SimpleNamespace(read=read))


class DVRHealthTests(unittest.TestCase):
    def test_report_keeps_readable_empty_separate_from_unknown(self):
        progress = Mock()
        report = dashboard((('server', ()), ('dvr', (('storage', None),)),
                            ('activity', (('streams', 0),)), ('sources', ()), ('passes', None)))
        backend = Mock()
        backend.verify_status.return_value = {'version': 'test'}
        backend.public_channels.return_value = []
        backend.scheduled_jobs.return_value = []
        state = collect(CONFIG, lambda: False, progress, dashboard=report,
                        metadata=lambda config: backend)
        self.assertEqual(tuple(name for name, _ in state), CHECKS)
        self.assertEqual(dict(state), {'server':'pass', 'dvr':'skip', 'activity':'pass',
                         'sources':'pass', 'passes':'fail', 'lineup':'pass', 'guide':'skip', 'jobs':'pass'})
        backend.guide_window.assert_not_called()

    def test_incoherent_snapshot_discards_provisional_results(self):
        metadata = Mock()
        report = dashboard((('server', ()), ('sources', ())), coherent=False)
        result = collect(CONFIG, lambda: False, Mock(), dashboard=report, metadata=metadata)
        self.assertEqual(dict(result)['server'], 'fail')
        self.assertTrue(all(value == 'skip' for _, value in result[1:]))
        metadata.assert_not_called()

    def test_cancelled_run_does_not_proceed_to_metadata(self):
        metadata = Mock()
        self.assertEqual(collect(CONFIG, lambda: True, Mock(), dashboard=dashboard(),
                                 metadata=metadata), ())
        metadata.assert_not_called()

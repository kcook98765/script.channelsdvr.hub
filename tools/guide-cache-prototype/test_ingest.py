from pathlib import Path
import tempfile
import unittest

from guide_store import BLOCK, scoped, search
from ingest import fill
from test_guide_store import START
from test_metadata_repository import FakeClient, guide
from channels_dvr.metadata_http import MetadataError


class IngestTests(unittest.TestCase):
    def test_oversized_batch_splits_and_builds_late_range(self):
        c = FakeClient()
        c.windows = [[guide(start=START, duration=1800)], MetadataError('response_too_large')]
        c.windows += [[guide(start=START+BLOCK+i*1800, duration=1800, title='Future match')]
                      for i in range(12)]
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'local.sqlite'
            ident=fill(c,origin='http://192.0.2.1:8089',path=path, aligned_start=START,
                       observed_at=START,blocks=2)
            with scoped(path,ident) as db:
                self.assertEqual(START+BLOCK,search(db,'Future match',now=START)[0][0][3])
        self.assertEqual(12,sum(x[0]=='guide' and x[2]==1800 for x in c.calls))
        self.assertEqual('status',c.calls[-1][0])

    def test_disconnect_fences_staged_publication(self):
        c = FakeClient()
        c.windows = [[guide(start=START,duration=1800)]]
        active=[True]
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'local.sqlite'
            with self.assertRaises(ValueError):
                fill(c,origin='http://192.0.2.1:8089',path=path,aligned_start=START,
                     observed_at=START,blocks=1,cancelled=lambda:not active[0],
                     pace=lambda:active.pop() if len(active)>1 else active.__setitem__(0,False))
            self.assertFalse(path.exists())

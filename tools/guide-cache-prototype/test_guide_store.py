import contextlib
from pathlib import Path
import tempfile,time
import unittest
from guide_store import (BLOCK, MAX_BLOCKS, publish, scope_key, scoped, rows_in_window, search)

START=1987200000
SCOPE=scope_key('http://192.0.2.1:8089','synthetic','2026.12.10.1340')
START-=START%BLOCK

def fixture(count, stations=1):
    for block in range(count):
        start=START+BLOCK*block
        title='Late film' if block == 65 else 'Regular episode'
        yield start, ((f's{station//250}',str(station),f'p{i}',start+i*1800,
            start+i*1800+1800,title,'Original synthetic synopsis for local searching.')
            for i in range(12) for station in range(stations))


class CacheTests(unittest.TestCase):
    def test_late_guide_and_search_reopen_without_network(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'guide.sqlite'
            publish(path,SCOPE,START,START,fixture(MAX_BLOCKS),expected_blocks=MAX_BLOCKS)
            with scoped(path,SCOPE) as db:
                point=START+65*BLOCK
                self.assertEqual('Late film',rows_in_window(db,point,point+1800,(('s0','0'),))[0][-1])
                rows, limited=search(db,'late FILM',now=START,limit=5)
                self.assertTrue(limited)
                self.assertEqual(point,rows[0][3])
                self.assertEqual(84,db.execute('SELECT count(*) FROM coverage').fetchone()[0])
            with self.assertRaises(ValueError), scoped(path, 'f'*64):
                pass

    def test_failure_and_cancellation_preserve_prior_file(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'guide.sqlite'
            publish(path,SCOPE,START,START,fixture(2),expected_blocks=2)
            original=path.read_bytes()
            def fail():
                yield from fixture(1)
                raise OSError('synthetic read failed')
            with self.assertRaises(OSError):
                publish(path,SCOPE,START,START,fail(),expected_blocks=2)
            with self.assertRaises(ValueError):
                publish(path,SCOPE,START,START,fixture(3),expected_blocks=3,cancelled=lambda:True)
            with self.assertRaises(ValueError):
                publish(path,SCOPE,START,START,fixture(1),expected_blocks=2)
            self.assertEqual(original,path.read_bytes())
            self.assertEqual([path],list(path.parent.iterdir()))

    def test_untrusted_query_and_partial_boundaries(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'guide.sqlite'
            publish(path,SCOPE,START,START,fixture(2),expected_blocks=2)
            with scoped(path,SCOPE) as db:
                self.assertEqual(([],False),search(db,"' OR 1=1 --",now=START))
                with self.assertRaises(ValueError):
                    rows_in_window(db,START,START+BLOCK+1,(('s0','0'),))
            with self.assertRaises(ValueError):
                publish(path,SCOPE,START,START,[(START+BLOCK,())],expected_blocks=1)


if __name__=='__main__':unittest.main()

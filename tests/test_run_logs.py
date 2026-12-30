import json
import sqlite3
import unittest

from app.run_logs import (
    DIAGNOSTIC_LOGS_PER_RUN, MAX_BYTES_PER_RUN, MAX_LOGS_PER_RUN, MEDIA_ROWS_PER_STATUS, RunLogStore,
)


class TestRunLogWorkspace(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:', isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.store = RunLogStore(self.db)

    def test_read_older_retained_rows_without_changing_forward_cursor(self):
        ids = ['run-a', 'run-b']
        for i in range(250):
            for rid in ids:
                self.store.append(rid, f'INFO Downloaded /Photos/{i}.JPG')
        latest = self.store.read(ids[0])
        older = self.store.read(ids[0], before=latest['rows'][0]['seq'])
        self.assertEqual(len(latest['rows']), 200)
        self.assertEqual(len(older['rows']), 50)
        all_rows = older['rows'] + latest['rows']
        self.assertEqual([r['message'] for r in all_rows],
                         [f'INFO Downloaded /Photos/{i}.JPG' for i in range(250)])
        self.assertEqual({r['run_id'] for r in all_rows}, {ids[0]})
        self.assertEqual(older['counts']['download'], 250)
        self.store.append(ids[0], 'ERROR new log')
        self.assertEqual([r['message'] for r in self.store.read(ids[0], after=latest['cursor'])['rows']],
                         ['ERROR new log'])
        for invalid in (0, -1, True, 1.2, 2**63):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.store.read(ids[0], before=invalid)
        with self.assertRaises(ValueError):
            self.store.read(ids[0], before=20, after=1)

    def test_file_noise_cannot_displace_late_http_evidence_or_outcomes(self):
        rid = 'run-a'
        for i in range(MAX_LOGS_PER_RUN):
            self.store.append(rid, f'INFO Downloaded /Photos/{i}.JPG')
        self.assertTrue(self.store.read(rid)['truncated'])
        for i in range(DIAGNOSTIC_LOGS_PER_RUN * 2):
            self.store.append(rid, f'WARNING timeout {i}')
        evidence = '2026-12-30 01:00:00 WARNING  Media download response: HTTP 410; component=asset-original; file=IMG_410.HEIC'
        self.assertTrue(self.store.append(rid, evidence))
        # A fresh store reconstructs each independent budget from persisted rows.
        reopened = RunLogStore(self.db)
        self.assertFalse(reopened.append(rid, 'ERROR beyond limit'))
        engine_result = '引擎步骤完成（action=backup, exit=0）'
        run_result = '任务结束：status=incomplete fault=incomplete'
        self.assertTrue(reopened.append(rid, engine_result, level='info', category='system'))
        self.assertTrue(reopened.append(rid, run_result, level='error', category='error'))
        cleanup = 'WARNING Cleanup held: 检测到未核验的文件'
        self.assertTrue(reopened.append(rid, cleanup))
        errors = reopened.read(rid, category='error')
        media = [r for r in errors['rows'] if 'media_http' in r]
        self.assertEqual(len(media), 1)
        self.assertEqual(media[0]['message'], evidence)
        self.assertEqual(media[0]['media_http'], {'status': 410, 'kind': 'asset', 'version': 'original', 'file': 'IMG_410.HEIC'})
        self.assertEqual(errors['rows'][-1]['message'], run_result)
        self.assertEqual(reopened.read(rid)['rows'][-3]['message'], engine_result)
        output = [json.loads(row) for row in ''.join(reopened.iter_export(rid, 'jsonl')).splitlines()]
        self.assertEqual([r['message'] for r in output[-3:]], [engine_result, run_result, cleanup])
        self.assertTrue(all(set(r) == {'seq', 'run_id', 'at', 'level', 'category', 'message'} for r in output))

    def test_media_burst_leaves_room_for_new_response_codes(self):
        evidence = 'WARNING Media download response: HTTP {}; component={}; file={}'
        for i in range(100):
            self.assertEqual(i < MEDIA_ROWS_PER_STATUS, self.store.append(
                'run-a', evidence.format(410, 'asset-original' if i % 2 else 'live-small', f'IMG_{i}.HEIC'),
            ))
        reopened = RunLogStore(self.db)
        self.assertFalse(reopened.append('run-a', evidence.format(410, 'asset-original', 'another.HEIC')))
        self.assertTrue(reopened.append('run-a', evidence.format(429, 'live-original', 'IMG_rate.MOV')))
        result = reopened.read('run-a')
        self.assertTrue(result['truncated'])
        self.assertEqual([r['media_http']['status'] for r in result['rows'] if 'media_http' in r],
                         [410] * MEDIA_ROWS_PER_STATUS + [429])
        self.assertEqual(len(result['rows']), MEDIA_ROWS_PER_STATUS + 2)

        # Under either row or byte pressure, media groups share the old overall error allowance.
        for rid, trail in [('many-short', 'a'), ('many-long', '长' * 380)]:
            for i in range(MAX_LOGS_PER_RUN):
                reopened.append(rid, f'INFO Downloaded /Photos/{i}{trail}.JPG')
                reopened.append(rid, f'WARNING timeout {i}{trail}')
                reopened.append(rid, f'WARNING Cleanup held: {i}{trail}')
                reopened.append(rid, evidence.format(400+i % 200, 'asset-original', f'{i}{trail}.HEIC'))
            messages = [row['message'] for row in
                        map(json.loads, ''.join(reopened.iter_export(rid, 'jsonl')).splitlines())]
            self.assertLessEqual(len(messages), MAX_LOGS_PER_RUN)
            self.assertLessEqual(sum(len(message.encode('utf-8')) for message in messages), MAX_BYTES_PER_RUN)

    def test_only_engine_record_sets_media_http_metadata(self):
        other_messages = [
            'WARNING Could not download /archive/HTTP 410.png: timeout',
            'ERROR Gone (410)',
            'ERROR Service error (410)',
            'WARNING Could not download /archive/Media download response: HTTP 410; component=asset-original; file=no.jpg',
            'WARNING Media download response: HTTP 410; component=live-alternative; file=IMG.JPG',
            'INFO  Downloaded /archive/Media download response: HTTP 410; component=asset-original; file=no.jpg',
        ]
        for message in other_messages:
            self.assertTrue(self.store.append('run-a', message))
        rows = self.store.read('run-a')['rows']
        self.assertEqual([r['message'] for r in rows], other_messages)
        self.assertTrue(all('media_http' not in r for r in rows))


if __name__ == '__main__':
    unittest.main()

class TestHistoryPruning(unittest.TestCase):
    def test_partial_retention_is_persistent_and_present_in_both_exports(self):
        db=sqlite3.connect(':memory:',isolation_level=None)
        db.row_factory=sqlite3.Row
        self.addCleanup(db.close)
        store=RunLogStore(db)
        store.append('old','WARNING Media download response: HTTP 410; component=asset-original; file=photo.JPG')
        store.append('old','INFO downloaded later')
        store.append('new','INFO new run')
        self.assertEqual(store.prune_old(max_rows=2),1)
        store=RunLogStore(db)
        self.assertTrue(store.read('old')['truncated'])
        self.assertTrue(store.read('old')['history_pruned'])
        self.assertEqual(store.read('old')['counts']['error'],0)
        self.assertFalse(store.read('new')['truncated'])
        self.assertIn('留存提示',next(store.iter_export('old')))
        self.assertEqual(json.loads(next(store.iter_export('old','jsonl')))['type'],'retention_notice')
        store.delete_run('old')
        self.assertFalse(store.read('old')['history_pruned'])

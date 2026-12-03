import gzip
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from model.package_worker import bucket_key, package


class PackagingTests(unittest.TestCase):
    def test_hash_utf8_fixtures(self):
        fixtures = {'': 7621, 'rates/hero/|1': 6349, 'profiles/player/123': 6722,
                    'teams/Тест': 4742, '🎮/英雄': 7369}
        for key, bucket in fixtures.items():
            self.assertEqual(bucket_key(key), f'bucket:{bucket}')

    def test_bucketed_import_is_repeatable_and_cleans_inactive_snapshots(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            coefficients = {'schema_version': 1, 'generated_at': 123}
            state = {'version': 1, 'as_of': 123, 'cutoff': 100, 'params': {},
                     'rates': {'hero': [['|1', 1, 2], ['7.40|1', 3, 4]]},
                     'profiles': {'player': [['123', 5, 6]]},
                     'teams': [['Тест', 7, 8]]}
            (root / 'coefficients.json').write_text(json.dumps(coefficients))
            with gzip.open(root / 'feature-state.json.gz', 'wt') as target:
                json.dump(state, target)
            db = sqlite3.connect(':memory:')
            plain = package(root, root / 'plain.sql', pooled_only=True)
            db.executescript((root / 'plain.sql').read_text())
            expected = dict(db.execute('SELECT key,payload FROM model_entries'))
            bucketed = package(root, root / 'bucketed.sql', pooled_only=True, bucketed=True)
            self.assertNotEqual(plain['version'], bucketed['version'])
            sql = (root / 'bucketed.sql').read_text()
            self.assertLess(sql.index('INSERT INTO model_active'), sql.index('DELETE FROM model_entries'))
            db.executescript(sql)
            db.executescript(sql)
            self.assertEqual(db.execute('SELECT version FROM model_active').fetchall(), [(bucketed['version'],)])
            metadata = json.loads(db.execute('SELECT payload FROM model_metadata').fetchone()[0])
            self.assertEqual(metadata['storage'], 'fnv1a8192')
            decoded = {}
            for key, payload in db.execute('SELECT key,payload FROM model_entries'):
                values = json.loads(payload)
                self.assertTrue(all(bucket_key(exact) == key for exact in values))
                decoded.update(values)
            self.assertEqual(decoded, {key: json.loads(value) for key, value in expected.items()})
            self.assertEqual(bucketed['raw_entries'], len(expected))
            self.assertEqual(db.execute('SELECT count(*) FROM model_entries').fetchone()[0], bucketed['entries'])
            self.assertLessEqual(bucketed['entries'], 8192)
            self.assertEqual(db.execute('SELECT count(*) FROM model_metadata').fetchone()[0], 1)
            db.close()


if __name__ == '__main__':
    unittest.main()

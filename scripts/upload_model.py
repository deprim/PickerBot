"""Upload a bucketed model export to the authenticated Worker endpoint."""
import argparse
import concurrent.futures
import json
import os
import sqlite3
import time
import urllib.error
import urllib.request
from contextlib import closing
from pathlib import Path


def upload(sql: Path, url: str, secret: str) -> str:
    if not url.startswith('https://') or not secret:
        raise ValueError('Provide an HTTPS model upload URL and secret')
    with closing(sqlite3.connect(':memory:')) as db:
        db.executescript(sql.read_text())
        version, metadata = db.execute('SELECT version,payload FROM model_metadata').fetchone()
        rows = [{'key': key, 'payload': json.loads(payload)} for key, payload in db.execute(
            'SELECT key,payload FROM model_entries WHERE version=? ORDER BY key', (version,))]
    def post(payload):
        body = json.dumps({'version': version, **payload}, separators=(',', ':')).encode()
        for attempt in range(4):
            req = urllib.request.Request(url, data=body, headers={
                'Authorization': 'Bearer ' + secret, 'Content-Type': 'application/json',
                'User-Agent': 'PickerBot/0.1 (daily model update)'})
            try:
                with urllib.request.urlopen(req, timeout=30) as response:
                    if not json.load(response).get('ok'):
                        raise ValueError('Model upload response was unsuccessful')
                return
            except urllib.error.HTTPError as error:
                code = error.code
                error.close()
                if code not in (429, 500, 502, 503, 504) or attempt == 3:
                    raise RuntimeError(f'Model upload HTTP {code}') from None
            except (urllib.error.URLError, TimeoutError):
                if attempt == 3:
                    raise RuntimeError('Model upload transport failed') from None
            time.sleep(2**attempt)
    post({'action': 'start', 'metadata': json.loads(metadata), 'entries': len(rows)})
    batches = [rows[offset:offset+25] for offset in range(0, len(rows), 25)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        for _ in pool.map(lambda batch: post({'action': 'batch', 'rows': batch}), batches):
            pass
    post({'action': 'activate'})
    return version


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sql', type=Path)
    args = parser.parse_args()
    print('Activated model', upload(args.sql, os.environ.get('MODEL_UPLOAD_URL', ''), os.environ.get('MODEL_UPDATE_SECRET', '')))

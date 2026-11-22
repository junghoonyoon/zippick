"""Install the verified transport patch locally with hash guards and backups."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

ROOT = Path(__file__).resolve().parents[1]
REVIEW = ROOT / 'outputs/https-source-repair-20261120/review'
TARGET = Path('/Users/jay/Documents/집픽')
ALLOWED = {'pipeline/shared_source_https.py', 'pipeline/shared_data.py', 'tests/test_shared_source_https.py'}
rows = json.loads((REVIEW / 'manifest.json').read_text())
assert {r['path'] for r in rows} == ALLOWED
for row in rows:
    target, source = TARGET / row['path'], REVIEW / row['path']
    before = hashlib.sha256(target.read_bytes()).hexdigest() if target.exists() else None
    assert before == row['beforeSha256'], ('Concurrent edit', row['path'])
    assert hashlib.sha256(source.read_bytes()).hexdigest() == row['afterSha256']
backup = TARGET / 'outputs/https-source-backup' / dt.datetime.now().strftime('%Y%m%d-%H%M%S')
for row in rows:
    target = TARGET / row['path']
    if target.exists():
        saved = backup / row['path']; saved.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, saved)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as temp:
        staged = Path(temp.name)
        temp.write((REVIEW / row['path']).read_bytes())
    try:
        os.chmod(staged, target.stat().st_mode if target.exists() else 0o644)
        os.replace(staged, target)
    finally:
        staged.unlink(missing_ok=True)
    assert hashlib.sha256(target.read_bytes()).hexdigest() == row['afterSha256']
print(json.dumps({'installed': len(rows), 'backup': str(backup), 'deployed': False}, ensure_ascii=False))

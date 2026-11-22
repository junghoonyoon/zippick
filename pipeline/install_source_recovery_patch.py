"""Apply three reviewed local fixes, preserving concurrent edits and backups."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

ROOT = Path(__file__).resolve().parents[1]
REVIEW = ROOT / 'outputs/source-recovery-20261120/review'
TARGET = Path('/Users/jay/Documents/집픽')
ALLOWED = {'pipeline/apartment_reconstruction.py', 'pipeline/renewal_regulatory_assessment.py', '앱화면/real-estate-search.html'}
manifest = json.loads((REVIEW / 'manifest.json').read_text())
assert {x['path'] for x in manifest} == ALLOWED
for row in manifest:
    assert hashlib.sha256((TARGET / row['path']).read_bytes()).hexdigest() == row['beforeSha256'], ('Concurrent edit', row['path'])
    assert hashlib.sha256((REVIEW / row['path']).read_bytes()).hexdigest() == row['afterSha256']
backup = TARGET / 'outputs/source-recovery-backup' / dt.datetime.now().strftime('%Y%m%d-%H%M%S')
for row in manifest:
    dest = TARGET / row['path']
    saved = backup / row['path']
    saved.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(dest, saved)
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as temp:
        temp.write((REVIEW / row['path']).read_bytes())
        staged = Path(temp.name)
    try:
        os.chmod(staged, dest.stat().st_mode)
        os.replace(staged, dest)
    finally:
        staged.unlink(missing_ok=True)
    assert hashlib.sha256(dest.read_bytes()).hexdigest() == row['afterSha256']
print(json.dumps({'installed': len(manifest), 'backup': str(backup), 'deployment': False}, ensure_ascii=False))

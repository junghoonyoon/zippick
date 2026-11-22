"""Install five reviewed local files with original hashes and backups."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

REVIEW = Path(__file__).resolve().parents[1] / 'outputs/renewal-local-rollout-20261119/install'
TARGET = Path('/Users/jay/Documents/집픽')
ALLOWED = {'앱화면/real-estate-search.html', 'pipeline/reconstruction_ai.py',
           'pipeline/renewal_evidence.py', 'pipeline/renewal_regulatory_assessment.py',
           'data/renewal_applicable_criteria.json'}
rows = json.loads((REVIEW / 'manifest.json').read_text())
assert {r['path'] for r in rows} == ALLOWED
for row in rows:
    dest, source = TARGET / row['path'], REVIEW / row['path']
    before = hashlib.sha256(dest.read_bytes()).hexdigest() if dest.exists() else None
    assert before == row['beforeSha256'], ('Original changed during review', row['path'])
    assert hashlib.sha256(source.read_bytes()).hexdigest() == row['afterSha256']
backup = TARGET / 'outputs/renewal-local-rollout-backup' / dt.datetime.now().strftime('%Y%m%d-%H%M%S')
for row in rows:
    dest, source = TARGET / row['path'], REVIEW / row['path']
    if dest.exists():
        old = backup / row['path']
        old.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(dest, old)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as temp:
        temp.write(source.read_bytes())
        staged = Path(temp.name)
    try:
        os.chmod(staged, dest.stat().st_mode if dest.exists() else 0o644)
        os.replace(staged, dest)
    finally:
        staged.unlink(missing_ok=True)
    assert hashlib.sha256(dest.read_bytes()).hexdigest() == row['afterSha256']
print(json.dumps({'installed': len(rows), 'backup': str(backup), 'deployment': False}, ensure_ascii=False))

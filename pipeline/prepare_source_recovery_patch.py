"""Prepare only connection-state cache, retry UI and loading-state changes."""
import difflib
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path('/Users/jay/Documents/집픽')
OUT = ROOT / 'outputs/source-recovery-20261120/review'
OUT.mkdir(parents=True, exist_ok=True)
manifest = []


def prepare(relative, replacements):
    source = SOURCE / relative
    old = source.read_text()
    new = old
    for before, after in replacements:
        assert new.count(before) == 1, (relative, before[:70])
        new = new.replace(before, after, 1)
    target = OUT / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(new)
    manifest.append({'path': relative, 'beforeSha256': hashlib.sha256(source.read_bytes()).hexdigest(),
                     'afterSha256': hashlib.sha256(target.read_bytes()).hexdigest()})
    patch = difflib.unified_diff(old.splitlines(), new.splitlines(), fromfile=relative, tofile=relative, lineterm='')
    (OUT / (Path(relative).name + '.patch')).write_text('\n'.join(patch) + '\n')


prepare('pipeline/apartment_reconstruction.py', [
    ('sources = [VERSION, FEASIBILITY_VERSION, building_register_identity.revision(),',
     'sources = [VERSION, FEASIBILITY_VERSION, shared_data.status().get("status"), building_register_identity.revision(),')])
prepare('앱화면/real-estate-search.html', [
    ('        const current = regulatory.observed || {};',
     '''        const connectionPending = model.status === "loading" || regulatory.sourceState === "loading";
        const connectionFailed = !connectionPending && regulatory.status === "source_unavailable";
        const current = regulatory.observed || {};'''),
    ('          <h5>${esc(regulatory.headline)}</h5>\n          ${facts ?',
     '''          <h5>${esc(regulatory.headline)}</h5>
          ${connectionPending ? '<p role="status" class="zpr-score-note">건축물대장과 필지 자료를 운영 원본과 대조하고 있어요.</p>' : ""}
          ${facts ?'''),
    ('          <p class="zpr-score-note">${esc(regulatory.limitation)}</p>\n        </div>`;',
     '''          <p class="zpr-score-note">${esc(regulatory.limitation)}</p>
          ${connectionFailed ? '<button type="button" class="candidate-analysis-action" data-reconstruction-retry>건축 자료 다시 불러오기</button>' : ""}
        </div>`;''')])
source = ROOT / 'pipeline/renewal_regulatory_assessment.py'
old = (SOURCE / 'pipeline/renewal_regulatory_assessment.py').read_text()
new = source.read_text()
target = OUT / 'pipeline/renewal_regulatory_assessment.py'
target.write_text(new)
manifest.append({'path': 'pipeline/renewal_regulatory_assessment.py',
                 'beforeSha256': hashlib.sha256((SOURCE / 'pipeline/renewal_regulatory_assessment.py').read_bytes()).hexdigest(),
                 'afterSha256': hashlib.sha256(target.read_bytes()).hexdigest()})
(OUT / 'renewal_regulatory_assessment.py.patch').write_text('\n'.join(difflib.unified_diff(old.splitlines(), new.splitlines(), fromfile='renewal_regulatory_assessment.py', tofile='renewal_regulatory_assessment.py',lineterm=''))+'\n')
# Dependencies stay unchanged and are copied only for isolated pre-install tests.
for relative in ['data/renewal_applicable_criteria.json', 'data/renewal_evidence_rules.json']:
    target = OUT / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes((SOURCE / relative).read_bytes())
(OUT / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
print(json.dumps({'prepared': [x['path'] for x in manifest]}, ensure_ascii=False))

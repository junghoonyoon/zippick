"""Prepare reviewable, narrowly anchored changes to the active local checkout."""
import hashlib
import json
from pathlib import Path

SOURCE = Path('/Users/jay/Documents/집픽')
DEST = Path(__file__).resolve().parents[1] / 'outputs/renewal-local-rollout-20261119/install'
DEST.mkdir(parents=True, exist_ok=True)
manifest = []


def prepare(relative, before, after):
    path = SOURCE / relative
    text = path.read_text()
    assert text.count(before) == 1, (relative, 'anchor not unique')
    revised = text.replace(before, after, 1)
    target = DEST / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(revised)
    manifest.append({'path': relative, 'beforeSha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                     'afterSha256': hashlib.sha256(target.read_bytes()).hexdigest()})


anchor = '''      const own = typeof zippickOwnDevelopmentModel === "function" ? zippickOwnDevelopmentModel(item) : null;
      if (own?.status === "confirmed") return "";
      const model = zippickReconstructionModel(item);
      if (!model) return "";
      if (model.aiReview?.rating?.status === "official_project") return "";'''
renderer = '''      const own = typeof zippickOwnDevelopmentModel === "function" ? zippickOwnDevelopmentModel(item) : null;
      const model = zippickReconstructionModel(item);
      if (!model) return "";
      const regulatory = model.aiReview?.regulatoryComparison;
      // Render the server's scoped conclusion. The browser never chooses a method.
      if (regulatory?.version === "renewal-regulatory-v1"
          && ["apartmentId", "province", "district", "legalDong", "jibun"].every(key => String(regulatory.identity?.[key] || "") === String(model.identity?.[key] || ""))) {
        const numberText = value => Number.isFinite(value) && value > 0 ? Number(value).toLocaleString("ko-KR", {maximumFractionDigits:2}) : null;
        const current = regulatory.observed || {};
        const facts = [["용적률", current.floorAreaRatio, "%"], ["건폐율", current.buildingCoverageRatio, "%"],
          ["대장", current.households, "세대"], ["주건축물", current.mainBuildingCount, "개"], ["최고", current.maxFloors, "층"]]
          .filter(row => numberText(row[1])).map(row => `${row[0]} ${numberText(row[1])}${row[2]}`).join(" · ");
        const safeSources = (regulatory.sources || []).filter(source => {
          try { const url = new URL(source.url); return url.protocol === "https:" && (url.hostname.endsWith(".go.kr") || ["nowon.kr", "www.nowon.kr"].includes(url.hostname)); } catch { return false; }
        });
        const reasons = (regulatory.reasons || []).filter(row => !["현재 건물", "규모·층수"].includes(row.label));
        const methods = (regulatory.methods || []).map(row => `<tr><th scope="row">${esc(row.label)}</th><td>${esc(row.summary)}</td></tr>`).join("");
        const criteria = (regulatory.criteria || []).map(row => `<li><b>${esc(row.label)}</b> · ${esc(row.text)}</li>`).join("");
        const missing = (regulatory.missingEvidence || []).map(row => `<li>${esc(row.text)}</li>`).join("");
        return `<div class="zpr-reconstruction" data-renewal-regulatory="renewal-regulatory-v1" aria-label="재건축과 리모델링 적용 기준 비교">
          <h5>${esc(regulatory.headline)}</h5>
          ${facts ? `<p class="zpr-score-note">${esc(facts)}</p>` : ""}
          ${reasons.length ? `<ul class="zpr-renewal-reasons">${reasons.map(row => `<li><b>${esc(row.label)}</b> · ${esc(row.text)}</li>`).join("")}</ul>` : ""}
          <table class="zpr-reconstruction-table zpr-regulatory-methods" aria-label="현재 기준으로 비교한 두 방식"><tbody>${methods}</tbody></table>
          <details class="zpr-evidence-details"><summary>판단 기준과 한계 · 남은 자료 보기</summary>
            ${criteria ? `<ul class="zpr-renewal-reasons">${criteria}</ul>` : ""}
            ${missing ? `<p><b>더 나은 쪽을 정하는 데 필요한 자료</b></p><ul class="zpr-renewal-reasons">${missing}</ul>` : ""}
            <p class="zpr-score-note">${safeSources.map(source => `<a href="${esc(source.url)}" target="_blank" rel="noopener noreferrer">${esc(source.label)} ↗</a>`).join(" · ")}</p>
            <p class="zpr-score-note">기준 확인일 ${esc(regulatory.checkedAt)}</p>
          </details>
          <p class="zpr-score-note">${esc(regulatory.limitation)}</p>
        </div>`;
      }
      if (own?.status === "confirmed") return "";
      if (model.aiReview?.rating?.status === "official_project") return "";'''
prepare('앱화면/real-estate-search.html', anchor, renderer)
# Scope the two-column comparison so existing three-column fact tables retain
# their widths, number alignment and typography.
html = DEST / '앱화면/real-estate-search.html'
text = html.read_text()
css_anchor = '    .zpr-reconstruction-table b { color:#4e5968; font-weight:500 }'
assert text.count(css_anchor) == 1
text = text.replace(css_anchor, css_anchor + '''
    .zpr-regulatory-methods th { width:80px; font-weight:600 }
    .zpr-regulatory-methods td:last-child { text-align:left; color:inherit; font-size:inherit }
    [data-renewal-regulatory] details > summary { cursor:pointer; padding:12px 0; font-weight:600 }
''', 1)
html.write_text(text)
manifest[0]['afterSha256'] = hashlib.sha256(html.read_bytes()).hexdigest()
prepare('pipeline/reconstruction_ai.py', 'def revision():\n    return [VERSION,renewal_evidence.VERSION,',
        'def revision():\n    import renewal_regulatory_assessment\n    return [renewal_regulatory_assessment.revision(),VERSION,renewal_evidence.VERSION,')
legacy = SOURCE / 'pipeline/renewal_evidence.py'
new = Path(__file__).with_name('renewal_evidence.py')
assert new.read_bytes().startswith(legacy.read_bytes()), 'The evidence change must be additive'
for relative, source in [('pipeline/renewal_evidence.py', new),
                         ('pipeline/renewal_regulatory_assessment.py', Path(__file__).with_name('renewal_regulatory_assessment.py')),
                         ('data/renewal_applicable_criteria.json', Path(__file__).resolve().parents[1] / 'data/renewal_applicable_criteria.json')]:
    target = DEST / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(source.read_bytes())
    original = SOURCE / relative
    manifest.append({'path': relative, 'beforeSha256': hashlib.sha256(original.read_bytes()).hexdigest() if original.exists() else None,
                     'afterSha256': hashlib.sha256(target.read_bytes()).hexdigest()})
(DEST / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
# Unchanged dependency for running the review copy before installation.
(DEST / 'data/renewal_evidence_rules.json').write_bytes((SOURCE / 'data/renewal_evidence_rules.json').read_bytes())
print(json.dumps({'prepared': [row['path'] for row in manifest]}, ensure_ascii=False))

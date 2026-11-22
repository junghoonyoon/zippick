"""Render all rule comparison results through the current report functions."""
import gzip
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'outputs/renewal-local-rollout-20261119'
sys.path.insert(0, '/Users/jay/Documents/집픽/tests')
import test_report_renewal_titles as report
import test_common_purchase_verdict as common

common.HTML = report.HTML = OUT / 'install/앱화면/real-estate-search.html'
CHECK = r'''
for (const row of cases) {
 const item=oldApartment(); Object.assign(item,row.entity);
 item.reconstructionConditions=row.model;
 item.futureTransformation={apartmentId:item.apartmentId,ownDevelopment:row.own};
 const html=zippickReconstructionHtml(item);
 const reg=row.model.aiReview.regulatoryComparison;
 if (item.apartmentId && row.model.identity && String(row.model.apartmentId)===String(item.apartmentId)) {
   assert.ok(html.includes('data-renewal-regulatory="renewal-regulatory-v1"'), item.apartmentId);
   assert.ok(html.includes(reg.headline), item.apartmentId);
   assert.ok(html.includes('재건축') && html.includes('리모델링'), item.apartmentId);
   if (reg.status!=='source_unavailable') assert.ok(html.includes('판단 기준과 한계'), item.apartmentId);
 }
 assert.doesNotMatch(html,/추진 가능성은 (낮게|높게|보통으로)|사업성에 (유리|불리)|더 넓히는 부담|두 방식의 별점/,item.apartmentId);
}
'''


def main():
    count = 0
    errors = []
    batch = []
    start = time.monotonic()
    def run(rows):
        nonlocal count
        try:
            report.renewal_run('const cases=' + json.dumps(rows, ensure_ascii=False) + ';' + CHECK)
        except Exception as exc:
            errors.append({'start': count, 'error': str(exc)[:1600]})
        count += len(rows)
    with gzip.open(OUT / 'assessment-census.jsonl.gz', 'rt') as source:
        for line in source:
            batch.append(json.loads(line))
            if len(batch) == 200:
                run(batch)
                batch = []
        if batch: run(batch)
    result = {'rendered': count, 'failedBatches': len(errors), 'errors': errors,
              'seconds': round(time.monotonic() - start, 1), 'scope': 'actual report function output; browser layout tested separately'}
    (OUT / 'report-coverage.json').write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(json.dumps(result, ensure_ascii=False), flush=True)
    assert count == 19708 and not errors


if __name__ == '__main__': main()

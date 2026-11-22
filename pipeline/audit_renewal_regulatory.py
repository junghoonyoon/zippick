"""Audit every catalogue row in the previously verified immutable census.

This is an as-of-snapshot rule audit. It does not certify a current network
connection or disable the live application's freshness guards.
"""
import collections
import datetime as dt
import gzip
import hashlib
import json
from pathlib import Path
import sys
import time

import renewal_regulatory_assessment as assessment

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'outputs/renewal-local-rollout-20261119'
INPUT = ROOT / 'outputs/renewal-evidence-repair/census.jsonl.gz'
DAY = dt.date(2026, 11, 19)


def main():
    counts = collections.Counter()
    missing = collections.Counter()
    samples = {}
    errors = []
    started = time.monotonic()
    with gzip.open(INPUT, 'rt') as source, gzip.open(OUT / 'assessment-census.jsonl.gz', 'wt', compresslevel=1) as dest:
        for line in source:
            row = json.loads(line)
            e, m = row['entity'], row['model']
            try:
                result = assessment.evaluate(e, m, m.get('aiReview'), day=DAY)
                assert result['points'] is result['financialWinner'] is result['approvalProbability'] is None
                assert result['affectsOverallScore'] is False
                assert [x['method'] for x in result['methods']] == ['reconstruction', 'remodeling']
                if result['preferredMethod']:
                    assert result['parcel']['wholeSiteZoningVerified'] is True
                    assert result['selectionType'] == 'current_rules_investigation_order'
                    assert result['preferredMethod'] == 'remodeling'
                if not result['parcel']['wholeSiteZoningVerified']:
                    assert result['ordinaryComparison'] is None
                if result['ordinaryComparison']:
                    assert result['ordinaryComparison']['approvedCapacity'] is False
                assert all(x['permitStatus'] == 'not_verified' for x in result['methods'])
                m['aiReview']['regulatoryComparison'] = result
                if result['status'] not in ('source_unavailable', 'official_project'):
                    m['aiReview']['rating']['conclusionTitle'] = result['headline']
                dest.write(json.dumps(row, ensure_ascii=False) + '\n')
                counts[result['status']] += 1
                for x in result['missingEvidence']: missing[x['code']] += 1
                if len(samples.setdefault(result['status'], [])) < 3:
                    samples[result['status']].append({'name': e.get('name'), 'id': e.get('apartmentId'), 'headline': result['headline']})
            except Exception as exc:
                errors.append({'id': e.get('apartmentId'), 'error': str(exc)})
    summary = {'asOf': str(DAY), 'scope': 'rules compared against last verified immutable census; live connection guard remains active',
               'catalogue': sum(counts.values()) + len(errors), 'evaluated': sum(counts.values()),
               'counts': dict(counts), 'missingEvidence': dict(missing), 'samples': samples, 'errors': errors,
               'inputSha256': hashlib.sha256(INPUT.read_bytes()).hexdigest(),
               'ruleDataSha256': hashlib.sha256(assessment.DATA_PATH.read_bytes()).hexdigest(),
               'seconds': round(time.monotonic() - started, 1)}
    (OUT / 'assessment-coverage.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    print(json.dumps({k: summary[k] for k in ('catalogue', 'evaluated', 'counts', 'errors', 'seconds')}, ensure_ascii=False), flush=True)
    assert not errors and summary['evaluated'] == 19708


if __name__ == '__main__':
    main()

"""Run the real living-area calculation across the supported search catalogue.

Usage: PYTHONPATH=pipeline python pipeline/audit_living_area_reports.py --output /tmp/audit.json
Workers use spawn, so macOS geometry libraries are never inherited via fork.
This audit reads existing source facts and does not collect or alter them.
"""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import datetime as dt
import hashlib
import json
import math
import multiprocessing
from pathlib import Path
import time


def inspect(identity):
    import living_area
    import living_area_plan_rating as policy
    try:
        result = living_area.analyze(identity)
        plan = result.get('planRating') or {}
        scores = plan.get('subScores') or {}
        coverage = result.get('metroCoverage') or {}
        errors = []
        if result.get('status') == 'error':
            errors.append('analysis_error')
        if coverage.get('locationStatus') == 'located' and not (result.get('center') or result.get('mapCenter')):
            errors.append('located_without_center')
        for key in ('housing', 'transport'):
            score = scores.get(key)
            if score is not None and (not isinstance(score, (float, int)) or isinstance(score, bool)
                                      or not math.isfinite(score) or not 0 <= score <= 5):
                errors.append('invalid_' + key + '_score')
        if plan.get('score') is not None and plan.get('score') != policy.aggregate(scores):
            errors.append('invalid_aggregate')
        if plan.get('status') == 'ready' and plan.get('score') is None:
            errors.append('ready_without_score')
        return {'id':identity['apartmentId'], 'plan':plan.get('status', 'missing'),
                'location':coverage.get('locationStatus', 'missing'),
                'missing_housing':scores.get('housing') is None,
                'missing_transport':scores.get('transport') is None, 'errors':errors}
    except Exception as exc:
        return {'id':identity['apartmentId'], 'errors':['exception:' + type(exc).__name__]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--limit', type=int)
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    import future_transformation
    import living_area_sources
    import real_estate_search
    import shared_data
    if not shared_data.read_only():
        raise SystemExit('Run this read-only audit in replica mode.')
    entities = []
    for entity in real_estate_search._search_entities():
        if entity.get('province') not in ('서울특별시', '경기도') or entity.get('aggregate'):
            continue
        identity = {**entity, 'apartmentId':future_transformation.apartment_key(entity)}
        if identity['apartmentId']:
            entities.append(identity)
    if args.limit:
        entities = entities[:args.limit]
    start_revision = living_area_sources.revision()
    catalog_digest = hashlib.sha256(json.dumps(entities, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    counts, issues = Counter(), []
    completed = 0
    if args.resume and args.output.exists():
        saved = json.loads(args.output.read_text())
        if saved.get('sourceRevision') != start_revision or saved.get('catalogDigest') != catalog_digest:
            raise SystemExit('Source or catalogue changed; start a new audit.')
        counts.update(saved.get('counts', {}))
        issues = saved.get('issues', [])
        completed = counts.get('total', 0)
        if completed > len(entities):
            raise SystemExit('Invalid checkpoint.')
    started = time.monotonic()
    def save(status):
        output = {'checkedAt':dt.datetime.now().isoformat(), 'status':status,
                  'durationSeconds':round(time.monotonic()-started, 1),
                  'sourceRevision':start_revision, 'catalogDigest':catalog_digest,
                  'expectedTotal':len(entities), 'counts':dict(counts), 'issues':issues,
                  'sourceChangedDuringAudit':start_revision != living_area_sources.revision()}
        temporary = args.output.with_suffix(args.output.suffix + '.tmp')
        temporary.write_text(json.dumps(output, ensure_ascii=False, indent=2))
        temporary.replace(args.output)
        return output
    with ProcessPoolExecutor(max_workers=args.workers, mp_context=multiprocessing.get_context('spawn')) as pool:
        for index, item in enumerate(pool.map(inspect, entities[completed:], chunksize=8), completed + 1):
            counts['total'] += 1
            counts['plan_' + item.get('plan', 'error')] += 1
            counts['location_' + item.get('location', 'error')] += 1
            counts['missing_housing'] += bool(item.get('missing_housing'))
            counts['missing_transport'] += bool(item.get('missing_transport'))
            if item['errors']:
                issues.append({'id':item['id'], 'errors':item['errors']})
                print('ISSUE ' + json.dumps(issues[-1], ensure_ascii=False), flush=True)
            if index % 250 == 0:
                save('running')
                print(f'{index}/{len(entities)} · {time.monotonic()-started:.0f}s', flush=True)
    end_revision = living_area_sources.revision()
    output = save('complete')
    print(json.dumps(output, ensure_ascii=False), flush=True)
    if issues or start_revision != end_revision:
        raise SystemExit(1)


if __name__ == '__main__':
    main()

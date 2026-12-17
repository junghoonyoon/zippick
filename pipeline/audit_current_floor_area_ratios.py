"""Check the official current ratio and identity of every search catalogue entry."""
import argparse
from collections import Counter
import datetime as dt
import json
from pathlib import Path

import apartment_reconstruction as reconstruction
from building_register_identity import pnu_variants
import current_floor_area_ratio
from evaluate_reconstruction_ai import catalogue
import persistent_json_store
import real_estate_search
from reconstruction_gap_evidence import shared_register_site
from redevelopment_planning import FILE as PLANNING_FILE, with_planning
import shared_data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--as-of', type=dt.date.fromisoformat, default=dt.date.today())
    args = parser.parse_args()
    source = shared_data.status()
    if source['status'] not in ('ready', 'stale', 'primary'):
        raise SystemExit('운영 공용 원본을 읽지 못했어요.')
    entities, excluded = catalogue(real_estate_search)
    unresolved = [entity for entity in real_estate_search._search_entities()
                  if not entity.get('apartmentId') and not entity.get('aggregate')
                  and (entity.get('category') or '').endswith('아파트')]
    excluded['not_an_apartment'] -= len(unresolved)
    entities.extend(unresolved)
    # Use the single verified connection state captured at the start of the audit.
    # The revision check below rejects a run spanning multiple source versions.
    shared_data.status = lambda: source
    planning_path = shared_data.cache_path(PLANNING_FILE)
    planning = json.loads(planning_path.read_text()) if planning_path.exists() else {}
    rules = planning.get('planningRules') or {}
    baseline_scopes = {rule.get('scopeId') for group in rules.values() for rule in group
                       if rule.get('comparisonBaseline')}
    counts, regions, records = Counter(), {}, []
    for index, entity in enumerate(entities, 1):
        model = reconstruction._conditions(entity, day=args.as_of)
        fact = current_floor_area_ratio.resolve(entity, model, args.as_of)
        # Only an unconfirmed record can gain a scoped value in the full report.
        if fact['status'] == 'unconfirmed' and entity.get('apartmentId') and (parcel := reconstruction.parcel(entity)):
            parcels = pnu_variants(entity, parcel, day=args.as_of)
            if (baseline_scopes.intersection([entity['apartmentId'], *parcels])
                    or any(shared_register_site(entity, model, pnu, args.as_of) for pnu in parcels)):
                rendered = with_planning(reconstruction.analyze(entity, day=args.as_of), entity, day=args.as_of)
                fact = rendered['currentFloorAreaRatio']
        outcome = fact.get('scope') if fact['status'] == 'confirmed' else fact.get('reason') or fact['status']
        counts[outcome] += 1
        regions.setdefault(entity.get('province') or '지역 미확인', Counter())[outcome] += 1
        records.append({'identity': model['identity'], 'name': entity.get('name'),
                        'registerStatus': model.get('status'), 'currentFloorAreaRatio': fact})
        if index % 4000 == 0:
            print(json.dumps({'checked': index, 'total': len(entities)}), flush=True)
    if shared_data.revision() != source.get('revision', ''):
        raise SystemExit('검사 중 원본이 갱신됐어요. 같은 원본으로 다시 검사해 주세요.')
    summary = {'asOf': args.as_of.isoformat(), 'sourceStatus': source['status'],
               'sourceRevision': source.get('revision'), 'catalogue': len(entities),
               'processed': len(records), 'unresolvedIdentities': len(unresolved),
               'excluded': excluded, 'outcomes': dict(counts),
               'confirmed': sum(row['currentFloorAreaRatio']['status'] == 'confirmed' for row in records),
               'display': dict(Counter(
                   'confirmed' if f['status'] == 'confirmed' else (f.get('displayEvidence') or {}).get('kind', 'unavailable')
                   for f in (r['currentFloorAreaRatio'] for r in records))),
               'regions': regions}
    persistent_json_store.write_json_atomically(args.output, {'summary': summary, 'records': records})
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == '__main__':
    main()

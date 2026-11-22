"""Audit official Seoul apartment-point matching without calling external APIs.

Run after changing the matching rules or refreshing either source:
    PYTHONPATH=pipeline python pipeline/audit_living_area_identities.py
This examines identity binding, not the completeness of project or rail data.
"""
from collections import Counter, defaultdict
import datetime as dt
import json

import future_transformation
import living_area_context as context
import living_area_metro as metro
import real_estate_search


def audit(entities):
    bundle = context.read(context.POINTS_PATH)
    _, by_area = context._verified_points(str(context.POINTS_PATH), context.POINTS_PATH.stat().st_mtime_ns)
    counts = Counter()
    assigned = defaultdict(set)
    day = dt.date.today()
    for entity in entities:
        if entity.get('province') not in ('서울특별시', '경기도') or entity.get('aggregate'):
            continue
        identity = {**entity, 'apartmentId': future_transformation.apartment_key(entity)}
        if not identity['apartmentId']:
            counts['missing_apartment_id'] += 1
            continue
        counts['eligible'] += 1
        counts['region_' + identity['province']] += 1
        binding = context.exact_binding(identity, by_area)
        if binding:
            counts['official_point_match'] += 1
            assigned[binding['sourceRecordId']].add(identity['apartmentId'])
            if not context.exact_binding({**identity, 'apartmentId': ''}, by_area):
                counts['added_by_shared_road_address'] += 1
        else:
            counts['no_official_point_match'] += 1
        bound = {k: identity.get(k) for k in ('apartmentId','province','district','legalDong','jibun')}
        bound['jibun'] = str(bound['jibun'] or '')
        if binding:
            counts['location_official_match'] += 1
        elif metro.audited_center(bound, day):
            counts['location_reviewed'] += 1
        elif metro.shared_station_center(identity, day):
            counts['location_shared_address'] += 1
        else:
            counts['location_unresolved_by_audit'] += 1
    collisions = {source_id: sorted(ids) for source_id, ids in assigned.items() if len(ids) > 1}
    return {'officialDataCheckedAt': bundle.get('checkedAt'), 'counts': dict(counts),
            'same_official_point_multiple_apartment_ids': collisions}


if __name__ == '__main__':
    result = audit(real_estate_search._search_entities())
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result['same_official_point_multiple_apartment_ids']:
        raise SystemExit(1)

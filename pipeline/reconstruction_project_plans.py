"""Read exact-address reconstruction plans from shared official sources."""
import datetime as dt
import json
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import apartment_development as development
import apartment_identity as identity
import shared_data

FILE = 'seoul_reconstruction_plans.json'
SOURCE_URL = 'https://data.seoul.go.kr/dataList/OA-23112/S/1/datasetView.do'
MAX_AGE_DAYS = 120
SUPPLY_NOTICES = Path(__file__).resolve().parents[1] / 'data' / 'reconstruction_supply.json'


def _stamp(path):
    try:
        info = path.stat()
        return info.st_mtime_ns, info.st_size
    except OSError:
        return None


@lru_cache(maxsize=4)
def _index(path, stamp):
    if not stamp:
        return None
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or not isinstance(data.get('records'), dict):
        raise ValueError('invalid Seoul reconstruction source')
    records = data['records']
    if any(not isinstance(row, dict) for row in records.values()):
        raise ValueError('invalid Seoul reconstruction record')
    if records and (data.get('totalCount') != len(records) or data.get('sourceUrl') != SOURCE_URL):
        raise ValueError('incomplete Seoul reconstruction source')
    by_address = {}
    for row in records.values():
        name = str(row.get('bsns_name') or '')
        district = str(row.get('site_code_nm') or '')
        dong, lot = development.address_parts(row.get('bsns_addr'))
        if not name or not district or not dong or not lot or '재건축' not in str(row.get('classify_l_nm') or ''):
            continue
        by_address.setdefault((district, dong, lot), []).append(row)
    return {'data': data, 'byAddress': by_address}


def _number(value, *, maximum=None):
    try:
        result = float(str(value).replace(',', ''))
        return result if 0 < result <= (maximum or 10**10) else None
    except (TypeError, ValueError, OverflowError):
        return None


def supply_revision():
    return _stamp(SUPPLY_NOTICES)


@lru_cache(maxsize=2)
def _supply_notices(stamp):
    if not stamp:
        return {}
    try:
        return json.loads(SUPPLY_NOTICES.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def _households(value, *, allow_zero=False):
    if allow_zero and type(value) is int and value == 0:
        return 0
    number = _number(value)
    return int(number) if number and number.is_integer() else None


def supply_for_apartment(entity, plan):
    apartment_id = str(entity.get('apartmentId') or '')
    if not apartment_id or entity.get('aggregate') or entity.get('sectionIdentity'):
        return None
    notice = _supply_notices(supply_revision()).get(apartment_id)
    if (notice and all(notice[key] == entity.get(key) for key in ('province', 'district', 'legalDong'))
            and notice['jibun'] == identity.entity_parcel(entity)):
        source = notice
    elif (plan.get('status') in ('ready', 'stale') and plan.get('apartmentId') == apartment_id
            and plan.get('identityMatch') == 'district_dong_parcel_and_name'
            and '재건축' in (plan.get('projectType') or '')):
        source = plan
    else:
        return None
    url = urlsplit(source.get('sourceUrl') or '')
    planned = _households(source.get('plannedHouseholds'))
    if not planned or url.scheme != 'https' or url.username or not (url.hostname or '').endswith('.go.kr'):
        return None
    result = {'plannedHouseholds': planned, 'sourceUrl': source['sourceUrl'],
              'sourceLabel': source.get('sourceLabel') or '공식 정비사업 자료',
              'stale': source.get('status') == 'stale'}
    for field, maximum in (('plannedFloorAreaRatio', 1500), ('zoningPlanFloorAreaRatioLimit', 1500),
                           ('publicHousingRequiredFarPp', 1500),
                           ('buildingSiteAreaSqm', None), ('grossBuildingAreaSqm', None)):
        if value := _number(source.get(field), maximum=maximum):
            result[field] = value
    # A linked project's total may cover neighbors as well. Compare only
    # counts explicitly describing the same project boundary.
    existing = _households(source.get('existingHouseholds'))
    if existing and (source is notice or source.get('subjectHouseholdsMatch') is True):
        result['existingHouseholds'] = existing
    for field in ('generalSaleHouseholds', 'memberHouseholds', 'publicHousingHouseholds'):
        count = _households(source.get(field), allow_zero=True)
        if count is not None and count <= planned:
            result[field] = count
    if source is notice and source.get('allocationEstimated') is True:
        result['allocationEstimated'] = True
    return result


def for_apartment(entity, *, day=None, _source_confirmed=False):
    day = day or dt.date.today()
    if entity.get('province') != '서울특별시':
        import regional_reconstruction_plans
        return regional_reconstruction_plans.for_apartment(entity, day=day)
    apartment_id = str(entity.get('apartmentId') or '')
    district, dong = (str(entity.get(k) or '') for k in ('district', 'legalDong'))
    lot = identity.entity_parcel(entity)
    if not all((apartment_id, district, dong, lot)) or entity.get('aggregate') or entity.get('sectionIdentity'):
        return {'status': 'identity_unverified'}
    path = shared_data.cache_path(FILE)
    try:
        index = _index(path, _stamp(path))
    except (ValueError, OSError, TypeError):
        return {'status': 'connection_error'}
    if not index:
        return {'status': 'not_collected'}
    data = index['data']
    if not data['records']:
        return {'status': data.get('status', 'not_collected')}
    keys = development.entity_keys(entity)
    matches = []
    for row in index['byAddress'].get((district, dong, lot), []):
        if not keys.intersection(development.name_keys(row.get('bsns_name'), dong)):
            continue
        if identity.phase_conflicts(entity.get('name'), row.get('bsns_name')):
            continue
        if development.terminal(row.get('propel_cd_nm')):
            continue
        matches.append(row)
    if not matches:
        return {'status': 'not_found', 'checkedAt': data.get('checkedAt'), 'sourceUrl': SOURCE_URL}
    # A common lot and name can belong to more than one project. Do not choose
    # one by price, capacity, or simply by having a populated ratio.
    if len(matches) != 1:
        return {'status': 'ambiguous', 'checkedAt': data.get('checkedAt'), 'sourceUrl': SOURCE_URL}
    row = matches[0]
    from living_area_sources import stage_date
    checked = development.date(str(data.get('checkedAt') or '')[:10])
    stale = (not checked or not 0 <= (day - checked).days <= MAX_AGE_DAYS or data.get('lastError')
             or (not _source_confirmed and shared_data.read_only() and shared_data.status().get('status') == 'stale'))
    stage_as_of = stage_date(row.get('propel_dt'))
    if stage_as_of and stage_as_of > day.isoformat():
        stage_as_of = None
    return {'status': 'stale' if stale else 'ready', 'apartmentId': apartment_id,
            'projectId': str(row.get('basic_info_seq')), 'projectName': row.get('bsns_name'),
            'projectAddress': row.get('bsns_addr'), 'projectType': row.get('classify_l_nm'),
            'stageLabel': row.get('propel_cd_nm') or '단계 미확인', 'stageAsOf': stage_as_of,
            'plannedFloorAreaRatio': _number(row.get('flar_rt'), maximum=1500),
            'plannedBuildingCoverageRatio': _number(row.get('bldglnd_rt'), maximum=100),
            'plannedHouseholds': _number(row.get('suply_hshld')),
            'projectAreaSqm': _number(row.get('bsns_area')),
            'beforeZone': row.get('spfc_prev'), 'afterZone': row.get('spfc_after'),
            'checkedAt': str(data.get('checkedAt') or '')[:10], 'sourceUrl': SOURCE_URL,
            'sourceLabel': '서울시 정비사업 자료',
            'scope': 'official_project_area', 'identityMatch': 'district_dong_parcel_and_name'}

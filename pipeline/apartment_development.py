"""Exact physical-apartment to official renewal evidence, shared by all reports.

Names generate candidates. District/dong/parcel or a named official boundary
must confirm them. No remote calls, fuzzy scores, or per-apartment allowlist.
"""
import datetime as dt
import json
import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

import apartment_identity as identity
import apartment_zone_evidence as zone_evidence
import renewal_notices
import config

VERSION = 'apartment-development-v1'
PATH = config.ROOT / 'data/apartment_development_sources.json'
STAGE_UPDATES = config.ROOT / 'data/apartment_development_stage_updates.json'
NOTICES_PATH = config.ROOT / 'data/apartment_development_notices.json'
RECONSTRUCTION_HISTORY_PATH = config.ROOT / 'data/apartment_reconstruction_stage_history.json'
MUNICIPAL_STAGE_DATES = config.ROOT / 'data/apartment_municipal_stage_dates.json'
POLICY = config.ROOT / 'data/apartment_development_policy.json'
REGIONAL_ZONES = config.ROOT / 'data/regional_zones.json'
BUNDANG_ZONES = config.ROOT / 'data/bundang_zones.json'


def compact(value):
    return re.sub(r'[^0-9a-z가-힣]', '', identity.text(value).lower())


def name_keys(value, dong=''):
    """Normalize optional 차/단지 suffixes; keep the actual number (3 != 4)."""
    text = identity.text(value)
    members = re.findall(r'[（(]([^）)]+)[）)]', text)
    values = [text]
    if not any(re.search(r'\d+\s*(?:차|단지)', group) for group in members):
        values.append(re.sub(r'[（(][^）)]*[）)]', '', text))
    for group in members:
        if re.search(r'[,·ㆍ/]', group):
            values += re.split(r'[,·ㆍ/]', group)
    if re.search(r'[,·ㆍ/]', text):
        values += re.split(r'[,·ㆍ/]', text)
    # '하안주공6·7단지' and '극동·건영·벽산' are joint project names.
    for source in list(values):
        match = re.fullmatch(r'(.*?)(\d+(?:[,·ㆍ]\d+)+)(차|단지)?(?:아파트)?(?:(?:소규모)?(?:주택)?(?:재개발|재건축|리모델링|가로주택)(?:정비)?(?:주택)?(?:사업)?(?:조합)?)?', re.sub(r'\s+', '', source))
        if match:
            values += [match[1] + n + (match[3] or '') for n in re.split(r'[,·ㆍ]', match[2])]
    keys = set()
    for value in values:
        value = compact(value)
        previous = None
        while previous != value:
            previous = value
            value = re.sub(r'(?:소규모)?(?:주택)?(?:재개발|재건축|리모델링|가로주택)(?:정비)?(?:주택)?(?:사업)?(?:조합)?$|정비사업(?:구역)?조합$|정비사업구역$|추진위원회$|조합$|일대$|일원$', '', value)
            value = re.sub(r'아파트|신시가지', '', value)
        # Remove administrative words first: 4차아파트 is not a middle phase.
        middle_phase = re.search(r'(\d+)(?:차|단지)(?=[가-힣a-z])', value)
        if middle_phase:
            value = value[:middle_phase.start()] + value[middle_phase.end():] + middle_phase[1]
        for prefix in (compact(dong), compact(dong).removesuffix('동')):
            if prefix and value.startswith(prefix):
                rest = value[len(prefix):]
                if not re.fullmatch(r'\d+(?:차|단지)?', rest):
                    value = rest
                break
        value = re.sub(r'(\d+)(?:차|단지)$', r'\1', value)
        if len(value) >= 2 and not re.fullmatch(r'\d+|재건축|재개발|정비사업|정비구역|모아타운|신속통합기획', value):
            keys.add(value)
    return keys


def entity_keys(entity):
    phases=identity.phase_numbers(entity.get('name'))
    aliases=[value for value in entity.get('aliases') or []
             if not phases or identity.phase_numbers(value)==phases]
    return set().union(*(name_keys(value, entity.get('legalDong')) for value in
        [entity.get('name'), *aliases]))


def address_parts(value):
    text = identity.text(value)
    match = re.search(r'([가-힣0-9]+(?:동|가|리))\s*(산?\s*\d+(?:\s*-\s*\d+)?)', text)
    if not match:
        return '', ''
    return match[1], identity.parcel_key(match[2])


def address_lots(value):
    return [(m[1], identity.parcel_key(m[2])) for m in re.finditer(
        r'([가-힣0-9]+(?:동|가|리))\s*(산?\s*\d+(?:\s*-\s*\d+)?)', identity.text(value))]


def date(value):
    try:
        return dt.date.fromisoformat(value) if isinstance(value, str) and len(value) == 10 else None
    except ValueError:
        return None


def _age(entity, day):
    years = []
    if isinstance(entity.get('buildingAge'), (int, float)):
        years.append(entity['buildingAge'])
    for key in ('approvedAt', 'buildYear'):
        match = re.match(r'^(\d{4})(?:\D|$)', str(entity.get(key) or ''))
        if match and 1900 <= int(match[1]) <= day.year:
            years.append(day.year - int(match[1]))
    return min(years) if years else None


def project_kind(project):
    """Choose a procedure only when the official project type is identifiable."""
    text = ' '.join(str(project.get(key) or '') for key in ('projectTypeLabel', 'projectType', 'name'))
    remodeling = bool(re.search(r'리모델링|remodeling', text, re.I))
    reconstruction = bool(re.search(r'재건축|reconstruction', text, re.I))
    redevelopment = bool(re.search(r'재개발|redevelopment', text, re.I))
    if sum((remodeling, reconstruction, redevelopment)) > 1:
        return None
    if remodeling:
        return 'remodeling'
    if reconstruction:
        return 'reconstruction'
    if redevelopment or re.search(r'신속통합|가로주택|자율주택|소규모\s*주택정비|정비구역', text, re.I):
        return 'renewal'
    return None


def stage_rating(label, kind):
    text = re.sub(r'\s+', '', str(label or ''))
    # The same stage name can fall at different points in the two procedures.
    stages = (policy()['remodelingStages'] if kind == 'remodeling'
              else policy()['reconstructionStages'] if kind == 'reconstruction'
              else policy()['stages'] if kind == 'renewal' else [])
    for row in stages:
        if text in row['stages']:
            return row
    return None


def completed_stage_rating(project, kind, day):
    """Score an observed completed milestone, preserving a later pending step."""
    current = stage_rating(project.get('stageLabel'), kind)
    if current:
        return current, project.get('stageLabel'), None
    history = []
    for event in project.get('stageHistory') or []:
        when = date(event.get('date'))
        text = str(event.get('event') or event.get('stageLabel') or '')
        if not when or when > day or re.search(r'접수|신청|예정|자문|진행\s*중|검토\s*중', text):
            continue
        rating = stage_rating(event.get('stageLabel'), kind)
        if rating:
            history.append((when, rating, event['stageLabel']))
    if history:
        when, rating, label = max(history, key=lambda row:row[0])
        return rating, label, when.isoformat()
    return None, None, None


def select_current_projects(rows):
    """An older generic planning row must not mask its newer typed milestone."""
    selected = []
    for row in rows:
        milestone = date(row.get('stageAsOf'))
        superseded = row.get('sourceId') and milestone and any(
            project_kind(other) and (not project_kind(row) or project_kind(row) == project_kind(other))
            and other.get('sourceId') == row.get('sourceId')
            and other.get('matchedSubjectApartmentId') == row.get('matchedSubjectApartmentId')
            and date(other.get('stageAsOf')) and milestone < date(other['stageAsOf'])
            for other in rows)
        if not superseded:
            selected.append(row)
    return selected


def terminal(label):
    text = re.sub(r'\s+', '', str(label or ''))
    return text in {'completed', 'cancelled', '준공', '준공인가', '준공인가및고시', '준공완료',
                    '입주', '입주완료', '입주중', '입주진행중', '입주개시', '입주시작',
                    '사용승인', '사용승인완료', '이전고시', '조합해산', '조합청산', '청산및조합해산',
                    '해제', '정비구역해제', '정비구역지정해제', '폐지', '사업폐지', '취소', '사업취소', '사업완료'}


def excluded_member(name, entity):
    groups = re.findall(r'[（(]([^）)]*제외[^）)]*)[）)]', str(name or ''))
    if not groups:
        return False
    numbers = set(re.findall(r'\d+', entity.get('name') or ''))
    for group in groups:
        excluded = set(re.findall(r'\d+', group))
        for first,last in re.findall(r'(\d+)\s*[~∼-]\s*(\d+)', group):
            if 0 <= int(last)-int(first) <= 30:
                excluded.update(str(i) for i in range(int(first),int(last)+1))
        if not numbers or numbers & excluded:
            return True
    return False


@lru_cache(maxsize=2)
def _policy(modified):
    return json.loads(POLICY.read_text())


def policy():
    return _policy(POLICY.stat().st_mtime_ns)


def revision():
    import regional_reconstruction_plans
    import reconstruction_advisory
    paths = [REGIONAL_ZONES, BUNDANG_ZONES, reconstruction_advisory.PATH, PATH, STAGE_UPDATES, NOTICES_PATH, RECONSTRUCTION_HISTORY_PATH, MUNICIPAL_STAGE_DATES, POLICY, config.ROOT/'data/living_area_metro_catalog.json',
             config.ROOT/'data/redevelopment_zones.geojson', config.ROOT/'data/map_zone_stage_codes.json',
             config.ROOT/'data/redevelopment_occupancy_overrides.json',
             config.ROOT/'data/living_area_apartment_points.json']
    return (renewal_notices.revision(), *zone_evidence.planning.revision(), *(p.stat().st_mtime_ns if p.exists() else None for p in paths))


@lru_cache(maxsize=2)
def _municipal_stage_dates(stamp):
    data = json.loads(MUNICIPAL_STAGE_DATES.read_text()) if stamp else {}
    by_parcel = defaultdict(list)
    for row in data.get('gyeonggi', []):
        by_parcel[(row['district'], row['legalDong'], row['jibun'])].append(row)
    return {**data.get('nowon', {}), **data.get('incheon', {})}, by_parcel


def _dated_municipal_events(row):
    stamp = MUNICIPAL_STAGE_DATES.stat().st_mtime_ns if MUNICIPAL_STAGE_DATES.exists() else 0
    direct, gyeonggi = _municipal_stage_dates(stamp)
    if row.get('sourceId') in ('nowon-business', 'incheon-small-renewal-202609'):
        found = direct.get(row['id']) or {}
        return found.get('events', []) if found.get('sourceUrl') == row.get('sourceUrl') else []
    if row.get('sourceId') == 'gg-quarter' and row.get('province') == '경기도':
        peers = gyeonggi.get((row['district'], row['legalDong'], row['jibun']), [])
        names = name_keys(row['name'], row['legalDong'])
        exact = [peer for peer in peers if names & name_keys(peer['name'], row['legalDong'])]
        if len(exact) == 1:
            return exact[0]['stageHistory']
    return []


@lru_cache(maxsize=2)
def _index(revisions):
    import living_area_metro as metro
    from pyproj import Transformer
    rows = []
    stage_checks = {}
    identity_corrections = {}
    if PATH.exists():
        rows.extend(json.loads(PATH.read_text())['projects'])
    if STAGE_UPDATES.exists():
        rows.extend(json.loads(STAGE_UPDATES.read_text())['projects'])
    if NOTICES_PATH.exists():
        notices=json.loads(NOTICES_PATH.read_text())
        rows.extend(notices['projects'])
        stage_checks={r['projectId']:r for r in notices.get('stageChecks',[])}
        identity_corrections={r['projectId']:r for r in notices.get('identityCorrections',[])}
    for project in metro.catalog().get('projects', []):
        if project.get('sourceId') not in ('seoul-plan-renewal', 'gg-quarter'):
            continue
        rows.append({**{k: v for k, v in project.items() if k != 'point'},
            'district': project.get('region'), 'sourcePriority': 60,
            'projectTypeLabel': project.get('projectTypeLabel') or
                ('재건축' if project.get('projectType') == 'reconstruction' else
                 '재개발' if project.get('projectType') == 'redevelopment' else '정비사업'),
            'checkedAt': project.get('checkedAt')})
    reconstruction_histories = (json.loads(RECONSTRUCTION_HISTORY_PATH.read_text()).get('projects', {})
                                if RECONSTRUCTION_HISTORY_PATH.exists() else {})
    by_address, by_district = defaultdict(list), defaultdict(list)
    codes = {(r['province'], r['district'].replace('시 ', '')):r['code']
             for r in json.loads((config.ROOT/'data/purchase_regions.json').read_text())['regions']}
    for row in rows:
        correction=identity_corrections.get(row['id'])
        correction_day=date((correction or {}).get('checkedAt'))
        if correction and correction.get('sourceUrl') == row.get('sourceUrl') and correction_day and 0 <= (dt.date.today()-correction_day).days <= policy()['maxSourceAgeDays']:
            row['originalIdentity']={key:row.get(key) for key in ('address','legalDong','jibun','projectType','projectTypeLabel')}
            row.update({key:correction[key] for key in ('address','legalDong','jibun','projectType','projectTypeLabel') if key in correction})
            row['identityCorrection']=correction
        stage_check=stage_checks.get(row['id'])
        if stage_check and stage_check.get('sourceUrl')==row.get('sourceUrl'):
            checked=date(stage_check.get('checkedAt'))
            if checked and 0 <= (dt.date.today()-checked).days <= policy()['maxSourceAgeDays']:
                row['stageCollection']=stage_check
        history = reconstruction_histories.get(row['id'], {})
        if (row.get('sourceId') == 'cleanup-business' and history.get('sourceUrl') == row.get('sourceUrl')
                and history.get('status') == 'records_found'):
            row['officialStageHistory'] = history['events']
            row['officialStageHistoryUrl'] = history['historyUrl']
        dong, parcel = address_parts(row.get('address'))
        row['legalDong'] = row.get('legalDong') or dong
        row['jibun'] = identity.parcel_key(row.get('jibun') or parcel)
        row['keys'] = name_keys(row['name'], row['legalDong'])
        if not re.search(r'재건축|재개발|리모델링|가로주택|자율주택|소규모|신속통합|정비사업', row.get('projectTypeLabel') or ''):
            continue
        lots = address_lots(row.get('address')) or ([(row['legalDong'], row['jibun'])] if row['legalDong'] and row['jibun'] else [])
        row['addressLots'] = lots
        if row.get('province') and row.get('district'):
            for district in {row['district'], *(row.get('districtAliases') or [])}:
                by_district[(row['province'], district)].append(row)
                for dong, parcel in lots:
                    if dong and parcel:
                        by_address[(row['province'], district, dong, parcel)].append(row)
    boundaries, shapes, tree, _ = metro.spatial_index()
    forward = Transformer.from_crs(4326, 5179, always_xy=True).transform
    points = defaultdict(list)
    source = json.loads((config.ROOT/'data/living_area_apartment_points.json').read_text())
    for row in source.get('rows', []):
        points[(row.get('sgg_addr'), row.get('emd_addr'))].append(row)
    cached = {}
    if metro.CENTER_PATH.exists():
        for value in json.loads(metro.CENTER_PATH.read_text()).values():
            if value.get('identity', {}).get('apartmentId') and value.get('point'):
                cached[value['identity']['apartmentId']] = value
    return {'seoulAdvisory':True, 'rows':rows, 'byAddress':by_address, 'byDistrict':by_district, 'codes':codes,
            'boundaries':boundaries, 'shapes':shapes, 'tree':tree, 'forward':forward,
            'points':points, 'pointCheckedAt':source.get('checkedAt'), 'cached':cached}


def index():
    return _index(revision())


def offline_center(entity, day, registry=None):
    data = registry or index()
    cached = data['cached'].get(str(entity.get('apartmentId') or ''))
    if cached and all(str(cached['identity'].get(k) or '') == str(entity.get(k) or '')
                      for k in ('province', 'district', 'legalDong', 'jibun')):
        checked = date(cached.get('day'))
        if checked and 0 <= (day - checked).days <= 120:
            return cached['point']
    checked = date(data['pointCheckedAt'])
    if not checked or not 0 <= (day - checked).days <= 120:
        return None
    keys = entity_keys(entity)
    candidates = []
    for row in data['points'].get((entity.get('district'), entity.get('legalDong')), []):
        code = bool(entity.get('kaptCode') and entity['kaptCode'] == row.get('apt_cd'))
        named = bool(keys & name_keys(row.get('apt_nm'), entity.get('legalDong')))
        households = entity.get('households') and entity['households'] == row.get('tnohsh')
        lot = identity.parcel_key(row.get('daddr'))
        if code or named and (households or lot and lot == identity.entity_parcel(entity)):
            try:
                candidates.append({'latitude':float(row['ycrd']), 'longitude':float(row['xcrd']),
                                   'coordinateBasis':'official_point_identity_match'})
            except (KeyError, ValueError, TypeError):
                pass
    return candidates[0] if len(candidates) == 1 else None


def _same_code(code, wanted):
    return bool(code and wanted and (str(code) == str(wanted) or
        str(code).endswith('0') and str(code)[:4] == str(wanted)[:4]))


def inventory_identity_match(row, entity):
    facts=row.get('inventoryFacts') or {}
    if not facts or facts.get('households')!=entity.get('households') or str(facts.get('buildYear'))!=str(entity.get('approvedAt') or '')[:4]:
        return False
    return any(all(str(bound.get(k) or '')==str(entity.get(k) or '') and entity.get(k)
                   for k in ('apartmentId','name','province','district','legalDong','jibun'))
               for bound in row.get('matchedIdentities') or [])


def official_site_identity_match(row, entity):
    proof=row.get('siteIdentityProof') or {}
    method=proof.get('method')
    if method not in ('official_address_and_household_scope','municipal_named_complex_and_household_scope'):
        return False
    if method=='municipal_named_complex_and_household_scope':
        # A municipal whole-complex disclosure may use another representative
        # parcel. Only an explicitly reviewed, exact catalogue binding can cross
        # that boundary; never infer membership from a similar name alone.
        if (proof.get('scope')!='whole_named_complex' or not proof.get('locationMapUrl')
                or proof.get('catalogueCandidateCount')!=1
                or proof.get('households')!=entity.get('households')
                or not entity_keys(entity).intersection(name_keys(proof.get('name'),entity.get('legalDong')))
                or any(proof.get(k)!=entity.get(k) for k in ('province','district','legalDong'))):
            return False
    elif address_parts(row.get('address'))!=(entity.get('legalDong'),identity.entity_parcel(entity)):
        return False
    return any(all(str(bound.get(k) or '')==str(entity.get(k) or '') and entity.get(k)
                   for k in ('apartmentId','name','province','district','legalDong','jibun','households','approvedAt'))
               for bound in row.get('matchedIdentities') or [])


@lru_cache(maxsize=2)
def _zone_snapshot(path, modified):
    return json.loads(path.read_text(encoding='utf-8'))


@lru_cache(maxsize=2)
def _outside_catalogue(regional_stamp, bundang_stamp, notice_stamp):
    import real_estate_search
    known = {str(e['apartmentId']) for e in real_estate_search._search_entities() if e.get('apartmentId')}
    result = {key: dict(row, region=row['district'], zoneOnly=True)
              for key, row in renewal_notices.read(notice_stamp)['members'].items() if key not in known}
    regional = _zone_snapshot(REGIONAL_ZONES, regional_stamp) if regional_stamp else {}
    bundang = _zone_snapshot(BUNDANG_ZONES, bundang_stamp) if bundang_stamp else {}
    designated = {key: member for key, member in bundang.get('members', {}).items()
                  if member.get('address') and (bundang['zones'][member['zone']].get('designation') or bundang['zones'][member['zone']].get('density'))}
    for key, member in {**regional.get('members', {}), **designated}.items():
        if key in known:
            continue
        province, district, dong, lot = member['address'].split()
        result[key] = dict(apartmentId=key, province=province, district=district, legalDong=dong,
                           jibun=lot, address=member['address'], region=district, name=member['complexName'],
                           approvedAt=member['approvedAt'], households=member['households'],
                           pnu=member['pnu'], zoneOnly=True)
    return result


def zone_only_entities():
    """Outside the price catalogue, expose only the registry and official notice."""
    try:
        return _outside_catalogue(
            REGIONAL_ZONES.stat().st_mtime_ns if REGIONAL_ZONES.exists() else 0,
            BUNDANG_ZONES.stat().st_mtime_ns if BUNDANG_ZONES.exists() else 0,
            renewal_notices.revision())
    except (OSError, ValueError, TypeError, KeyError):
        import logging
        logging.getLogger(__name__).warning('Regional renewal directory unavailable', exc_info=True)
        return {}


def zone_suggestions(query, region):
    key = compact(query).removesuffix('아파트')
    if len(key) < 2:
        return []
    results = []
    for row in zone_only_entities().values():
        if region and compact(region) not in compact(row['address']):
            continue
        names = [compact(prefix + alias) for alias in [row['name'], *row.get('aliases', [])] for prefix in
                 ('', row['legalDong'], row['district'], row['province'][:2], row['province'][:2] + row['legalDong'])]
        if any(key in value for value in names) and special_zone(row, dt.date.today()):
            results.append(dict(row))
    return results


def special_zone(entity, day):
    return renewal_notices.enrich(entity, day, _reviewed_zone(entity, day))


def _reviewed_zone(entity, day):
    """Check membership by registry ID and the same parcel as the official plan."""
    if entity.get('aggregate') or entity.get('sectionIdentity'):
        return None
    try:
        if (entity.get('province'), entity.get('district')) != ('경기도', '성남분당구'):
            data = _zone_snapshot(REGIONAL_ZONES, REGIONAL_ZONES.stat().st_mtime_ns)
            member = data['members'].get(str(entity.get('apartmentId')))
            if not member or member['address'].split() != [
                    entity.get('province'), entity.get('district'), entity.get('legalDong'), identity.entity_parcel(entity)]:
                return None
            row = data['zones'][member['name']]
            events = {key: row[key] for key in ('pilot', 'hearing', 'designation', 'trustee')
                      if row.get(key) and date(row[key]['date']) <= day}
            if events:
                return dict(name=row['name'], kind='regional', checkedAt=data['checkedAt'],
                            projectType='reconstruction', **events)
            return None
        data = _zone_snapshot(BUNDANG_ZONES, BUNDANG_ZONES.stat().st_mtime_ns)
        member = data['members'].get(str(entity.get('apartmentId')))
        if not member or (member['legalDong'], member['jibun']) != (
                entity.get('legalDong'), identity.entity_parcel(entity)):
            return None
        if data['plan']['date'] > day.isoformat():
            return None
        number = member['zone']
        row = data['zones'][number]
        result = {'number': number, 'name': row['name'], 'checkedAt': data['checkedAt'],
                  'projectType': 'reconstruction',
                  'plan': data['plan'], 'reportUrl': data['report'], 'page': row['page']}
        if row.get('density'):
            result.update(density=dict(row['density']), existingHomes=row['homes'])
        if row.get('pilot'):
            result['pilot'] = data['pilot']
        for key in ('separation', 'review', 'designation', 'trustee'):
            if row.get(key) and row[key]['date'] <= day.isoformat():
                result[key] = row[key]
        return result
    except (OSError, ValueError, KeyError, TypeError) as exc:
        import logging
        logging.getLogger(__name__).warning('Renewal zone lookup failed: %s', exc)
        return {'status': 'error'}


def _special_reconstruction_project(zone, apartment_id):
    if not zone or zone.get('projectType') != 'reconstruction':
        return None
    designation = zone.get('designation')
    trustee = zone.get('trustee')
    official_url = zone_evidence.planning.official_url
    if not designation or not official_url(designation.get('url')):
        return None
    steps = [{'stageLabel': '정비구역 지정', 'date': designation['date'],
              'sourceUrl': designation['url']}]
    if trustee and (official_url(trustee.get('url')) or re.fullmatch(
            r'https://tongtong\.lh\.or\.kr/nohu/aps/\d+/api/aps/ancmntPbanc/download\?atchFileDtlId=\d+&pstNo=\d+',
            trustee.get('url') or '')):
        steps.append({'stageLabel': '사업시행자 지정', 'date': trustee['date'],
                      'sourceUrl': trustee['url']})
    current = steps[-1]
    event = trustee if len(steps) == 2 else designation
    return dict(id='special-renewal:' + designation['url'], name=zone['name'],
                projectType='reconstruction', projectTypeLabel='재건축',
                stageLabel=current['stageLabel'], stageAsOf=current['date'], stageHistory=steps,
                sourceId='reviewed-special-renewal', sourcePriority=74,
                sourceUrl=current['sourceUrl'], sourceDate=current['date'],
                checkedAt=zone['checkedAt'], noticeNumber=event['number'],
                matchMethod='verified_special_zone_member', matchedSubjectApartmentId=apartment_id)


def for_apartment(entity, *, day=None, center=None, registry=None):
    day = day or dt.date.today()
    apartment_id = str(entity.get('apartmentId') or '')
    result = {'version':VERSION, 'apartmentId':apartment_id,
        'identity':{k:entity.get(k) for k in ('name', 'province', 'district', 'legalDong', 'jibun')},
        'checkedAt':day.isoformat(), 'status':'not_found', 'projects':[], 'unresolvedProjects':[],
        'coverageComplete':False,
        'coverageNote':'연결한 공식 자료에서 확인한 결과예요. 자료가 없다고 정비사업이 없다는 뜻은 아니에요.'}
    age = _age(entity, day)
    if not apartment_id or entity.get('aggregate'):
        result['status'] = 'identity_unresolved'
        return result
    zone = special_zone(entity, day)
    if zone:
        result['specialZone'] = zone
    evidence = zone_evidence.for_apartment(entity, day)
    if evidence:
        result['planningZones'] = {k: v for k, v in evidence.items() if k != 'groupParcels'}
    if age is not None and age < policy()['minimumBuildingAge'] or re.search(r'분양권|입주예정|미준공', str(entity.get('status') or '')):
        result['status'] = 'not_applicable'
        return result
    data = registry or index()
    province, district, dong = (entity.get(k) for k in ('province', 'district', 'legalDong'))
    parcel, keys = identity.entity_parcel(entity), entity_keys(entity)
    code = str(entity.get('lawdCd') or entity.get('cortarNo') or data['codes'].get((province, district)) or '')[:5]
    point = center or offline_center(entity, day, data)
    located = None
    if point:
        from shapely.geometry import Point
        try:
            x, y = data['forward'](point['longitude'], point['latitude'])
            located = Point(x, y)
        except (KeyError, TypeError, ValueError):
            pass
    matched_boundaries = []
    if located is not None:
        for i in data['tree'].query(located.buffer(50)):
            row, geometry = data['boundaries'][int(i)], data['shapes'][int(i)]
            if not _same_code(row.get('districtCode'), code):
                continue
            import map_zone_policy
            if map_zone_policy.classify(row)['zoneKind'] != 'renewal':
                continue
            boundary_keys = name_keys(row.get('sourceName'), dong)
            if excluded_member(row.get('sourceName'), entity):
                continue
            if not keys.intersection(boundary_keys):
                continue
            if geometry.distance(located) > 50:
                continue
            match = {**row, 'matchMethod':'name_district_and_official_boundary',
                     'matchedSubjectApartmentId':apartment_id, 'containsSubject':geometry.covers(located),
                     'distanceMeters':round(geometry.distance(located)), 'sourcePriority':40,
                     'checkedAt':day.isoformat(), 'keys':boundary_keys,
                     'projectTypeLabel':row.get('projectTypeLabel'), 'district':district, 'province':province}
            match.pop('geometry', None)
            matched_boundaries.append(match)
    matches = []
    address_candidates = data['byAddress'].get((province, district, dong, parcel), []) if parcel else []
    address_groups = [row for row in address_candidates if keys & row['keys'] and len(row['keys']) > 1]
    for row in data['byDistrict'].get((province, district), []):
        if row.get('matchedIdentities') and not any(str(bound.get('apartmentId')) == str(apartment_id)
                                                   for bound in row['matchedIdentities']):
            continue
        if excluded_member(row['name'], entity):
            continue
        if row.get('addressLots') and dong not in {d for d,p in row['addressLots']}:
            continue
        checked = date(row.get('checkedAt'))
        if not checked or not 0 <= (day - checked).days <= policy()['maxSourceAgeDays']:
            continue
        published = date(row.get('sourceDate'))
        if published and published > day:
            continue
        inventory_match = inventory_identity_match(row,entity)
        site_match = official_site_identity_match(row,entity)
        # Imported inventories bind a specific catalogue scope. A generic name
        # and address fallback must not undo a failed bound identity check.
        if (row.get('inventoryFacts') or row.get('siteIdentityProof')) and not (inventory_match or site_match):
            continue
        inventory_match = inventory_match or site_match
        reviewed_subject = row.get('reviewedSubject')
        if reviewed_subject and (row not in address_candidates or
                reviewed_subject != {'apartmentId':apartment_id, 'name':entity.get('name')}):
            continue
        name_match = inventory_match or bool(reviewed_subject or keys & row['keys'])
        address_match = row in address_candidates or inventory_match
        if not name_match and address_match:
            # Joined names such as 극동건영벽산 need the same complete parcel.
            # A numeric phase mismatch (주공1 vs 주공12) still rejects it.
            name_match = any(a in b and len(a) >= 2 and
                set(re.findall(r'\d+', a)) == set(re.findall(r'\d+', b))
                for a in keys for b in row['keys'])
        group_match = address_match and any(
            len(boundary['keys']) > 1 and any(len(key) >= 2 and key in compact(row['name'])
                for key in boundary['keys'] if key not in keys)
            for boundary in matched_boundaries)
        group_match = group_match or address_match and any(
            any(len(key) >= 2 and key in compact(row['name']) for key in group['keys'] if key not in keys)
            for group in address_groups)
        if not name_match and not group_match:
            continue
        shared_block = not address_match and name_match and zone_evidence.joint_project(evidence, row, entity)
        if not address_match and not shared_block:
            # A different representative lot is accepted only for a containing,
            # named joint boundary. A same-name neighbour is never enough.
            linked = [b for b in matched_boundaries if b['containsSubject'] and b['keys'] & row['keys']]
            if not linked:
                result['unresolvedProjects'].append({k:row.get(k) for k in ('id','name','address','stageLabel','sourceUrl')})
                continue
        matches.append({**row, 'matchMethod':row['siteIdentityProof']['method'] if site_match else 'official_inventory_city_name_households_year' if inventory_match else 'exact_district_dong_parcel_and_name' if name_match and address_match
                        else 'verified_joint_parcels' if shared_block else 'joint_name_and_containing_boundary', 'matchedSubjectApartmentId':apartment_id})
    matches += matched_boundaries
    notice = zone_evidence.designation(evidence, apartment_id)
    if notice and not any(terminal(r.get('stageLabel')) or
                          (stage_rating(r.get('stageLabel'), project_kind(r)) or {}).get('points', 0) > 3
                          for r in matches):
        matches.append(notice)
    special_project = _special_reconstruction_project(zone, apartment_id)
    if special_project and not any(
            terminal(row.get('stageLabel')) or
            (project_kind(row) == 'reconstruction' and
             (stage_rating(row.get('stageLabel'), 'reconstruction') or {}).get('points', 0)
             >= (stage_rating(special_project['stageLabel'], 'reconstruction') or {}).get('points', 0))
            for row in matches):
        matches.append(special_project)
    if not matches and not result["unresolvedProjects"] and data.get('seoulAdvisory'):
        from reconstruction_advisory import stage_record
        if advisory := stage_record(entity, day):
            matches.append(advisory)
    if not matches:
        result['status'] = 'unresolved' if result['unresolvedProjects'] else 'not_found'
        if age is None:
            result['status'] = 'building_age_unresolved'
        return result
    # A specific current business disclosure outranks an older map category.
    # Preserve all original evidence and make the precedence reviewable.
    best_priority = max(row['sourcePriority'] for row in matches)
    selected = [row for row in matches if row['sourcePriority'] == best_priority]
    # The business register sometimes identifies the project but leaves the stage blank.
    if all(not row.get('stageLabel') and project_kind(row) == 'remodeling' for row in selected):
        updates = [row for row in matches if row.get('reviewedSubject') and project_kind(row) == 'remodeling'
                   and row.get('stageLabel')]
        if updates:
            selected = updates
    latest = max(str(row.get('sourceDate') or row.get('checkedAt') or '') for row in selected)
    selected = [row for row in selected if str(row.get('sourceDate') or row.get('checkedAt') or '') == latest]
    unique = {row['id']:row for row in selected}
    selected = select_current_projects(list(unique.values()))
    planning_project = evidence.get('project') or {}
    evidence = [{k:row.get(k) for k in ('id','name','address','stageLabel','sourceUrl','sourceDate','checkedAt','sourcePriority')}
                for row in matches]
    # A newer municipal notice can supply the current stage while the official
    # business page retains the earlier milestones for that same project.
    history_matches = {row['id']:row for row in matches
                       if row.get('matchMethod') == 'exact_district_dong_parcel_and_name'
                       and row.get('sourceId') == 'cleanup-business' and project_kind(row) == 'reconstruction'
                       and not terminal(row.get('stageLabel'))}
    for row in selected:
        public = {k:v for k,v in row.items() if k not in ('keys','geometry','point')}
        if project_kind(row) == 'reconstruction':
            history_events = [*(row.get('stageHistory') or []), *_dated_municipal_events(row)]
            verified = planning_project
            if (row.get('id') == verified.get('projectId') or row.get('sourceUrl') in
                    {source.get('url') for source in verified.get('sources', [])}):
                history_events.extend(verified.get('stageHistory') or [])
                for source in verified.get('sources', []):
                    title = re.sub(r'\s+', '', source['title'])
                    if (source.get('verified') and '정비구역지정' in title
                            and not re.search('변경|취소|해제|공람|지정안', title)):
                        history_events.append(dict(stageLabel='정비구역 지정', date=source['announcedAt'],
                                                   sourceUrl=source['url']))
            if (row.get('sourceId') == 'verified-official-stage' and date(row.get('sourceDate'))
                    and re.search('인가$|승인$|정비구역지정$|사업시행자지정', compact(row.get('stageLabel')))):
                history_events.append(dict(stageLabel=row['stageLabel'], date=row['sourceDate'], sourceUrl=row['sourceUrl']))
            zone_record = result.get('specialZone') or {}
            if row.get('sourceUrl') in {entry.get('url') for key in ('designation','trustee')
                                        if (entry := zone_record.get(key))}:
                for key, label in [('designation','정비구역 지정'), ('trustee','사업시행자 지정')]:
                    if entry := zone_record.get(key):
                        history_events.append(dict(stageLabel=label, date=entry['date'], sourceUrl=entry['url']))
            unique_events = {(event['stageLabel'], event['date'], event.get('sourceUrl')): event for event in history_events}
            if unique_events:
                public['stageHistory'] = list(unique_events.values())
        if (len(selected) == 1 and row.get('sourceId') != 'cleanup-business'
                and project_kind(row) == 'reconstruction' and not terminal(row.get('stageLabel'))):
            reviewed_id = row.get('stageHistoryProjectId')
            if reviewed_id:
                source = next((candidate for candidate in address_candidates if candidate['id'] == reviewed_id
                               and candidate.get('sourceId') == 'cleanup-business'
                               and project_kind(candidate) == 'reconstruction'
                               and not terminal(candidate.get('stageLabel'))), None)
            else:
                source = next(iter(history_matches.values())) if len(history_matches) == 1 else None
            if source and source.get('officialStageHistory'):
                public.update(officialStageHistory=source['officialStageHistory'],
                              officialStageHistoryUrl=source['officialStageHistoryUrl'])
        result['projects'].append(public)
    result['evidence'] = evidence
    result['stageSelectionBasis'] = 'official_business_disclosure_then_published_inventory_then_reference_boundary'
    if all(terminal(row.get('stageLabel')) for row in selected):
        result['status'] = 'completed_or_cancelled'
        result['terminalProjects'] = [{key: row.get(key) for key in ('name', 'projectTypeLabel', 'stageLabel', 'sourceUrl')}
                                      for row in result['projects']]
        result['projects'] = []
        return result
    if age is None:
        result['status'] = 'building_age_unresolved'
        result['projects'] = []
        return result
    result['status'] = 'confirmed'
    known_stage = any(str(row.get('stageLabel') or '').strip() and not re.fullmatch(
        r'알\s*수\s*없음|미상|미확인|미정|없음|-|null', str(row.get('stageLabel') or '').strip(), re.I)
        for row in selected)
    stage_checks=[check.get('status') if date(check.get('checkedAt')) and
        0 <= (day-date(check['checkedAt'])).days <= policy()['maxSourceAgeDays'] else None
        for check in [(row.get('stageCollection') or {}) for row in selected]]
    result['stageDataStatus'] = ('collected' if known_stage else 'no_records' if all(s=='no_records' for s in stage_checks)
                                else 'connection_error' if 'connection_error' in stage_checks else 'not_collected')
    kinds = [project_kind(row) for row in selected]
    kind = kinds[0] if kinds and kinds[0] and len(set(kinds)) == 1 else None
    completed = [completed_stage_rating(row, kind, day) for row in selected]
    ratings = [row[0] for row in completed]
    if not kind:
        conflict = len({value for value in kinds if value}) > 1
        result['rating'] = {'state':'missing', 'points':None, 'scoreText':'평가 보류',
                            'reason':('공식 자료에 서로 다른 사업 종류가 있어 단계별 점수를 매기지 않았어요.'
                                      if conflict else '사업 종류가 확인되지 않아 단계별 점수를 매길 수 없어요.'),
                            'code':'project_type_conflict' if conflict else 'project_type_unverified',
                            'version':policy()['version']}
    elif any(not r for r in ratings) or len({r['points'] for r in ratings if r}) != 1:
        result['rating'] = {'state':'missing', 'points':None, 'scoreText':'평가 보류',
                            'reason':('공식 자료의 현재 단계는 확인했지만 별점 기준에 바로 대응하지 않아 점수를 비웠어요.'
                                      if known_stage else '확인한 공식 추진경과에는 날짜별 진행 기록이 게시되지 않았어요.'
                                      if result['stageDataStatus']=='no_records' else '공식 추진경과 연결에 실패했어요. 공식 자료 보기에서 직접 확인할 수 있어요.'
                                      if result['stageDataStatus']=='connection_error' else '공식 사업 정보는 연결했지만 현재 단계 자료는 아직 수집하지 못했어요.'),
                            'sourceStage':' · '.join(dict.fromkeys(str(r.get('stageLabel') or '').strip() for r in selected if r.get('stageLabel'))),
                            'projectType':kind, 'version':policy()['version']}
    else:
        stage, row = ratings[0], selected[0]
        result['rating'] = {'state':'ready', 'points':stage['points'], 'ratio':stage['points']/5,
            'stars':f"{stage['points']:.1f}", 'scoreText':f"{stage['points']:.1f}/5",
            'stageLabel':stage['label'], 'sourceStage':row.get('stageLabel'), 'projectType':kind,
            'ratedSourceStage':completed[0][1], 'ratedStageDate':completed[0][2],
            'usesCompletedHistory':bool(completed[0][2]),
            'sourceDate':row.get('sourceDate'), 'checkedAt':row.get('checkedAt'),
            'sourceUrl':row['sourceUrl'], 'version':policy()['version']}
    return result


def attach(result, entity, day):
    if result.get('apartmentId') == entity.get('apartmentId'):
        try:
            result['ownDevelopment'] = for_apartment(entity, day=day,
                center=result.get('center') or result.get('mapCenter'))
        except (ValueError, OSError, TypeError, KeyError):
            result['ownDevelopment'] = {'version':VERSION, 'apartmentId':entity.get('apartmentId'),
                'status':'error', 'projects':[], 'coverageComplete':False,
                'errorReason':'단지 정비사업 자료를 불러오지 못했어요. 잠시 뒤 리포트를 다시 열어 주세요.'}
        if result.get('snapshotId'):
            import living_area_sources
            result['snapshotId'] = living_area_sources.digest({
                'livingAreaSnapshot':result['snapshotId'], 'ownDevelopment':result['ownDevelopment'],
                'policy':policy()['version']})
    return result

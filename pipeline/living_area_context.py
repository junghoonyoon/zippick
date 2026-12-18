"""Licensed source facts enrich reports independently of complete numeric scores.

Approved apartment coordinates are matched by source ID or reviewed full identity.
Official notices correct stale catalogue names/stages without inventing geometry.
"""
import copy
import datetime as dt
import json
import re
from functools import lru_cache
from pathlib import Path

import config
import living_area_sources as sources

POINTS_PATH = config.ROOT / 'data/living_area_apartment_points.json'
CONTEXT_PATH = config.ROOT / 'data/living_area_official_context.json'


@lru_cache(maxsize=8)
def _read(path, modified):
    return json.loads(Path(path).read_text())


def read(path):
    return copy.deepcopy(_read(str(path), path.stat().st_mtime_ns))


@lru_cache(maxsize=4)
def _verified_context_records(path, modified):
    # The integrity check runs once per file revision, not once per apartment.
    bundle = _read(path, modified)
    records = bundle.get('projects', [])
    if sources.digest(records) != bundle.get('projectsDigest'):
        raise ValueError('official context integrity')
    return records


@lru_cache(maxsize=4)
def _verified_points(path, modified):
    bundle = _read(path, modified)
    rows = bundle.get('rows', [])
    if sources.digest(rows) != bundle.get('rowsDigest') or len(rows) != bundle.get('totalCount'):
        raise ValueError('apartment points integrity')
    by_area = {}
    for row in rows:
        by_area.setdefault((row.get('sgg_addr'), row.get('emd_addr')), []).append(row)
    return {r['apt_cd']: r for r in rows}, by_area


def recent(value, day):
    date = sources.date(value)
    return date is not None and 0 <= (day-date).days <= 120


def _road_address(value):
    """Normalize spelling and whitespace only; never discard the street or number."""
    return re.sub(r'\s+', '', str(value or '').replace('서울특별시', '서울'))


def _shared_road_address(identity, day=None):
    """Use an existing shared address match; this must never initiate geocoding."""
    if not identity.get('apartmentId'):
        return ''
    import kakao_station_distances as stations
    record = stations.cached_record(identity) or {}
    checked = sources.date(str(record.get('fetchedAt') or '')[:10])
    if (record.get('source') != 'kakao-local-v2'
            or record.get('status') not in ('ok', 'station_not_found')
            or record.get('address') != stations.entity_address(identity)
            or record.get('apartmentName') != identity.get('name')
            or not checked or not 0 <= ((day or dt.date.today()) - checked).days <= 120):
        return ''
    return _road_address(record.get('matchedAddress'))


def _official_lot(row):
    # Rows are already grouped by official district and legal dong. Accept
    # only complete parcel addresses, including the numbered administrative dong.
    dong = re.escape(str(row.get('emd_addr') or ''))
    if dong.endswith('동'):
        dong = dong[:-1] + r'(?:제?\d+)?동'
    district = re.escape(str(row.get('sgg_addr') or ''))
    addr = str(row.get('daddr') or '').strip()
    match = re.fullmatch(r'(?:(?:(?:서울특별시|서울시|서울)\s+)?(?:' + district
                         + r'\s+)?' + dong + r'\s+)?(산?\d+(?:-\d+)?)(?:\s*번지)?', addr)
    return match.group(1) if match else None


def exact_binding(target, rows_by_area, *, day=None):
    if target.get('province') and target['province'] != '서울특별시':
        return None
    district = target.get('district', target.get('region'))
    dong, lot = target.get('legalDong'), str(target.get('jibun') or '').strip()
    name = re.sub(r'\s+', '', str(target.get('name') or '')).removesuffix('아파트')
    road = _shared_road_address(target, day)
    if target.get('identityCorrection') and not road:
        from apartment_identity import corrected_entity
        reviewed = corrected_entity({k:v for k,v in target.items() if k != 'identityCorrection'})
        correction = reviewed.get('identityCorrection') or {}
        if correction.get('roadAddress') and recent(correction.get('sourceDate'), day or dt.date.today()):
            road = _road_address(' '.join((target['province'], district, correction['roadAddress'])))
    households = target.get('households')
    matches = []
    for row in rows_by_area.get((district, dong), ()):
        code_match = target.get('kaptCode') and row['apt_cd'] == target['kaptCode']
        name_match = re.sub(r'\s+', '', str(row.get('apt_nm') or '')).removesuffix('아파트') == name
        lot_match = (bool(re.fullmatch(r'산?\d+(?:-\d+)?', lot)) and _official_lot(row) == lot
                     and (not isinstance(households, int) or isinstance(households, bool)
                          or households <= 0 or row.get('tnohsh') == households))
        road_match = (road and road == _road_address(row.get('apt_rdn_addr'))
                      and isinstance(households, int) and not isinstance(households, bool)
                      and households > 0 and row.get('tnohsh') == households)
        if code_match or (name and name_match and (lot_match or road_match)):
            matches.append(row)
    if len(matches) != 1:
        return None
    row = matches[0]
    return {'sourceRecordId':row['apt_cd'], 'district':district, 'legalDong':dong,
            'expectedName':row['apt_nm'], 'expectedRoadAddress':row['apt_rdn_addr'],
            'expectedHouseholds':row['tnohsh']}


def prepare(identity, projects, observation, day):
    projects = copy.deepcopy(projects)
    observation = copy.deepcopy(observation) if observation else {
        'apartmentId': identity.get('apartmentId'),
        'identity': {k: identity.get(k) for k in ('district', 'legalDong', 'jibun')},
        'evidence': {}, 'projectLocations': {}, 'projectRoutes': {}, 'measurements': {},
    }
    # Never repair an invalid imported identity by adding trusted evidence to it.
    if (observation.get('apartmentId') != identity.get('apartmentId') or
            any(observation.get('identity', {}).get(k) != identity.get(k) for k in ('district','legalDong','jibun'))):
        return projects, observation
    if CONTEXT_PATH.exists():
        records = _verified_context_records(str(CONTEXT_PATH), CONTEXT_PATH.stat().st_mtime_ns)
        for record in records:
            if ((record['region'] != identity.get('district') and identity.get('district') not in record.get('nearbyRegions', [])) or not recent(record.get('checkedAt'), day)
                    or not sources.allowed(record['sourceId'], day=day)
                    or not sources.date(record.get('publishedAt')) or record['publishedAt'] > day.isoformat()
                    or record.get('stageAsOf', '') > day.isoformat()
                    or (record.get('referenceApartmentIds') and identity.get('apartmentId') not in record['referenceApartmentIds'])):
                continue
            existing = next((p for p in projects if p['id'] == record['id']), None)
            if existing and any(existing.get(k) != record.get(k) for k in ('region','legalDong','jibun')):
                continue
            updated = copy.deepcopy({k: v for k, v in record.items() if k != 'referenceApartmentIds'})
            if existing:
                updated['previousSource'] = {k: existing.get(k) for k in ('sourceId','sourceRecordId','snapshotId','stageLabel','sourceDate')}
                projects[projects.index(existing)] = updated
            else:
                projects.append(updated)
    if not POINTS_PATH.exists() or not sources.allowed('seoul-apartment-points', day=day):
        return projects, observation
    points_modified = POINTS_PATH.stat().st_mtime_ns
    # Shared cached bundle: read only; copy rows before they enter evidence.
    bundle = _read(str(POINTS_PATH), points_modified)
    if not recent(bundle.get('checkedAt'), day):
        return projects, observation
    indexed, rows_by_area = _verified_points(str(POINTS_PATH), points_modified)
    evidence = observation.setdefault('evidence', {})

    def location(binding):
        row = indexed.get(binding['sourceRecordId'])
        if not row or any(row.get(k) != binding.get(v) for k,v in (
                ('apt_nm','expectedName'),('apt_rdn_addr','expectedRoadAddress'),('tnohsh','expectedHouseholds'))):
            return None
        district = binding.get('district', binding.get('region'))
        if row.get('sgg_addr') != district or row.get('emd_addr') != binding.get('legalDong'):
            return None
        try:
            latitude, longitude = float(row['ycrd']), float(row['xcrd'])
        except (TypeError, ValueError):
            return None
        if not (33 <= latitude <= 39 and 124 <= longitude <= 132):
            return None
        key = 'seoul-apartment:' + row['apt_cd']
        evidence[key] = {'sourceId':'seoul-apartment-points', 'sourceRecordId':row['apt_cd'],
                         'snapshotId':bundle['rowsDigest'], 'asOfDate':bundle['checkedAt'],
                         'publishedAt':sources.stage_date(row['mdfcn_ymd']), 'collectedAt':bundle['collectedAt'],
                         'verificationStatus':'verified',
                         'raw':{'latitude':latitude,'longitude':longitude,'officialRow':copy.deepcopy(row)}}
        return {'latitude':latitude,'longitude':longitude,'geometryType':'point','coordinateBasis':'official_point',
                'verificationStatus':'verified','evidenceIds':[key], 'sourceRecordId':row['apt_cd']}

    if not observation.get('center'):
        for binding in bundle.get('bindings', []):
            if all(identity.get(k) == binding.get(k) for k in ('apartmentId','district','legalDong','jibun')):
                center = location(binding)
                if center:
                    observation['center'] = center
                break
    for binding in bundle.get('projectBindings', []):
        project = next((p for p in projects if p['id'] == binding['projectId']), None)
        if project and all(project.get(k) == binding.get(k) for k in ('name','region','legalDong','jibun')):
            point = location(binding)
            if point:
                observation.setdefault('projectLocations', {}).setdefault(project['id'], point)
    if not observation.get('center') and (binding := exact_binding(identity, rows_by_area, day=day)):
        if point := location(binding):
            observation['center'] = point
    for project in projects:
        if project['id'] not in observation.setdefault('projectLocations', {}) and (binding := exact_binding(project, rows_by_area, day=day)):
            if point := location(binding):
                observation['projectLocations'][project['id']] = point
    return projects, observation


def _has_final_consonant(name):
    ending = str(name or '').rstrip(' )]}').rstrip()
    if not ending:
        return False
    last = ending[-1]
    if '가' <= last <= '힣':
        return (ord(last) - ord('가')) % 28 != 0
    if last.isdigit():
        return last in '013678'
    return False


def _topic(name):
    return '은' if _has_final_consonant(name) else '는'


def _with(name):
    return '과' if _has_final_consonant(name) else '와'


def _subject_particle(name):
    return '이' if _has_final_consonant(name) else '가'


def _project_label(name):
    return name + ' 사업' if name and name[-1].isdigit() else name


def housing_judgment(identity, project):
    """Explain possible effects on the selected apartment, never a promised gain."""
    subject = identity.get('name') or '이 단지'
    named_subject = subject + _topic(subject)
    name = _project_label(project['name'])
    meters = project.get('distanceMeters')
    stage = project.get('stage')
    kind = '재건축' if project.get('projectType') == 'reconstruction' else '재개발'
    kind_effect = '재건축으로' if kind == '재건축' else '재개발로'
    planned_move_in = bool(identity.get('plannedMoveInMonth')) and not identity.get('approvedAt')

    if meters is None:
        headline = f'{named_subject} 주변 {kind}이 매수 판단에 미칠 영향을 아직 알기 어려워요.'
    elif meters > 2000:
        headline = f'{named_subject} 주변 {kind}이 있어도 생활환경이 바뀔지는 확인이 필요해요.'
    elif stage == 'construction' and meters <= 800:
        headline = f'{named_subject} 가까운 공사의 불편과 완공 후 변화를 함께 살펴봐야 해요.'
    elif planned_move_in:
        headline = f'{named_subject} 입주할 때 주변 새 아파트와 가격을 비교해야 해요.'
    elif project.get('benefitClass') == 'direct':
        headline = f'{named_subject} 주변 {kind}까지 이어지는 길이 확인됐어요. 완공 뒤 변화를 살펴보세요.'
    elif meters <= 800:
        headline = f'{named_subject} 주변 {kind_effect} 생활환경이 달라질 수 있어요. 새 아파트와 가격을 비교하세요.'
    else:
        headline = f'{named_subject} 주변 {kind}이 있지만, 이 단지에서 누릴 생활환경 변화는 아직 확인되지 않았어요.'

    stage_name = {'planning':'계획', 'designated':'구역 지정', 'association':'조합 설립',
                  'approved':'사업 인가', 'disposal':'관리처분 인가', 'construction':'공사',
                  'completed':'완공'}.get(stage, project.get('stageLabel') or '단계 미확인')
    if meters is None:
        intro = f'{name}의 {stage_name} 자료는 확인했지만, 이 단지와의 거리는 아직 몰라요. 실제 이용할 길을 확인해야 영향을 판단할 수 있어요.'
    else:
        basis = project.get('distanceLabel') or '대표점 직선거리'
        intro = f'{name}{_topic(name)} {stage_name} 단계예요. 단지에서 {basis} {meters:,.0f}m예요. '
        if project.get('benefitClass') == 'direct':
            intro += '보행 연결은 확인됐지만 완공 시점과 가격 효과는 알 수 없어요.'
        elif planned_move_in:
            intro += '이 단지의 입주 때 주변 사업이 어디까지 진행될지 확인해야 해요.'
        else:
            intro += '실제 이용할 길과 완공 시점은 더 확인해야 해요.'
    return headline, intro


def describe(result, identity):
    """Fact-first narrative. This never fills missing metrics or changes scores."""
    all_projects = [*result['projects'], *result['referenceProjects']]
    by_id = {p['id']: p for p in all_projects}
    projects = list(by_id.values())
    projects.sort(key=lambda p: (0 if p.get('siteAreaM2') else 1 if p.get('distanceMeters') is not None else 2,
                                 p.get('distanceMeters') or 0, p['id']))
    result['displayProjects'] = projects
    from living_area_rail_policy import under_review
    projects = [p for p in projects if p.get('projectType') != 'transport' or not under_review(p)]
    result['coverage'] = {'projects':len(projects), 'mappedProjects':sum(p.get('geometryType') == 'point' for p in projects),
                          'verifiedMetrics':sum(m['value'] is not None for m in result['metrics']),
                          'totalMetrics':len(result['metrics'])}
    routes=[route for route in result.get('transportRoutes',[]) if not under_review(route)]
    route_insight=None
    if routes:
        route_insight={'kind':'transport','title':'철도 노선과 가까워도 이용할 역은 따로 확인해야 해요.',
            'fact':' · '.join(p['name']+' · '+(p.get('stageLabel') or '단계 미확인') for p in routes),
            'impact':'공개 지도에 표시된 노선 자료예요. 이미 개통한 구간이 포함될 수 있어요.',
            'caution':'노선까지의 거리는 역까지의 거리가 아니에요. 이 자료만으로 새 역세권 수혜를 계산하지 않아요.'}
    if not projects and route_insight:
        subject = identity.get('name') or '이 단지'
        result.update(insights=[route_insight],findings=[route_insight['fact']],
                      headline=f'{subject}{_topic(subject)} 철도 노선만으로 교통이 좋아질지 판단하기 어려워요.',
                      intro=route_insight['fact'])
        return result
    if not projects:
        if any(p.get('projectType') == 'transport' and under_review(p) for p in all_projects):
            result.update(insights=[], findings=[],
                headline='주변의 확인된 변화 자료가 부족해요.',
                intro='재추진 중인 철도는 일정이 정해지지 않아 매수 이유에서 제외했어요.')
        return result
    housing = [p for p in projects if p['projectType'] in ('redevelopment','reconstruction')]
    rail = [p for p in projects if p['projectType'] == 'transport']
    supply = [p for p in projects if p['projectType'] == 'new_supply']
    # Lead with the nearest located housing project; an unlocated large area
    # should not determine the apartment-specific buying verdict.
    lead = min((p for p in housing if p.get('distanceMeters') is not None),
               key=lambda p: (p['distanceMeters'], p['id']), default=housing[0] if housing else projects[0])
    insights = []
    if housing:
        p = lead
        fact = p.get('factSummary') or f'{p.get("stageLabel") or "진행 단계 미확인"} 단계예요.'
        if p.get('plannedHouseholds') and not p.get('factSummary'):
            fact += f' {p["plannedHouseholds"]:,}세대가 계획돼 있어요.'
        insights.append({'kind':'housing','title':'주거환경 개선은 가격 기대 요인이에요.', 'fact':p['name']+' · '+fact,
                         'impact': (p.get('positiveFactors') or ['새 주거지와 생활시설이 생길 가능성이 있어요.'])[0],
                         'caution':'보행 연결과 완공 시점이 확인돼야 이 단지에서 체감할 변화를 판단할 수 있어요.', 'projectId':p['id']})
    if rail:
        p=rail[0]
        insights.append({'kind':'transport','title':'예정 철도의 기대를 역세권 가격으로 계산하긴 일러요.',
                         'fact':p.get('factSummary') or p['stageLabel'],
                         'impact':'새 철도는 지역의 이동 선택지를 늘릴 수 있어요.',
                         'caution':p.get('planningNote') or '표시한 거리는 계획 참고 위치까지의 직선거리예요. 새 역 출입구와 실제 도보시간은 미확정이에요.', 'projectId':p['id']})
    elif route_insight:
        insights.append(route_insight)
    planned=[p for p in housing if p.get('plannedHouseholds')]
    if planned:
        facts=' · '.join(f'{p["name"]} {p["plannedHouseholds"]:,}세대' for p in planned[:2])
        insights.append({'kind':'competition','title':'주변 신축과의 가격 차이가 매수 판단의 핵심이에요.',
                         'fact':facts+' 계획을 확인했어요.',
                         'impact':'주거환경 개선과 별개로 새 아파트와의 가격·상품 비교가 중요해져요.',
                         'caution':'계획 물량이며 확정 입주 물량이나 같은 해 공급량이 아니에요.', 'projectId':planned[0]['id']})
    insights.append({'kind':'schedule','title':'사업이 늦어지면 기대한 변화도 늦어져요.',
                     'fact':'사업별로 현재 단계와 기준일을 아래에 표시했어요.',
                     'impact':'구역 지정 이후에도 조합·인가·공사 절차가 남을 수 있어요.',
                     'caution':'확정되지 않은 착공·입주 날짜를 계산에 넣지 않아요.'})
    result['insights']=insights
    result['findings']=[i['title']+' '+i['fact'] for i in insights]
    renewal_plan = result.get('renewalPlanArea') or {}
    result['categoryFacts']={
        'housing':{'label':'주거지 변화','status':'정비계획 확인' if housing else '추가 확인','detail':f'{len(housing)}개 사업의 단계·규모 확인' if housing else '확인된 정비사업 없음'},
        'transport':{'label':'교통 변화','status':'철도 자료 확인' if rail or routes else '추가 확인','detail':rail[0]['stageLabel'] if rail else route_insight['fact'] if route_insight else '현재 연결한 자료에서 새 교통계획을 확인하지 못했어요.'},
        'competitiveness':{'label':'단지 경쟁력','status':'신축 경쟁 검토' if planned else '추가 확인','detail':'공급 계획과 실제 입주는 달라요' if planned else '공급·수요 자료 미확보'}}
    if renewal_plan.get('nearby'):
        result['categoryFacts']['housing']['status'] = '특별정비계획 확인'
        if not housing:
            result['categoryFacts']['housing']['detail'] = renewal_plan['summary']
    near = lead if housing and lead.get('distanceMeters') is not None else None
    subject = identity.get('name') or '이 단지'
    housing_headline, housing_intro = housing_judgment(identity, lead) if housing else (None, None)
    result['judgment']={'headline': housing_headline if housing else f'{subject}{_topic(subject)} 새 철도 계획만으로 교통 개선을 판단하기 어려워요.',
                        'shortTerm': ('공사 일정과 신축 공급 계획을 지켜보세요. 현재 확인한 사업만으로 매수 가격을 높게 잡을 근거는 부족해요.'),
                        'longTerm': (housing_intro if housing else '계획이 실현된 뒤 이용할 역과 이동시간이 달라지는지 확인해야 해요.')}
    result['headline'] = result['judgment']['headline']
    result['intro'] = result['judgment']['longTerm']
    if housing and identity.get('plannedMoveInMonth') and not identity.get('approvedAt'):
        result['insights'].insert(0, {'kind':'competition','title':'내 단지와 주변 재개발을 구분해서 봐야 해요.',
            'fact':f'{identity.get("name", "이 단지")}{_topic(identity.get("name") or "이 단지")} {identity.get("legalDong")} {identity.get("jibun")}의 입주 예정 단지예요.',
            'impact':'주변 정비사업은 별도 주소의 사업만 비교해요.',
            'caution':'내 단지의 신축 전환을 주변 개발 호재로 다시 더하지 않아요.'})
    if near:
        result['proximitySummary']=f'{near["name"]}까지 {near.get("distanceLabel") or "대표점 직선거리"} {near["distanceMeters"]:,.0f}m예요. 도보거리가 아니에요.'
    if supply and not housing and not rail:
        result['headline']=f'{subject}{_topic(subject)} 입주 예정인 새 아파트와 가격을 비교하세요.'
        result['intro']=supply[0].get('factSummary') or '주변 새 아파트의 입주 계획을 확인했어요.'
        result['judgment'].update(headline=result['headline'],longTerm=result['intro'])
        result['insights'].insert(0,{'kind':'competition','title':'주변 입주 물량은 가격 경쟁에 영향을 줄 수 있어요.',
            'fact':supply[0]['name']+' · '+result['intro'],
            'impact':'같은 평형의 가격과 입주 시점을 비교하세요.',
            'caution':'공고 공급분이며 전체 단지 규모나 확정 입주 물량과 다를 수 있어요.'})
    result['confidence']='partial_verified' if result['score'] is None else 'reviewed'
    return result


VERDICT_POLICY_VERSION = 'living-area-verdict-v21'
VERDICT_LABELS = {'good':('좋아요', '좋아요.'), 'normal':('보통', '보통이에요.'),
                  'weak':('약해요', '약해요.'), 'pending':('판단 보류', '판단을 보류했어요.')}
STAGE_MEANING = {'planning':'계획만 나온 초기 단계', 'designated':'구역 지정만 된 초기 단계',
                 'association':'조합을 만든 중간 단계', 'approved':'사업 인가를 받은 중반 단계',
                 'disposal':'관리처분 인가를 받은 착공 바로 전 단계', 'construction':'공사 중인 단계',
                 'completed':'공사가 끝난 단계'}
EARLY_STAGES = {'planning', 'designated'}


# Typical durations are general practice for Korean redevelopment, not a schedule.
TYPICAL_TIMING = {
    'planning':'초기 단계라 입주까지 보통 10년 이상 걸려요.',
    'designated':'초기 단계라 입주까지 보통 10년 이상 걸려요.',
    'association':'인가와 관리처분이 남아 있어 입주까지 보통 7~10년 걸려요.',
    'approved':'관리처분과 이주 뒤 입주까지 보통 5~7년 걸려요.',
    'disposal':'착공까지 보통 1~2년, 그 뒤 입주까지 약 3년 걸려요.',
    'construction':'착공 뒤 입주까지 보통 3년 걸려요.',
}
PROJECT_CHECK = {
    'planning':'초기 단계라 사업이 취소되거나 늦어질 수 있어요.',
    'designated':'초기 단계라 사업이 취소되거나 늦어질 수 있어요.',
    'association':'사업 인가와 관리처분까지 진행되는지 살펴보세요.',
    'approved':'관리처분 일정과 추가 분담금을 확인하세요.',
    'disposal':'이주가 시작되면 주변 전세 수요가 늘 수 있어요.',
    'construction':'입주가 몰리면 주변 전세가가 흔들릴 수 있어요.',
}
STAGE_SHORT = {'planning':'계획', 'designated':'구역 지정', 'association':'조합 설립', 'approved':'사업 인가',
               'disposal':'관리처분', 'construction':'공사 중', 'completed':'완공'}


def _project_impact(meters, households):
    scale = f'{households:,.0f}세대 규모예요. ' if households and households >= 3000 else ''
    if meters <= 500:
        return scale + '가까워 생활시설 변화가 직접 닿을 수 있어요.'
    if meters <= 1000:
        return scale + '같은 생활권이라 주변 상권·학교가 달라질 수 있어요.'
    return scale + '거리가 있어 이 단지에 미치는 영향은 더 작을 수 있어요.'


def key_projects(housing_component, projects, limit=3):
    """The projects that drive the housing score, each explained by impact and timing."""
    rows = [row for row in housing_component.get('inputs') or []
            if row.get('stage') != 'completed' and isinstance(row.get('distanceMeters'), (int, float))]
    rows.sort(key=lambda row:(-(row.get('contributionScore') or 0), row['distanceMeters']))
    chosen = rows[:limit]
    near = next((row for row in rows if row['distanceMeters'] <= 1000), None)
    if near and near not in chosen and chosen:
        chosen[-1] = near
    by_id = {p.get('id'):p for p in projects}
    cards = []
    for row in chosen:
        project = by_id.get(row.get('projectId'), {})
        stage = row.get('stage')
        households = row.get('plannedHouseholds')
        move_in = project.get('plannedMoveInMonth')
        if move_in:
            year, _, month = str(move_in).partition('-')
            timing = f'입주 예정 {year}년' + (f' {int(month[:2])}월' if month[:2].isdigit() else '') + '이에요. 공식 자료 기준이에요.'
            basis = 'official'
        else:
            timing = TYPICAL_TIMING.get(stage) or '진행 단계를 더 확인해야 해요.'
            basis = 'typical'
        cards.append({'projectId':row.get('projectId'),
                      'name':_project_label(row.get('name') or project.get('name') or '주변 사업'),
                      'distanceMeters':round(row['distanceMeters']), 'stage':stage,
                      'stageText':(row.get('specialStage') and row.get('stageLabel')) or STAGE_MEANING.get(stage) or (row.get('stageLabel') or '진행 단계 확인 중'),
                      'households':households, 'impact':_project_impact(row['distanceMeters'], households),
                      'timing':timing, 'timingBasis':basis,
                      'check':PROJECT_CHECK.get(stage) or '사업 진행 상황을 확인하세요.'})
    others = [row for row in rows if row not in chosen]
    groups = {}
    for row in others:
        count, homes = groups.get(row.get('stage'), (0, 0))
        groups[row.get('stage')] = (count + 1, homes + (row.get('plannedHouseholds') or 0))
    order = ['construction', 'disposal', 'approved', 'association', 'designated', 'planning']
    parts = [f'{STAGE_SHORT[key]} {groups[key][0]}곳' + (f'({groups[key][1]:,.0f}세대)' if groups[key][1] else '')
             for key in order if key in groups]
    return cards, (f'그 밖의 {len(others)}곳: ' + ' · '.join(parts) if others else '')


def _station_distance_meaning(meters):
    if meters <= 800:
        return '걸어서 다닐 만한 거리예요'
    if meters <= 1500:
        return '매일 걸어서 타기엔 조금 먼 거리예요'
    return '매일 걸어서 타기엔 먼 거리예요'


def regional_rail_news(result, identity, rail_component):
    """Same-city rail plans whose local stops have no decided location yet.

    Lines with a located local stop were already judged by distance, so only
    plans that distance cannot judge yet are shown as news, never scored.
    """
    from living_area_rail_policy import under_review
    try:
        import rail_station_mapping
        stations = [rail_station_mapping.annotate(row) for row in rail_station_mapping.load().get('stations', [])]
    except (OSError, ValueError, KeyError):
        return []
    places = {identity.get('city'), identity.get('district')} - {None, ''}
    judged = {row.get('lineId') for key in ('inputs', 'excludedStations') for row in rail_component.get(key) or []}
    news = []
    for item in (result.get('capitalTransport') or {}).get('matchedPlans') or []:
        if item.get('category') != 'rail' or under_review(item) or item.get('id') in judged:
            continue
        local = [row for row in stations if row.get('lineId') == item.get('id') and row.get('sigungu') in places]
        if not local or any(row.get('locationStatus') == 'located' for row in local):
            continue
        dated = f' · 자료 {item["sourceDate"]}' if item.get('sourceDate') else ''
        news.append(f'**{item["name"]}** · {item.get("stage") or "진행 단계 확인 중"}{dated}. {item.get("note") or ""}'.strip())
    return news[:2]


def conclude(result, identity):
    """Lead with a buying judgment after the housing and rail plan scores exist.

    A nearby plan is not a verified price gain or a usable new station.
    """
    subject = identity.get('name') or '이 단지'
    named_subject = subject + _topic(subject)
    from living_area_plan_rating import rating_projects
    projects = rating_projects(result, identity)
    housing = [p for p in projects if p.get('projectType') in ('redevelopment', 'reconstruction')]
    plan = result.get('planRating') or {}
    score = plan.get('score')
    components = plan.get('components') or {}
    housing_component = components.get('housing') or {}
    housing_count = housing_component.get('projectCount') or 0
    lead = next((p for p in housing if p.get('id') == housing_component.get('selectedProjectId')), None)
    if lead is None:
        lead = min((p for p in housing if p.get('distanceMeters') is not None),
                   key=lambda p: (p['distanceMeters'], p['id']), default=housing[0] if housing else None)
    lead_name = _project_label(lead['name']) if lead else None
    rail_component = components.get('transport') or {}
    rail_input = max((row for row in rail_component.get('inputs', [])
                      if row.get('projectId') == rail_component.get('selectedProjectId')),
                     key=lambda row: row.get('rawScore', -1), default=None)
    rail_project = next((p for p in projects if p.get('id') == (rail_input or {}).get('projectId')), None)
    rail_name = rail_project['name'] if rail_project else (rail_input or {}).get('name')
    from living_area_rail_policy import under_review
    route = next((route for route in result.get('transportRoutes') or [] if not under_review(route)), None)
    # A distance-based score exclusion does not erase an actual rail project.
    nearby_planned = [row for row in (plan.get('transportCoverage') or {}).get('nearbyPlannedStations', [])
                      if row.get('serviceStatus') != 'operating' and not under_review(row)]
    excluded_stations = [row for row in rail_component.get('excludedStations', []) if not under_review(row)]
    rail_known = bool(rail_input or nearby_planned or excluded_stations or route)
    if not rail_name:
        rail_name = next((row.get('name') or row.get('lineName') for row in nearby_planned + excluded_stations
                          if row.get('name') or row.get('lineName')), None)
    direct = lead is not None and lead.get('benefitClass') == 'direct'
    planned_move_in = bool(identity.get('plannedMoveInMonth')) and not identity.get('approvedAt')
    sub_scores = plan.get('subScores') or {}
    housing_score = sub_scores.get('housing')
    transport_score = sub_scores.get('transport')
    map_station_only = (plan.get('transportCoverage') or {}).get('status') == 'map_reference_only'
    stations_outside = (plan.get('transportCoverage') or {}).get('status') == 'mapped_stations_outside_2km'
    station_mapping_incomplete = (plan.get('transportCoverage') or {}).get('status') == 'station_mapping_incomplete'
    transport_reason = (rail_component.get('summary') or (plan.get('missingReasons') or {}).get('transport')
                        or '새 철도 계획의 역 위치·진행 단계 자료가 부족해 교통 점수를 계산하지 못했어요.')
    strong_plans = (score is not None and score >= 3.8 and lead is not None and rail_input is not None
                    and (housing_score or 0) >= 3.5 and (transport_score or 0) >= 3.5)
    # Multiple scored housing plans and a nearby scored station can describe a
    # changing neighborhood even when the single best rail plan is only moderate.
    nearby_housing = {row.get('projectId') for row in housing_component.get('inputs', [])
                      if row.get('projectId') and isinstance(row.get('distanceMeters'), (int, float))
                      and 0 <= row['distanceMeters'] <= 2000}
    clustered_plans = (score is not None and score >= 3.8 and lead is not None and rail_input is not None
                       and (housing_score or 0) >= 3.5 and (transport_score or 0) >= 3.0
                       and len(nearby_housing) >= 3
                       and any(row.get('projectId') in nearby_housing and isinstance(row.get('distanceMeters'), (int, float))
                               and row['distanceMeters'] <= 800 for row in housing_component.get('inputs', []))
                       and isinstance(rail_input.get('distanceMeters'), (int, float))
                       and rail_input['distanceMeters'] <= 1500)
    lead_row = next((row for row in housing_component.get('inputs', [])
                     if lead and row.get('projectId') == lead.get('id')), None) or {}
    lead_meters = lead_row.get('distanceMeters', (lead or {}).get('distanceMeters'))
    lead_stage = lead_row.get('stage') or (lead or {}).get('stage')
    households_total = housing_component.get('plannedHouseholdsTotal')
    rail_meters = (rail_input or {}).get('distanceMeters')
    housing_known = housing_score is not None
    transport_known = transport_score is not None

    # Briefing frame: verdict -> one-line reason -> strengths/weaknesses -> advice.
    # "**" marks the one phrase per line that the report screen shows in bold.
    strengths, weaknesses, unknowns, caveats = [], [], [], []
    if lead:
        brief_lead = lead_name if re.search(r'(구역|사업|재개발|재건축|아파트|단지|차)$', lead_name) else lead_name + ' 사업'
        named_lead = brief_lead + _topic(brief_lead)
        stage_text = (lead_row.get('specialStage') and lead_row.get('stageLabel') + ' 단계') or STAGE_MEANING.get(lead_stage) or ((lead.get('stageLabel') or '진행 단계 미확인') + ' 단계')
        if isinstance(lead_meters, (int, float)):
            lead_text = (f'가장 영향이 큰 {named_lead} 직선 {lead_meters:,.0f}m 떨어져 있고, {stage_text}예요.'
                         if housing_count > 1 else
                         f'{named_lead} 직선 {lead_meters:,.0f}m 떨어져 있고, **{stage_text}**예요.')
        else:
            lead_text = f'{named_lead} **{stage_text}**예요. 이 단지와의 거리는 확인 중이에요.'
        if housing_count > 1:
            firm_total = housing_component.get('firmHouseholdsTotal') or 0
            firm_text = (f'이 중 **공사 중이거나 착공 바로 전인 사업은 {firm_total:,.0f}세대**예요. ' if firm_total else
                         '이 중 **공사 중이거나 착공 바로 전인 사업은 아직 없어요**. ')
            lead_text = (f'직선 2km 안에 정비사업이 {housing_count}곳이에요. '
                         + (('세대수가 확인된 곳의 ' if housing_component.get('areaOnlyProjectCount') else '')
                            + f'계획 세대는 모두 {households_total:,.0f}세대예요. ' + firm_text if households_total else '')
                         + lead_text)
        if direct:
            lead_text += f' 단지에서 {brief_lead}까지 걸어가는 길도 확인됐어요.'
        if (housing_score if housing_known else score if score is not None else 3.0) >= 3.0:
            strengths.append(lead_text)
        else:
            weaknesses.append(lead_text + ' 규모와 거리를 따지면 가점은 작아요.')
    elif score is None:
        unknowns.append('현재 자료에서 직선 2km 안의 정비사업을 찾지 못했어요.')
    else:
        weaknesses.append('직선 2km 안에 확인된 정비사업이 없어요.')

    if rail_input:
        station = rail_input.get('name') or rail_name
        line = rail_input.get('lineName') or rail_name
        station_label = station if not line or line in station else f'{line} {station}'
        extension = rail_input.get('kind') == 'line_extension'
        if isinstance(rail_meters, (int, float)) and extension:
            pending = '·'.join(rail_input.get('pendingStations') or [])
            rail_text = (f'이미 운행 중인 {station_label}까지 직선 {rail_meters:,.0f}m예요. '
                         f'이 노선에 **{pending} 정차가 더해질 예정**이에요.')
            if (transport_score if transport_known else 3.0) >= 3.0:
                strengths.append(rail_text)
            else:
                weaknesses.append(rail_text + ' 새 교통 가점은 작아요.')
            caveats.append('이미 타는 노선이 더 이어지는 변화라서 새 역 가점의 절반만 반영했어요.')
        elif isinstance(rail_meters, (int, float)):
            rail_text = f'{station_label} 예정 위치가 직선 {rail_meters:,.0f}m예요. **{_station_distance_meaning(rail_meters)}**.'
            if (transport_score if transport_known else 3.0) >= 3.0:
                strengths.append(rail_text)
            else:
                weaknesses.append(rail_text + ' 새 교통 가점은 작아요.')
            caveats.append('새 노선 출입구와 걸어가는 시간은 확인되지 않았어요.')
        else:
            unknowns.append(f'{station_label} 계획은 있지만, 이 단지에서 이용할 역 위치는 확인 중이에요.')
    elif transport_score == 0 and rail_component.get('reconsideredWithoutSchedule'):
        weaknesses.append(transport_reason)
    elif transport_score == 0 and rail_component.get('noUsefulPlannedStation'):
        weaknesses.append('새 철도 계획은 있지만, 기존 역보다 멀어 거리 기준상 가점에서 제외했어요.')
        caveats.append('예정역이 지금 걸어서 타는 역보다 멀어 가점은 주지 않았어요. 새 노선으로 이동시간이 얼마나 줄어드는지는 따로 확인해야 해요.')
    elif transport_score == 0 and stations_outside:
        weaknesses.append('직선 2km 안에 새로 생길 예정역이 없어요.')
        unlocated = rail_component.get('unlocatedLocalStations') or []
        if unlocated:
            caveats.append('·'.join(name.split(' · ')[0] for name in unlocated[:3])
                           + (f' 등 {len(unlocated)}곳' if len(unlocated) > 3 else '')
                           + '은 위치가 아직 정해지지 않아 거리 판단에서 빠졌어요.')
    elif map_station_only or stations_outside or station_mapping_incomplete or not route:
        unknowns.append(transport_reason)
    else:
        route_meters = route.get('distanceMeters')
        unknowns.append(f'{route["name"]}' + (f'까지 직선 {route_meters:,.0f}m예요. ' if route_meters is not None else ' 노선 자료만 확인했어요. ')
                        + '이용할 역 위치를 몰라 교통 점수는 계산하지 않았어요.')

    if score is None:
        verdict = 'pending'
        if housing_known and not transport_known:
            reason = (('정비사업은 기대되지만, 교통 점수는 보류했어요' if housing_score >= 3.0 else
                       '정비사업 가점은 작고, 교통 점수는 보류했어요') if rail_known else
                      ('정비사업은 기대되지만, 교통 자료가 아직 없어요' if housing_score >= 3.0 else
                       '정비사업 가점은 작고, 교통 자료는 아직 없어요'))
            advice = [f'{named_subject} 주거환경만 보면 기대할 만해요.' if housing_score >= 3.0 else
                      f'{named_subject} 주변 주거환경 변화가 크지 않아요.',
                      '교통 자료가 들어오면 판정을 다시 내려요.']
        elif transport_score == 0 and stations_outside and not housing_known:
            reason = '2km 안에 새 예정역이 없고, 주거환경 자료는 아직 없어요'
            advice = ['새 철도로 교통이 좋아질 계획은 확인되지 않았어요.', '주거환경 자료가 들어오면 판정을 다시 내려요.']
        elif transport_known and not housing_known:
            reason = ('새 철도는 기대되지만, 주거환경 자료가 아직 없어요' if transport_score >= 3.0 else
                      '새 철도 가점은 작고, 주거환경 자료는 아직 없어요')
            advice = [f'{named_subject} 새 철도 계획만 확인했어요.', '주거환경 자료가 들어오면 판정을 다시 내려요.']
        else:
            reason = ('주변 사업은 보이지만, 판단할 자료가 아직 부족해요' if lead and (rail_input or route) else
                      '정비사업은 보이지만, 판단할 자료가 아직 부족해요' if lead else
                      '철도 계획은 보이지만, 판단할 자료가 아직 부족해요' if rail_input or route else
                      '판단할 자료가 아직 부족해요')
            advice = ['사업 위치와 새 역 자료가 확인되면 다시 평가할 수 있어요.']
    elif direct and score >= 3.5:
        verdict = 'good'
        reason = '정비사업 구역까지 걸어가는 길이 이어져 있어요'
        advice = ['완공 시점에 주변 새 아파트 가격과 비교해 보세요.']
    elif strong_plans:
        verdict = 'good'
        reason = '정비사업과 새 역, 두 계획이 함께 있어요'
        advice = [f'{named_subject} 주변 새 아파트와 가격 차이를 비교해, 계획이 얼마나 반영됐는지 살펴보세요.']
    elif clustered_plans:
        verdict = 'good'
        reason = '정비사업이 몰려 있고, 예정역도 가까워요'
        advice = ['사업마다 속도가 달라요. 가까운 사업의 단계와 일정을 살펴보세요.']
    elif score >= 3.8:
        # Rail is only a bonus now, so a large, advanced housing change alone can be good.
        verdict = 'good'
        reason = ('정비사업과 새 철도 계획이 함께 있어요' if rail_input and (transport_score or 0) >= 3.0 else
                  '정비사업 규모가 커서 동네가 크게 바뀔 곳이에요')
        advice = ['가까운 사업의 입주 시기와 주변 전세 물량을 함께 살펴보세요.']
    else:
        verdict = 'weak' if score < 3.0 else 'normal'
        if lead and housing_known and transport_known and housing_score >= 3.5 and transport_score < 3.0:
            reason = ('정비사업과 새 철도 계획은 있지만, 교통 가점은 없어요'
                      if rail_component.get('noUsefulPlannedStation') else
                      ('정비사업은 많지만, ' if housing_count >= 3 else '정비사업은 기대되지만, ')
                      + ('새 교통 호재는 약해요' if rail_known else '확인한 예정역은 직선 2km 밖에 있어요'))
            advice = ['가까운 정비사업이 실제 착공 단계에 들어가는지 확인하세요.']
        elif lead and rail_name and housing_known and transport_known and transport_score >= 3.5 and housing_score < 3.0:
            reason = '새 역은 기대되지만, 동네 변화는 작아요'
            advice = ['개통 시기와 실제 이용할 역 위치를 공식 자료에서 확인하세요.']
        elif planned_move_in and verdict == 'normal':
            reason = '주변 사업이 입주 때까지 얼마나 진행될지가 관건이에요'
            advice = ['입주 시점에 주변 공사가 끝나지 않는 곳이 있는지 확인하세요.']
        elif verdict == 'weak':
            if lead and lead_stage in EARLY_STAGES and isinstance(lead_meters, (int, float)) and lead_meters > 1000:
                reason = '계획은 있지만, 아직 초기이고 거리도 멀어요'
                advice = ['사업이 조합 설립이나 인가까지 진행되는지 공식 자료를 확인하세요.']
            else:
                reason = ('주변 계획은 있지만, 가점이 될 만큼 크지 않아요' if lead or rail_name else
                          '주변에 큰 변화 계획이 아직 없어요')
                advice = ['현재 교통·학교·상권이 생활에 맞는지 먼저 확인하세요.']
        else:
            reason = ('정비사업과 새 철도 계획은 있지만, 교통 가점은 없어요'
                      if lead and rail_component.get('noUsefulPlannedStation') else
                      '정비사업과 새 철도 계획이 있지만, 효과는 보통이에요' if lead and rail_known else
                      '정비사업은 있지만, 새 교통 계획은 확인되지 않았어요' if lead else
                      '새 철도 계획은 있지만, 주변 정비사업은 확인되지 않았어요' if rail_name else
                      '확인된 계획의 실제 효과는 더 지켜봐야 해요')
            advice = ['가까운 사업의 진행 단계와 일정이 공식 자료로 확인되는지 살펴보세요.']

    renewal_plan = result.get('renewalPlanArea') or {}
    plan_headline = bool(renewal_plan.get('nearby') and verdict != 'good')
    if renewal_plan.get('nearby'):
        if plan_headline:
            reason = renewal_plan['summary'].rstrip('.') + '. 생활환경이 달라질 시점은 사업마다 달라요'
            advice = ['지도에서 각 구역의 진행 단계와 고시를 볼 수 있어요.']
        if not housing_known:
            plan.setdefault('missingReasons', {})['housing'] = '정비계획에 포함된 구역을 확인했어요. 점수를 계산하려면 사업별 공급 규모와 진행 단계가 더 필요해요.'

    elif renewal_plan.get('ownZone') and not housing_known and renewal_plan.get('locationAvailable'):
        plan.setdefault('missingReasons', {})['housing'] = (
            '이 단지의 정비사업은 따로 평가해요. 직선 2km 안에 점수를 낼 수 있는 다른 정비사업 자료가 없어요.')

    if lead_meters is not None or rail_meters is not None:
        caveats.insert(0, '거리는 모두 직선 기준이에요. 실제 걸어가는 길과 달라요.')
    operating_stations = (plan.get('transportCoverage') or {}).get('nearbyOperatingStations', [])
    extended_lines = {row.get('lineId') for row in rail_component.get('inputs', []) if row.get('kind') == 'line_extension'}
    operating_stations = [row for row in operating_stations if row.get('lineId') not in extended_lines]
    if operating_stations:
        current = operating_stations[0]
        caveats.append(f'지금 이용하는 {current["name"]}까지는 직선 {current["distanceMeters"]:,}m예요. '
                       '이미 있는 교통이라 변화 점수에는 넣지 않았어요.')
    if verdict == 'good' and not direct:
        caveats.append('계획 점수는 실제로 누릴 이점이나 집값 상승을 뜻하지 않아요.')
    if verdict == 'weak' and not plan_headline:
        caveats.append("'약해요'는 지금 살기 나쁘다는 뜻이 아니에요. 앞으로 바뀔 거리가 적다는 뜻이에요.")

    news = regional_rail_news(result, identity, rail_component)

    label, sentence = VERDICT_LABELS[verdict]
    headline = reason + '.' if plan_headline else f'생활권 변화는 {sentence} {reason}.'
    if plan_headline:
        label = '특별정비계획 확인'
    intro = ' '.join(advice)
    cards, others_summary = key_projects(housing_component, projects)
    result['briefing'] = {'verdict':verdict, 'label':label, 'reason':reason + '.', 'planHeadline':plan_headline,
                          'keyProjects':cards, 'otherProjectsSummary':others_summary,
                          'strengths':strengths, 'weaknesses':weaknesses, 'unknowns':unknowns, 'news':news,
                          'advice':advice, 'caveats':caveats}
    result['headline'] = headline
    result['intro'] = intro
    result.setdefault('judgment', {}).update(headline=headline, shortTerm=reason + '.', longTerm=intro,
                                             policyVersion=VERDICT_POLICY_VERSION)
    if result.get('snapshotId'):
        result['snapshotId'] = sources.digest({'planSnapshot':result['snapshotId'],
                                               'judgmentVersion':VERDICT_POLICY_VERSION,
                                               'headline':headline, 'intro':intro,
                                               'briefing':result['briefing']})
    return result


def save_points(rows, *, day=None, path=None):
    """Promote a complete official export; preserve reviewed identity bindings."""
    day = day or dt.date.today()
    path = path or POINTS_PATH
    if not sources.allowed('seoul-apartment-points', day=day) or not rows:
        raise sources.SourceError('공식 단지 좌표의 이용조건과 전체 파일을 확인해야 해요.')
    keys = ('sn','apt_cd','apt_nm','sgg_addr','emd_addr','daddr','apt_rdn_addr',
            'xcrd','ycrd','tnohsh','use_aprv_ymd','mdfcn_ymd')
    sanitized = [{k:r.get(k) for k in keys} for r in rows]
    ids = [r['apt_cd'] for r in sanitized]
    if any(not k for k in ids) or len(ids) != len(set(ids)):
        raise sources.SourceError('공식 단지 고유값이 없거나 중복돼요.')
    old = read(path) if path.exists() else {}
    payload = {'sourceId':'seoul-apartment-points', 'checkedAt':day.isoformat(),
               'collectedAt':dt.datetime.now(dt.timezone.utc).isoformat(),
               'totalCount':len(rows), 'originalRowsDigest':sources.digest(rows),
               'rowsDigest':sources.digest(sanitized), 'rows':sanitized,
               'bindings':old.get('bindings', []), 'projectBindings':old.get('projectBindings', [])}
    temporary = path.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2)+'\n')
    temporary.replace(path)

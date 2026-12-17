"""Shared renewal-condition adapter using local common rules.

The historical module/envelope names remain for callers. Legacy evidence schemas
and cache utilities are retained for migration, but no review/request/evaluate
entry point calls an AI service or reads its judgments.
"""
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import threading
import time

import config
import apartment_development
import reconstruction_relief as policy
import shared_data
import typesafe_jev
import renewal_comparison
import renewal_rating
import remodeling_age
import remodeling_conditions
import renewal_rules
import renewal_evidence

VERSION = 'reconstruction-ai-v2'
DB_PATH = config.CACHE_DIR / 'reconstruction_ai.sqlite3'
MAX_AGE_DAYS = 7
RULES_REVIEWED_AT = dt.date(2026,11,16)
# Conservative presentation gate, not an empirically calibrated approval rate.
MIN_CHOICE_PROBABILITY = .70
_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix='reconstruction-jev')
_LOCK = threading.RLock()
_JOBS = {}
_BLOCKED_UNTIL = 0
SCHEMES = (*policy.SOURCES, 'remodeling')
LABELS = {**{key: value[0] for key, value in policy.SOURCES.items()}, 'remodeling':'리모델링'}
REMODELING_SOURCE = 'https://www.law.go.kr/lsInfoP.do?joNo=000200&lsId=001809'
POLICIES = {
    'reconstruction_300': '도시정비법 제54조: 적용 대상 정비사업은 지방도시계획위원회 심의를 거쳐 법적상한까지 완화를 검토할 수 있다. 제3종일반주거지역의 일반 법적 상한은 300%다. 높이·일조 등 건축 제한과 국민주택규모 주택 건설 의무가 있다. 용도지역만으로 적용 요건 충족이나 300% 승인을 뜻하지 않는다.',
    'small_reconstruction_300': '서울시 소규모재건축: 현재 전체 사업구역은 1만㎡ 미만·200세대 미만 등 요건과 적용 용도지역, 노후도, 공공기여 및 심의를 따로 충족해야 한다. 규모 조건만으로 300%가 승인되지는 않는다.',
    'station_longlease_500': '서울시 역세권 장기전세: 사업면적 최대 3만㎡ 범위와 승강장·사업구역 경계, 용도지역, 사업 방식, 공공기여 등 운영기준과 심의를 충족해야 한다. 역과 가까운 것만으로 500% 적용 근거가 되지는 않는다.',
    'station_activation_500': '서울시 2026-04-30 역세권 활성화 기준: 승강장 경계로부터 중심지·환승역 350m, 그 외 250m를 중심으로 한 가로구역 등이 대상이다. 통상 1,500~10,000㎡, 예외적 자문과 사업 방식에 따른 요건이 있다. 단지 중심점~역 직선거리는 법적 경계 거리가 아니지만 사전 검토 의견의 참고가 된다. 용도지역 변경·공공기여·심의가 필요하며 역과 가깝다는 사실은 500% 적용 확정이 아니다.',
    'remodeling': '주택법 제2조제25호: 노후화 억제·기능 향상을 위한 대수선과 증축 등의 리모델링이 있다. 증축형은 사용승인 후 원칙적으로 15년 이상(지역 조례에 따라 15~20년 미만 별도 기준 가능)과 구조 안전성 등 요건을 검토한다. 기존 용적률이 높다고 리모델링이 금지되지는 않지만, 높은 용적률이나 연식만으로 사업성·증축량·일반분양 물량을 확정하지 않는다. 공사비, 주민 동의, 안전성·배치·주차와 인허가가 따로 필요하다.',
}
LIMITATION = '공식 적용·승인이 확인되지 않은 경로는 AI의 사전 검토 의견이에요. 사업비·주민 동의·구조 안전성·심의 결과에 따라 달라질 수 있어요.'


def _stamp(path):
    try:
        info = path.stat()
        return info.st_mtime_ns, info.st_size
    except OSError:
        return None


def revision():
    import renewal_regulatory_assessment
    return [renewal_regulatory_assessment.revision(),VERSION,renewal_evidence.VERSION,_stamp(Path(renewal_evidence.__file__)),_stamp(renewal_evidence.POLICY_PATH),renewal_rules.VERSION,_stamp(Path(__file__)),_stamp(Path(renewal_rules.__file__)),
            _stamp(renewal_rules.POLICY_PATH),_stamp(Path(renewal_comparison.__file__)),
            _stamp(Path(renewal_comparison.renewal_zoning_policy.__file__)),_stamp(Path(remodeling_age.__file__)),
            _stamp(Path(remodeling_conditions.__file__)),apartment_development.revision()]


def _num(value):
    return (float(value) if isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value > 0 else None)


def _date(value):
    try:
        text = str(value or '')[:10]
        if len(text)==8 and text.isdigit():
            text=f'{text[:4]}-{text[4:6]}-{text[6:]}'
        return dt.date.fromisoformat(text)
    except ValueError:
        return None


@lru_cache(maxsize=4)
def _station_records(path, stamp):
    if stamp is None:
        return {}
    body=json.loads(Path(path).read_text())
    return body.get('records') or {}


def _station(entity, day):
    # Read the same versioned shared file as other consumers, including a pinned
    # audit snapshot. Never collect a local substitute or copy coordinates to Jev.
    import kakao_station_distances as stations
    path=shared_data.cache_path('apartment_station_distances.json')
    try:
        records=_station_records(str(path),_stamp(path))
        row=records.get(stations.entity_id(entity)) or records.get(stations._legacy_entity_id(entity)) or {}
        checked=_date(row.get('fetchedAt'))
        distance=row.get('nearestStationDistance')
        if (row.get('status')!='ok' or row.get('address')!=stations.entity_address(entity)
                or row.get('apartmentName')!=entity.get('name') or not checked
                or not 0 <= (day-checked).days <= 180 or isinstance(distance,bool)
                or not isinstance(distance,(int,float)) or not math.isfinite(distance) or distance<0):
            return {}
        return {'name':row.get('nearestStationName'),'distanceMeters':distance,
                'distanceType':row.get('stationDistanceType') or 'straight_line',
                'source':row.get('source'),'checkedAt':row.get('fetchedAt'),
                'legalBoundaryVerified':False}
    except (OSError,ValueError,TypeError,AttributeError):
        return {}


@lru_cache(maxsize=24000)
def _development_cached(entity_json, source_revision, day):
    try:
        value=apartment_development.for_apartment(json.loads(entity_json),day=day)
        return value
    except (OSError,ValueError,TypeError):
        return {'status':'connection_error'}


def _development(entity, day):
    fields=('apartmentId','name','aliases','province','district','legalDong','jibun','cortarNo','lawdCd',
            'approvedAt','buildYear','buildingAge','households','kaptCode','status','aggregate','sectionIdentity')
    return _development_cached(json.dumps({k:entity.get(k) for k in fields},sort_keys=True),
                               apartment_development.revision(),day)


def prepare(entity, model, *, day=None, source_confirmed=False):
    """Bind every inference to an exact identity and relevant validated evidence."""
    day = day or dt.date.today()
    identity = {key: str(entity.get(key) or '') for key in
                ('apartmentId', 'province', 'district', 'legalDong', 'jibun', 'cortarNo')}
    facts, ref = model.get('profile') or {}, model.get('planningReference') or {}
    identity_invalid = (str(model.get('apartmentId') or '') != identity['apartmentId']) or any(
        str((model.get('identity') or {}).get(key) or '') != identity[key]
        for key in ('province', 'district', 'legalDong', 'jibun'))
    shared_stale = (not source_confirmed and not model.get('sourceVerification')
                    and shared_data.status().get('status') in ('stale', 'unavailable'))
    source_issue='identity_unverified' if identity_invalid else 'loading' if model.get('status')=='loading' else 'stale' if shared_stale else None
    # A missing or mismatched building register does not invalidate independently
    # matched zoning. Keep the failure visible and omit only that source's facts.
    building_valid=(facts.get('scope')=='whole_registered_site' and facts.get('status') in ('ready','partial')
                    and model.get('status') not in ('stale','connection_error','identity_unverified','invalid_source','access_denied'))
    zoning_valid=(ref.get('zoneName') and ref.get('sourceUrl') and _date(ref.get('checkedAt'))
                  and 0 <= (day-_date(ref['checkedAt'])).days <= policy.MAX_AGE_DAYS
                  and model.get('planningSourceStatus') not in ('stale','connection_error','identity_unverified','invalid_source','access_denied')
                  and model.get('planningReferenceStatus')!='stale')
    facts=facts if building_valid else {}
    ref=ref if zoning_valid else {}
    approved=_date(entity.get('approvedAt'))
    age=day.year-approved.year if approved and approved<=day else None
    station={}  # Common building-condition rules do not use station inference.
    development=_development(entity,day) if not source_issue else {}
    source_rows = {row['scheme']: row for row in (model.get('reliefReview') or {}).get('rows', [])}
    rows, questions = [], []
    for key in SCHEMES:
        official = source_rows.get(key) or {}
        row = {'scheme': key, 'label': LABELS[key], 'status': 'insufficient',
               'reasonCode': 'evidence_missing', 'headline': '자료가 부족해 판단할 수 없어요',
               'reason': '', 'missingInputs': list(official.get('missingInputs') or []),
               'method': 'evidence_gate', 'scenario': None}
        if source_issue:
            row.update(status='source_unavailable', reasonCode=source_issue,
                       headline='최신 자료 연결이 필요해요', reason='최신 단지 자료를 확인한 뒤 AI 판단을 다시 계산해요.')
            if source_issue == 'identity_unverified':
                row.update(headline='단지와 자료의 주소 연결이 확인되지 않았어요',
                           reason='단지 식별값·법정동·지번이 맞는 자료를 연결한 뒤 AI 판단을 계산해요.')
        elif official.get('status') == 'applied':
            row.update(status='confirmed', reasonCode='official_decision', headline='공식 적용을 확인했어요', reason=official['reason'])
        elif official.get('status') == 'not_applicable':
            row.update(status='excluded', reasonCode='verified_exclusion', headline='현재 전체 범위는 요건에서 제외돼요', reason=official['reason'])
        elif (not 0 <= (day-RULES_REVIEWED_AT).days <= policy.MAX_AGE_DAYS or 'current_policy' in row['missingInputs']
              or (key not in ('reconstruction_300','remodeling') and entity.get('province') != '서울특별시')):
            row.update(headline='이 지역의 최신 기준 자료가 부족해요', reason='지역별 운영기준을 연결한 뒤 적용 경로를 검토할 수 있어요.', reasonCode='local_policy_missing')
        elif key=='remodeling' and age is None and development.get('status')!='confirmed':
            row.update(headline='리모델링 의견을 낼 연식 자료가 부족해요',reason='사용승인일이나 공식 추진 자료가 필요해요.',reasonCode='age_missing')
        elif key=='remodeling':
            row.update(status='pending',headline='AI가 리모델링 검토 의견을 계산하고 있어요',reasonCode='not_evaluated')
            questions.append(key)
        elif not ref.get('zoneName') or not ref.get('sourceUrl'):
            row.update(headline='용도지역 자료가 부족해 판단할 수 없어요', reason='단지 주소에 연결되는 공식 용도지역 자료가 필요해요.', missingInputs=['verified_zoning'], reasonCode='zoning_missing')
        else:
            row.update(status='pending', headline='AI가 적용 경로를 검토하고 있어요', reason='', reasonCode='not_evaluated')
            questions.append(key)
        rows.append(row)
    # Public, structured state only. Flat/home size and personal finances never enter.
    state = {'identity': identity,
             'facts': {k: facts.get(k) for k in ('scope', 'floorAreaRatio', 'buildingCoverageRatio', 'landAreaSqm', 'households', 'sourceUrl', 'fetchedAt')},
             'zoning': {k: ref.get(k) for k in ('kind', 'zoneName', 'zoneCoverageVerified', 'sourceUrl', 'checkedAt', 'districtPlanName')},
             'projectPlan': {k: (model.get('projectPlan') or {}).get(k) for k in ('status', 'projectType', 'stageLabel', 'beforeZone', 'afterZone', 'scope', 'sourceUrl', 'checkedAt')},
             'catalogueFacts':{'households':_num(entity.get('households')),'approvedAt':entity.get('approvedAt'),'buildingAge':age,
                               'yearsSinceApproval':day.year-approved.year-((day.month,day.day)<(approved.month,approved.day)) if approved and approved<=day else None,
                               'source':'identified_apartment_catalogue','wholeRegisterVerified':False},
             'station':station,'ownDevelopment':development,
             'sourceAvailability':{'building':model.get('status'),'buildingReason':model.get('reason'),
                                   'zoningVerified':bool(zoning_valid),'independentSources':True},
             'schemes': questions, 'rules': {key: POLICIES[key] for key in questions},
             'ruleCheckedAt': RULES_REVIEWED_AT.isoformat(),
             'unknowns': {row['scheme']: row['missingInputs'] for row in rows if row['scheme'] in questions}}
    token = hashlib.sha256(json.dumps([VERSION, typesafe_jev.RECONSTRUCTION_PATH_VERSION, config.TYPESAFE_MODEL, state], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    cp=renewal_comparison.prepare(state,day=day,source_issue=source_issue,model=model)
    return {'fingerprint': token, 'state': state, 'rows': rows, 'day': day,'comparison':cp,
            'remodeling':remodeling_conditions.prepare(entity,model,cp,day=day),
            'rating':renewal_rating.prepare(state,cp,day=day,source_issue=source_issue)}


@lru_cache(maxsize=30000)
def _read(path, stamp, token):
    if stamp is None:
        return None
    try:
        with sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=2) as db:
            row = db.execute('SELECT payload FROM reviews WHERE fingerprint = ?', (token,)).fetchone()
        return json.loads(row[0]) if row else None
    except (sqlite3.Error, ValueError, OSError):
        return None


def _cached(prepared):
    value = _read(str(DB_PATH), _stamp(DB_PATH), prepared['fingerprint'])
    if value:
        try:
            age = (prepared['day'] - dt.date.fromisoformat(value['checkedAt'][:10])).days
            if 0 <= age <= MAX_AGE_DAYS:
                return value
        except (ValueError, TypeError, KeyError):
            pass
    return None


@lru_cache(maxsize=4)
def _service_error(path, stamp):
    """Reuse the latest billing failure until an explicit successful retry."""
    if stamp is None:
        return None
    try:
        with sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=2) as db:
            row=db.execute("SELECT payload FROM reviews ORDER BY json_extract(payload, '$.checkedAt') DESC LIMIT 1").fetchone()
        value=json.loads(row[0]) if row else {}
        if value.get('error')=='http_402':
            return {**value,'reasonScope':'service_account'}
    except (sqlite3.Error, ValueError, OSError):
        pass
    return None


def _retryable(value):
    if not value:
        return True
    if not value.get('error'):
        return False
    try:
        return (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(value['checkedAt'])).total_seconds() >= 60
    except (ValueError, TypeError, KeyError):
        return True


def save_many(values):
    """Persist derived judgments atomically; never edit the shared source."""
    if not values:
        return
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH, timeout=10) as db:
        db.execute('CREATE TABLE IF NOT EXISTS reviews (fingerprint TEXT PRIMARY KEY, payload TEXT NOT NULL)')
        db.executemany('INSERT OR REPLACE INTO reviews VALUES (?, ?)', [
            (value['fingerprint'], json.dumps(value, ensure_ascii=False)) for value in values])


def _scenario(key, model):
    if key=='remodeling':
        return None
    current = _num((model.get('profile') or {}).get('floorAreaRatio'))
    if not current or (model.get('profile') or {}).get('scope') != 'whole_registered_site':
        return None
    target = 500 if key.startswith('station_') else 300
    return {'kind': 'hypothetical_only', 'currentFloorAreaRatio': current,
            'assumedFloorAreaRatio': target, 'differencePp': round(target - current, 2),
            'siteScopeVerified': False}


def _explain(key, choice, state):
    facts,zone,station=state['facts'],state['zoning'],state['station']
    catalogue=state['catalogueFacts']
    if choice=='insufficient':
        return ('역과의 거리·사업구역 등 핵심 자료가 부족해 이 특례의 적합성 의견을 정하지 못했어요.' if key.startswith('station_') else
                '확인한 연식만으로는 구조·증축 조건까지 판단하기 어려워 AI 의견의 근거가 부족해요.' if key=='remodeling' else
                '용도지역·적용 대상 등 핵심 근거가 부족해 이 경로의 검토 의견을 정하지 못했어요.')
    if key=='remodeling':
        age=catalogue.get('buildingAge')
        intro=f"목록상 {age}년차로" if age is not None else '확인한 추진 자료를 보면'
        if choice=='plausible':
            return f'{intro} 기존 건물을 고쳐 쓰는 리모델링도 검토할 만하다고 봐요. 구조 안전성·주민 동의와 사업비는 추가 확인이 필요해요.'
        if choice in ('limited','unlikely'):
            if choice=='limited' and (catalogue.get('yearsSinceApproval') or 0)>=20:
                return f'{intro} 연식은 리모델링을 검토할 범위에 들어요. 다만 AI는 현재 자료만으로 사업성을 좋게 보기는 어렵다고 판단했어요. 구조 안전성·증축 범위·주민 동의와 사업비가 판단을 바꿀 수 있어요.'
            return f'{intro} 현재 조건에서는 리모델링을 바로 추진할 근거가 약하다고 봐요. 실제 증축 범위와 구조 안전성은 따로 검토해야 해요.'
        return '연식·구조·공식 추진 자료가 부족해 리모델링 의견을 정하지 못했어요.'
    if key=='reconstruction_300':
        if choice=='plausible':
            return f"대표 지번이 {zone.get('zoneName')}이라 일반 재건축 완화를 검토할 근거가 있어요. 단지 전체 용도지역·높이 제한·공공기여와 심의 결과에 따라 달라져요."
        if choice in ('limited','unlikely'):
            if zone.get('zoneName')=='제3종일반주거지역':
                return '제3종일반주거지역이라 300% 완화를 검토할 경로는 있어요. 다만 AI는 현재 자료만으로 이 경로의 사업성을 좋게 보기는 어렵다고 판단했어요. 단지 전체 용도지역·높이 제한·공공기여와 사업비에 따라 달라져요.'
            return f"확인한 용도지역은 {zone.get('zoneName') or '미연결'}이에요. 현재 조건만으로 300%를 전제하기는 어렵고, 사업 요건과 용도지역 변경 가능성을 더 봐야 해요."
    if key=='small_reconstruction_300':
        count=facts.get('households') or catalogue.get('households')
        scale=f"{int(count):,}세대 규모를 보면" if count else '현재 규모 자료로 보면'
        return f'{scale} 소규모 방식의 적합성이 {"있어 보여요" if choice=="plausible" else "낮아 보여요" if choice=="unlikely" else "제한적이에요"}. 사업구역·노후도·공공기여 조건은 별도예요.'
    if key.startswith('station_'):
        proximity=(f"{station['name']}까지 직선 {station['distanceMeters']:,.0f}m예요. " if station else '역 거리 자료는 아직 연결되지 않았어요. ')
        area=facts.get('landAreaSqm')
        scale=f"현재 전체 대지는 {area:,.0f}㎡예요. " if area else ''
        conclusion=('역 접근성 등을 보면 특례 경로도 검토할 만하다고 봐요.' if choice=='plausible' else
                    '역 거리와 현재 규모를 보면 이 경로의 적합성은 낮다고 봐요.' if choice=='unlikely' else
                    '현재 전체 범위 그대로 적용하기에는 조건이 제한적이라고 봐요.')
        return proximity+scale+conclusion+' 승강장·사업구역 경계와 용도지역 변경·공공기여는 별도 검토가 필요해요.'
    return '판단에 필요한 핵심 자료가 부족해요.'


def _opinions(rows, model, state):
    by_key={row['scheme']:row for row in rows}
    general=by_key['reconstruction_300']
    candidates=[row for row in rows if row['scheme']!='remodeling']
    ranked=sorted(candidates,key=lambda row:{'confirmed':0,'possible':1,'tentative':2,'limited':3,'unlikely':4,'excluded':5}.get(row['status'],6))
    best=ranked[0]
    if any(row['status']=='pending' for row in candidates) and best['status']!='confirmed':
        best=next(row for row in candidates if row['status']=='pending')
    if general['status'] in ('possible','tentative'):
        best=general
    if best['status']=='excluded' and general['status']=='insufficient':
        best=general
    headline=best['headline']
    if best['status']=='pending':
        headline='AI가 재건축 검토 의견을 계산하고 있어요'
    if best['status'] in ('possible','tentative'):
        headline=f"{best['label']}를 우선 검토할 만해요"
        scenario=best.get('scenario')
        if scenario and scenario['differencePp']/scenario['assumedFloorAreaRatio']<=.1:
            headline=f"{scenario['assumedFloorAreaRatio']}% 완화를 검토해도 추가 건축 여력은 작아요"
    elif best['status']=='limited':
        headline=f"{best['label']}는 추가 조건을 갖춰야 검토할 수 있어요"
        if best['scheme']=='reconstruction_300' and state['zoning'].get('zoneName')=='제3종일반주거지역':
            headline='300% 완화는 단지의 건축 조건을 함께 검토할 경로예요'
    elif best['status'] in ('unlikely','excluded'):
        headline=f"{best['label']}는 현재 단지 규모에 맞기 어려워요"
    reconstruction={'type':'reconstruction','label':'재건축','status':best['status'],'scheme':best['scheme'],
                    'headline':headline,'reason':best['reason'],'method':best['method'],
                    'officialStatus':'confirmed' if any(row['status']=='confirmed' for row in candidates) else 'unverified'}
    actual=model.get('feasibility') or {}
    if actual.get('status') in ('assessed','conditional'):
        reconstruction.update(headline=actual['headline'],reason=actual['reason'],
                              method='official' if actual['status']=='assessed' else 'official_reference',
                              officialStatus='confirmed' if actual['status']=='assessed' else 'unverified')
    remodel=by_key['remodeling']
    remodeling={'type':'remodeling','label':'리모델링','status':remodel['status'],'scheme':'remodeling',
                'headline':remodel['headline'],'reason':remodel['reason'],'method':remodel['method'],
                'officialStatus':'unverified','sourceUrl':REMODELING_SOURCE}
    own=state['ownDevelopment']
    rating=own.get('rating') or {}
    if own.get('status')=='confirmed' and rating.get('projectType')=='reconstruction':
        reconstruction.update(officialStatus='confirmed',headline=f"공식 {rating.get('stageLabel') or '추진 단계'}에서 재건축이 진행되고 있어요",
                              reason='이 단지의 공식 사업 자료로 현재 추진 단계를 확인했어요. 완화 용적률의 승인 여부와 사업비는 별도로 검토해요.',method='official')
    if own.get('status')=='confirmed' and rating.get('projectType')=='remodeling':
        event=next((p for p in own.get('projects',[]) if p.get('stageEventLabel')),None)
        remodeling.update(officialStatus='confirmed',headline=f"공식 {rating.get('stageLabel') or '추진 단계'}에서 리모델링이 진행되고 있어요",
                          reason=(f"{event['stageEventLabel']} 공고로 리모델링 조합의 활동을 확인했어요. " if event else '이 단지의 공식 사업 자료로 현재 추진 단계를 확인했어요. ')
                          +'확인한 단계와 남은 사업 허가·공사 절차를 구분해서 봐요.',method='official',sourceUrl=rating.get('sourceUrl') or REMODELING_SOURCE)
    return [reconstruction,remodeling]


def review(entity, model, *, day=None, source_confirmed=False):
    """Evaluate observed conditions locally; the legacy envelope stays compatible."""
    return renewal_evidence.review(entity, model, prepare(entity, model, day=day, source_confirmed=source_confirmed))


def evaluate_many(pairs, *, day=None, only_remodeling=False):
    """Recalculate common rules without inference, credentials or paid caches."""
    for entity,model in pairs:
        model['aiReview']=review(entity,model,day=day)
    return {'status':'ok','requests':0,'paidCalls':0,'evaluated':len(pairs),
            'successful':len(pairs),'failed':0,'usage':{},'calculationVersion':renewal_rules.VERSION}


def request(entity, model):
    """No background inference is required for a synchronous rules calculation."""
    return False

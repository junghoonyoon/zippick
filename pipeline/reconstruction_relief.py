"""Check actual relief evidence; a legal maximum or station distance is not a grant.

Only current, exact-site official decisions can supply a scoring ceiling.
Negative screening describes the existing whole site and the named programme,
never every future redevelopment scenario. No network or source writes here.
"""
import datetime as dt
import math
import re
from urllib.parse import urlsplit

VERSION = 'reconstruction-relief-v1'
REVIEWED_AT = dt.date(2026, 11, 15)
MAX_AGE_DAYS = 180
SOURCES = {
    'reconstruction_300': ('일반 재건축 300% 완화', 'https://law.go.kr/lsLinkCommonInfo.do?lsJoLnkSeq=1022079913'),
    'small_reconstruction_300': ('소규모재건축 300% 완화', 'https://news.seoul.go.kr/citybuild/archives/521863'),
    'station_longlease_500': ('역세권 장기전세 500% 특례', 'https://news.seoul.go.kr/citybuild/archives/1673'),
    'station_activation_500': ('역세권 활성화 500% 특례', 'https://news.seoul.go.kr/citybuild/archives/521155'),
}


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        n = float(str(value).replace(',', ''))
        return n if math.isfinite(n) and n > 0 else None
    except (TypeError, ValueError):
        return None


def _date(value):
    try:
        return dt.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _official(value):
    try:
        url = urlsplit(value or '')
        return url.scheme == 'https' and not url.username and not url.password and (url.hostname or '').endswith('.go.kr')
    except ValueError:
        return False


def _decision(entity, model, context, key, day):
    if not isinstance(context, dict) or not isinstance(context.get('reliefApplications', {}), dict):
        return None
    identity = (context or {}).get('identity') or {}
    proof = (context.get('reliefApplications') or {}).get(key) or {}
    if not isinstance(identity, dict) or not isinstance(proof, dict):
        return None
    fields = ('apartmentId', 'province', 'district', 'legalDong', 'jibun', 'cortarNo')
    checked, decided = _date(proof.get('checkedAt')), _date(proof.get('decisionDate'))
    current = (model.get('profile') or {}).get('landAreaSqm')
    if not (all(entity.get(k) and str(identity.get(k)) == str(entity[k]) for k in fields)
            and not (context or {}).get('lastError') and proof.get('scheme') == key
            and proof.get('status') in ('applied', 'not_applicable')
            and proof.get('siteScopeVerified') is True and _number(current)
            and _number(proof.get('landAreaSqm')) == _number(current)
            and proof.get('decisionNumber') and proof.get('legalBasis')
            and proof.get('conditionsVerified') is True and proof.get('reason')
            and _official(proof.get('sourceUrl')) and checked and decided
            and decided <= checked <= day and (day - checked).days <= MAX_AGE_DAYS
            and proof.get('inForce') is True and not proof.get('lastError')):
        return None
    expiry = _date(proof.get('expiresAt')) if proof.get('expiresAt') else None
    if proof.get('expiresAt') and (not expiry or day > expiry):
        return None
    far = _number(proof.get('floorAreaRatio'))
    if proof['status'] == 'applied' and (not far or far > 1500):
        return None
    return {k: proof.get(k) for k in ('scheme', 'status', 'floorAreaRatio', 'landAreaSqm',
            'decisionNumber', 'decisionDate', 'legalBasis', 'reason', 'sourceUrl', 'checkedAt')}


def review(entity, model, context=None, *, day=None):
    day = day or dt.date.today()
    facts = model.get('profile') or {}
    current_source = model.get('status') not in ('stale', 'connection_error', 'invalid_source', 'identity_unverified', 'access_denied', 'loading')
    policy_current = 0 <= (day - REVIEWED_AT).days <= MAX_AGE_DAYS
    land = _number(facts.get('landAreaSqm')) if current_source and facts.get('scope') == 'whole_registered_site' else None
    households = _number(facts.get('households')) if land else None
    rows = []
    for key, (label, source) in SOURCES.items():
        row = {'scheme': key, 'label': label, 'status': 'unverified',
               'reason': '단지 전체에 적용되는 공식 심의·결정과 적용 조건을 확인하지 못했어요.',
               'ruleSourceUrl': source, 'ruleCheckedAt': REVIEWED_AT.isoformat(),
               'scope': 'existing_whole_site', 'decision': None,
               'missingInputs': ['official_site_decision']}
        if not policy_current:
            row.update(reason='최신 완화·특례 기준을 다시 확인해야 해요.', missingInputs=['current_policy'])
        elif not current_source:
            row.update(reason='최신 단지 원본을 확인하지 못해 특례 적용 여부를 판단하지 않았어요.',
                       missingInputs=['current_site_facts', 'official_site_decision'])
        elif entity.get('province') != '서울특별시' and key != 'reconstruction_300':
            row.update(reason='이 지역의 완화 운영기준과 단지별 적용 결정을 아직 연결하지 못했어요.',
                       missingInputs=['local_policy', 'official_site_decision'])
        else:
            proof = (_decision(entity, model, context, key, day)
                     if model.get('planningSourceStatus') not in ('stale', 'connection_error', 'identity_unverified', 'access_denied', 'invalid_source') else None)
            if proof:
                row.update(status=proof['status'], reason=proof['reason'], decision=proof, missingInputs=[])
            elif key == 'small_reconstruction_300' and ((land and land >= 10000) or (households and households >= 200)):
                row.update(status='not_applicable', reason='현재 단지 전체 규모는 소규모재건축의 1만㎡ 미만·200세대 미만 요건을 넘어요. 일반 재건축은 별도예요.', missingInputs=[])
            elif key == 'station_longlease_500' and land and land > 30000:
                row.update(status='not_applicable', reason='현재 단지 전체 대지는 역세권 장기전세 사업의 최대 3만㎡ 요건을 넘어요. 다른 사업 방식은 별도예요.', missingInputs=[])
            elif key.startswith('station_'):
                row.update(reason='역과의 거리만으로 적용할 수 없어요. 사업구역·용도지역 변경·공공기여와 공식 결정을 확인하지 못했어요.',
                           missingInputs=['platform_and_site_boundary', 'zoning_decision', 'public_contribution', 'official_site_decision'])
        rows.append(row)
    applied = [row['decision'] for row in rows if row['status'] == 'applied']
    selected, conflict = None, False
    if applied:
        latest = max(proof['decisionDate'] for proof in applied)
        current = [proof for proof in applied if proof['decisionDate'] == latest]
        conflict = len({_number(proof['floorAreaRatio']) for proof in current}) != 1
        if not conflict:
            selected = current[0]
    return {'version': VERSION, 'rows': rows, 'selectedDecision': selected,
            'status': 'conflict' if conflict else 'applied' if selected else 'unverified',
            'limitation': '현재 단지 전체 범위의 검토예요. 분할·구역 변경이나 앞으로의 심의 결과를 예측하지 않아요.'}

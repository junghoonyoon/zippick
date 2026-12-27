"""Dated complex-level observations. Never modify official or statutory inputs."""
import csv
import json
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote, urlsplit

from redevelopment_planning import date, identity as model_identity, official_url
from renewal_regulatory_assessment import fresh, number, stamp

FILE = Path(__file__).resolve().parents[1] / 'data' / 'private_ratio_references.json'
WEB_FAR_FILE = FILE.with_name('web_far_references.csv')
IDENTITY_FIELDS = ('apartmentId', 'province', 'district', 'legalDong', 'jibun', 'name', 'households')
PROVIDERS = {
    'KB부동산': r'https://(?:www\.)?kbland\.kr/(?:se/)?c/\d+/?',
    '호갱노노': r'https://hogangnono\.com/apt/[A-Za-z0-9]+(?:/0)?/?',
    '부동산지인': r'https://(?:(?:docs|m)\.)?aptgin\.com/home/popup/pp_danji/apt/[A-Za-z0-9]+/?',
}


def provider(url):
    return next((name for name, pattern in PROVIDERS.items()
                 if isinstance(url, str) and re.fullmatch(pattern, url)), None)


def revision():
    return stamp(Path(__file__)), stamp(FILE), stamp(WEB_FAR_FILE)


def identity(entity):
    return tuple(str(entity.get(k) or '').strip() for k in IDENTITY_FIELDS)


@lru_cache(maxsize=2)
def _records(version):
    try:
        return {tuple(row['key']): row for row in json.loads(FILE.read_text())}
    except (OSError, ValueError, TypeError, KeyError):
        return {}


def web_far_provider(url):
    original = provider(url)
    if original:
        return original
    try:
        source = urlsplit(url or '')
    except ValueError:
        return None
    if source.scheme != 'https' or source.username or source.password or source.netloc != source.hostname:
        return None
    known = {
        'www.naezipscan.com': ('내집스캔', '/map/building/'),
        'land.wardenstone.com': ('WardenStone', '/단지/'),
        'www.danjizipsa.kr': ('단지집사', '/complex/'),
        'disco.re': ('디스코', '/l/'),
        'safehomes.kr': ('세이프홈즈', '/risk-map/'),
        'apart-pick.com': ('아파트픽', '/apt/'),
        'apt.zaritalk.com': ('자리톡', '/complex/'),
        'map.r114.co.kr': ('부동산114', '/prop/'),
        'm.r114.com': ('부동산114', '/'),
    }
    match = known.get(source.hostname)
    if match:
        path = unquote(source.path)
        if path.startswith(match[1]) and path != match[1]:
            return match[0]
    return None


@lru_cache(maxsize=2)
def _web_far_records(path, revision):
    if not revision:
        return {}
    try:
        with path.open(encoding='utf-8-sig', newline='') as source:
            rows = list(csv.DictReader(source))
        result = {identity(row): row for row in rows}
        return result if len(result) == len(rows) else {}
    except (OSError, UnicodeError, csv.Error):
        return {}


def saved_web_far(entity, model, day):
    key = identity(entity)
    if (entity.get('aggregate') or entity.get('sectionIdentity') or not all(key[1:])
            or model_identity(model.get('identity') or {}) != model_identity(entity)):
        return None
    row = _web_far_records(WEB_FAR_FILE, stamp(WEB_FAR_FILE)).get(key) or {}
    try:
        value = number(float(row.get('floorAreaRatio') or ''))
    except ValueError:
        return None
    checked = date(row.get('checkedAt'))
    url = row.get('sourceUrl')
    label = web_far_provider(url)
    if not (value and 10 <= value <= 1800 and checked and checked <= day and label):
        return None
    return {'value': value, 'kind': 'reference', 'scope': 'saved_web_complex', 'affectsScore': False,
            'sourceLabel': label, 'sourceUrl': url, 'sourceUrls': [url], 'asOf': checked.isoformat(),
            'scopeNote': '주소와 세대수가 일치하는 단지의 공개 참고값이에요.'}


def corroborated(data, entity):
    """Matched lot, household count and two distinct providers for a reference scenario."""
    urls = data.get('sourceUrls') or []
    return (data.get('kind') == 'reference' and bool(urls) and provider(urls[0]) == '호갱노노'
            and len({provider(url) for url in urls if provider(url)}) >= 2
            and bool(entity.get('jibun')) and data.get('matchedLot') == entity['jibun']
            and bool(entity.get('households')) and data.get('matchedHouseholds') == entity['households'])


def reviewed_hogang(data, entity):
    """A manually matched detail page keyed to the exact catalogue entity."""
    return (data.get('browserReviewed') is True and data.get('kind') == 'reference'
            and provider((data.get('sourceUrls') or [''])[0]) == '호갱노노'
            and number(data.get('matchedHouseholds')) == number(entity.get('households'))
            and bool(number(entity.get('households')))
            and (bool(entity.get('apartmentId')) or (
                re.fullmatch(r'(?:산)?[0-9]+(?:-[0-9]+)?', str(data.get('publishedLot') or ''))
                and data['publishedLot'] == entity.get('jibun'))))


def reference(entity, model, day, field, fact):
    if (entity.get('aggregate') or entity.get('sectionIdentity')
            or model.get('status') not in ('ready', 'partial', 'basis_missing', 'not_collected',
                                           'no_records', 'reference_partial', 'identity_unverified')):
        return None
    row = _records(stamp(FILE)).get(identity(entity)) or {}
    data = row.get(field) or {}
    value = number(data.get('value'))
    if not value or not fresh(data.get('asOf'), day) or field not in ('far', 'coverage'):
        return None
    if not (10 <= value <= 1800 if field == 'far' else 0 < value <= 100):
        return None
    urls = data.get('sourceUrls') or []
    if not urls:
        return None
    if data.get('kind') == 'planned' and not data.get('privatePlan'):
        far = fact.get('displayEvidence') or {}
        if (field != 'coverage' or far.get('kind') != 'planned' or not number(far.get('value'))
                or not number(data.get('plannedFar')) or abs(data['plannedFar'] - far['value']) > .02
                or not all(official_url(u) for u in urls)):
            return None
        label = '인허가·사업계획'
    else:
        labels = {provider(u) for u in urls}
        if None in labels or data.get('kind') != ('planned' if data.get('privatePlan') else 'reference'):
            return None
        if not entity.get('apartmentId') and not (all(identity(entity)[1:6]) and
                (len(labels) >= 2 or reviewed_hogang(data, entity)
                 or (data.get('privatePlan') and entity.get('households')))):
            return None
        if data.get('privatePlan') and field == 'coverage' and (fact.get('displayEvidence') or {}).get('kind') != 'planned':
            return None
        if fact.get('reason') in ('register_conflict', 'official_sources_disagree'):
            exact_review = reviewed_hogang(data, entity) and data.get('matchedLot') == entity.get('jibun')
            if len(labels) < 2 and not exact_review:
                return None
            note = ('공식 자료에 차이가 있어 일치하는 민간 수치를 참고 평가에만 사용해요.'
                    if corroborated(data, entity) else '같은 단지의 공개 참고값이에요. 공식 자료 간 수치 차이는 검토가 필요해요.')
            data = dict(data, scopeNote=note)
        label = provider(urls[0])
    return dict(data, sourceLabel=label, sourceUrl=urls[0], affectsScore=False)

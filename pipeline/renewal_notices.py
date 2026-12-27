"""Read the primary's verified renewal notice links, without doing network I/O."""
import datetime as dt
import json
import logging
import re
from functools import lru_cache
from pathlib import Path

import apartment_identity
import shared_data

FILE = 'renewal_notices.json'
RUN = 'renewal_notices_run.json'
GOYANG = 'https://eminwon.goyang.go.kr/emwp/gov/mogaha/ntis/web/ofr/action/OfrAction.do'
GOYANG_DETAIL = (GOYANG + '?context=NTIS&homepage_pbs_yn=Y&jndinm=OfrNotAncmtEJB'
                 '&method=selectOfrNotAncmt&methodnm=selectOfrNotAncmtRegst&subCheck=Y&not_ancmt_mgt_no=')
INCHEON = 'https://www.incheon.go.kr/IC010307'
INCHEON_DETAIL = INCHEON + '/view?gosigbn=N&sno='
URL = re.compile(r'(?:https://www\.(?:eum\.go\.kr/web/gs/gv/gvGosiDet\.jsp\?seq=|seongnam\.go\.kr/pm010301/)'
                 + '|' + re.escape(GOYANG_DETAIL) + '|' + re.escape(INCHEON_DETAIL) + r')\d+')
KINDS = {'designation', 'trustee', 'pilot', 'change', 'withdrawal', 'notice'}


def publication_key(row):
    def normalize(value):
        return re.sub(r'\s+', '', value).casefold()
    number = row['number']
    if 'seongnam.go.kr/' in row['url'] and re.fullmatch(r'\d{4}-\d+', number):
        number = '경기도 성남시 고시 제' + number + '호'
    # The same municipal gazette can have different punctuation on 토지이음.
    number = re.sub(r'^경기도\s*', '', number)
    return normalize(number), row['date'], normalize(row['title'])


def validate(data):
    if (data.get('status') not in ('ready', 'stale') or data.get('version') != 1 or not isinstance(data.get('records'), dict) or not data['records']
            or not isinstance(data.get('members'), dict)):
        raise ValueError('invalid notice snapshot')
    dt.datetime.fromisoformat(data['publishedAt'])
    linked = set()
    for url, row in data['records'].items():
        if (not URL.fullmatch(url) or row['url'] != url or row['kind'] not in KINDS
                or not row['title'].strip() or not row['number'].strip()
                or not isinstance(row['matches'], dict)
                or row['state'] not in ('linked', 'unresolved', 'pending')
                or bool(row['matches']) != (row['state'] == 'linked')):
            raise ValueError('invalid renewal notice')
        dt.date.fromisoformat(row['date'])
        for key, method in row['matches'].items():
            if method not in ('zone', 'parcel', 'block'):
                raise ValueError('invalid notice match')
            linked.add(key)
    if linked != data['members'].keys():
        raise ValueError('incomplete notice membership')
    for key, row in data['members'].items():
        if (not key.isdecimal() or not all(row[k] for k in
                ('province', 'district', 'legalDong', 'jibun', 'name', 'address')) or row['apartmentId'] != key):
            raise ValueError('invalid notice identity')


def revision():
    path = shared_data.cache_path(FILE)
    try:
        stat = path.stat()
        return str(path), stat.st_mtime_ns, stat.st_size
    except FileNotFoundError:
        return str(path), 0, 0


@lru_cache(maxsize=2)
def read(stamp):
    if not stamp[1]:
        return {'status': 'not_collected', 'members': {}, 'byId': {}}
    try:
        data = json.loads(Path(stamp[0]).read_text(encoding='utf-8'))
        validate(data)
        index = {}
        seen = set()
        for row in sorted(data['records'].values(), key=lambda x: (x['date'], x['url'])):
            for key, method in row['matches'].items():
                token = (key, publication_key(row))
                if token in seen:
                    continue
                seen.add(token)
                event = {k: row[k] for k in ('date', 'kind', 'number', 'title', 'url')}
                index.setdefault(key, []).append(dict(event, method=method))
        by_district = {}
        for key, events in index.items():
            if len(key) >= 5:
                for event in events:
                    if event['method'] in ('parcel', 'block'):
                        by_district.setdefault(key[:5], {})[event['url']] = event
        return dict(status=data['status'], members=data['members'], byId=index, byDistrict=by_district,
                    publishedAt=data['publishedAt'], total=len(data['records']))
    except (ValueError, TypeError, OSError, KeyError, AttributeError):
        logging.exception('Invalid renewal notice snapshot')
        return {'status': 'error', 'members': {}, 'byId': {}}


def for_boundary(zone, day):
    """Use a matched notice as a nearby project's source link."""
    if not zone.get('businessNameConfirmed'):
        return {}
    district = str(zone.get('districtCode') or '')
    if not re.fullmatch(r'\d{5}', district):
        return {}
    normalize = lambda text: re.sub(r'\s+', '', str(text or ''))
    name = normalize(zone.get('sourceName') or zone.get('name'))
    if len(name) < 4:
        return {}
    pattern = re.compile(r'(?:^|[,·(「])' + re.escape(name) +
                         r'(?=아파트|재건축|재개발|정비|주택|사업|고시|[,·)]|$)')
    data = read(revision())
    hits = [event for event in data.get('byDistrict', {}).get(district, {}).values()
            if event['date'] <= day.isoformat() and pattern.search(normalize(event['title']))]
    if not hits:
        return {}
    event = max(hits, key=lambda row: (row['date'], row['url']))
    return {'officialDetailUrl': event['url'], 'officialDetailTitle': event['title'],
            'officialDetailBasis': 'matched_renewal_notice',
            'officialDetailSourceUrl': event['url'], 'officialDetailSourceDate': event['date'],
            'officialDetailCheckedAt': data['publishedAt'][:10]}


def status():
    data = read(revision())
    result = {k: data[k] for k in ('status', 'publishedAt', 'total') if k in data}
    result.update(complexes=len(data['members']), mode=shared_data.mode())
    if not shared_data.read_only():
        from persistent_json_store import read_json_object
        run = read_json_object(shared_data.cache_path(RUN))
        if run:
            result['lastRun'] = run
            if run.get('failed'):
                result['status'] = 'stale' if data['members'] else 'error'
    return result


def enrich(entity, day, zone, *, data=None):
    if entity.get('aggregate') or entity.get('sectionIdentity'):
        return zone
    if data is None:
        data = read(revision())
    key = str(entity.get('apartmentId'))
    member = data['members'].get(key)
    if (not member or any(member[k] != entity.get(k) for k in ('province', 'district', 'legalDong'))
            or member['jibun'] != apartment_identity.entity_parcel(entity)):
        return zone
    events = [e for e in data['byId'][key] if e['date'] <= day.isoformat()]
    if not events:
        return zone
    result = dict(zone or {'kind': 'notice', 'name': member['name']})
    for kind in ('designation', 'trustee', 'pilot', 'review', 'hearing'):
        decision = result.get(kind)
        if isinstance(decision, dict) and decision['date'] > day.isoformat():
            result.pop(kind)
    last = max((result[k]['date'] for k in ('designation', 'trustee', 'pilot', 'review', 'hearing')
                if isinstance(result.get(k), dict)), default='')
    # A city-wide plan revision must not hide a more specific project notice.
    for event in events:
        if event['url'] == (result.get('plan') or {}).get('url'):
            continue
        kind = event['kind']
        # Only a matched, reviewed block can change a special-zone milestone.
        if (event['method'] == 'zone' and zone
                and kind in ('pilot', 'designation', 'trustee')
                and event['date'] > (result.get(kind) or {}).get('date', '')):
            result[kind] = event
            result['checkedAt'] = data['publishedAt'][:10]
        if not zone and kind == 'designation' and event['method'] in ('parcel', 'block'):
            result.update(kind='regional', designation=event, checkedAt=data['publishedAt'][:10])
            if '재건축' in event['title'] and not re.search('재개발|리모델링', event['title']):
                result['projectType'] = 'reconstruction'
        exact_special = (not zone and result['kind'] == 'regional' and '특별정비' in event['title']
                         and event['method'] in ('parcel', 'block'))
        if kind == 'withdrawal' and (event['method'] == 'zone' or exact_special) and event['date'] >= last:
            result.pop('designation', None)
            result.pop('trustee', None)
            result['withdrawal'] = event
        if kind == 'designation' and (event['method'] == 'zone' or exact_special) and (
                event['date'] > (result.get('withdrawal') or {}).get('date', '')):
            result.pop('withdrawal', None)
        if event['date'] >= last:
            current = result.get('latestNotice')
            if not current or current['date'] < event['date'] or current['kind'] != 'withdrawal':
                result['latestNotice'] = event
    if not zone and not result.get('latestNotice'):
        return None
    if data['status'] == 'stale':
        result['noticeStale'] = True
    return result

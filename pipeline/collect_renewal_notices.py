"""Poll national EUM notices and the Seongnam register on the shared primary."""
from collections import defaultdict
import csv
import datetime as dt
import hashlib
import html
import json
import logging
import re
import threading
import subprocess
import time
from pathlib import Path

import collect_bundang_zones as city
import collect_regional_zones as regional
import municipal_renewal_notices as municipal
import persistent_json_store as store
import redevelopment_notice_batch as eum
import renewal_notices as feed
import renewal_notice_documents as documents
import shared_data

KST = dt.timezone(dt.timedelta(hours=9))
LOG = logging.getLogger(__name__)
NATIONAL = 'https://www.eum.go.kr/web/gs/gv/gvGosiList.jsp?listSize=100'
TOPIC = re.compile('선도지구|특별정비|노후계획도시|특별계획구역|정비구역|재건축|재개발|가로주택|주택정비|아파트.*사업시행자지정|도시정비사업|정비촉진지구')
INTERVAL = dt.timedelta(hours=6)
RETRY = dt.timedelta(minutes=30)
MAX_DETAILS = 40


def _now():
    return dt.datetime.now(KST)


def _compact(text):
    return re.sub(r'\s+', '', text).upper().replace('－', '-').replace('–', '-')


def pages(fetch, url, cutoff=None):
    seen = set()
    for page in range(1, 201):
        body = fetch(url + '&pageNo=' + str(page)).decode('cp949', 'replace')
        rows = list(eum.page_rows(body))
        if (not rows or len(rows) != body.count('<tr class="center">')
                or not {row['url'] for row in rows} - seen):
            raise ValueError('EUM list incomplete or repeated')
        for row in rows:
            day = dt.date.fromisoformat(row['date'])
            if not row['title'] or not row['number'] or '\ufffd' in row['title'] + row['number']:
                raise ValueError('invalid notice title or agency')
            if row['url'] not in seen and (not cutoff or day >= cutoff):
                yield row
            seen.add(row['url'])
        if len(rows) < 100 or (cutoff and max(r['date'] for r in rows) < cutoff.isoformat()):
            return
    raise ValueError('national notice pagination limit exceeded')


def classify(title):
    text = _compact(title)
    if re.search('공람|공청회|열람|예정공고|지정안|지정\\(안\\)|신청|제안|후보|의견청취|추진계획', text):
        return 'notice'
    if re.search('해제|취소|철회|폐지|실효|무효', text):
        return 'withdrawal'
    if re.search('변경|정정|경정|정비구역조정', text.replace('기본계획변경,특별정비계획결정', '특별정비계획결정')):
        return 'change'
    if '사업시행자지정' in text and '예비사업시행자' not in text:
        return 'trustee'
    if ('특별정비' in text and re.search(r'정비구역(?:\(선도지구\)|[·ㆍ,및]*선도지구)?지정', text)
            and ('결정' in text or '특별정비구역지정' in text)):
        return 'designation'
    if re.search('선도지구(?:지정|선정)', text):
        return 'pilot'
    return 'notice'


def _authority(province, district):
    if province.endswith('도'):
        # Registry has compound districts like 성남분당구 and 안양동안구.
        prefix = re.sub(r'(?:분당|중원|수정|동안|만안|원미|소사|오정|일산동|일산서|덕양|영통|장안|권선|팔달|상록|단원|기흥|처인|수지|흥덕|청원|상당|서원|덕진|완산|동남|서북|의창|성산|마산합포|마산회원|진해|남|북)구$', '', district)
        return province + (prefix + '시' if prefix != district else district)
    return province


def _agency(event):
    if event['url'].startswith(city.NOTICES + '/'):
        return '경기도성남시'
    agency = _compact(re.split(r'고시|공고', event['number'])[0])
    if event['url'].startswith(feed.GOYANG_DETAIL) and agency == '고양시':
        return '경기도고양시'
    return agency


def _agency_matches(event, province, district):
    issuer = _agency(event)
    return issuer in {_authority(province, district), province + district}


def _regional_title(name, text):
    city_name, label = name.split(' ', 1)
    if city_name == '중동':
        return bool(re.search(re.escape(label) + r'(?![A-Z0-9])', text))
    if city_name == '일산' and not label.endswith('구역'):
        normalized = re.sub(r'[,ㆍ․・]', '·', text)
        return _compact(label) in normalized
    code = label.split()[-1].removesuffix('구역')
    prefix = label.split()[0] if ' ' in label else ''
    aliases = prefix.split('·') if prefix else []
    if city_name == '일산':
        aliases = [part.removesuffix('마을') for part in aliases]
    if aliases and not any(part in text for part in aliases):
        return False
    # A-1 cannot capture A-11, and 1구역 cannot capture 11구역 or S1구역.
    identifier = re.escape(code)
    if city_name == '인천' and re.fullmatch('[A-Z][0-9]+', code):
        identifier = code[0] + '-?' + code[1:]
    return bool(re.search(r'(?<![A-Z0-9-])' + identifier + r'(?:구역|\))', text))


def known_zones(event, regional_data, bundang):
    title = _compact(event['title'])
    if not re.search('노후계획도시|특별정비|선도지구', title):
        return {}
    found = set()
    if _agency(event) == '경기도성남시':
        if event['url'] == bundang['pilot']['url']:
            return {key: 'zone' for key, row in bundang['members'].items()
                    if bundang['zones'][row['zone']].get('pilot')}
        if event['url'] == bundang['plan']['url']:
            return dict.fromkeys(bundang['members'], 'zone')
    if _agency(event) == '경기도성남시' and '분당' in title:
        for code, label in re.findall(r'(?<![A-Z0-9-])(S?\d+)구역(?:\(([^)]+)\))?', title):
            block = bundang['zones'].get(code)
            if block and (not label or _compact(block['name']) == label):
                found.add(code)
        return {key: 'zone' for key, member in bundang['members'].items() if member['zone'] in found}
    for key, member in regional_data['members'].items():
        province, district = member['address'].split()[:2]
        if _agency_matches(event, province, district) and _regional_title(member['name'], title):
            found.add(key)
    return dict.fromkeys(found, 'zone')


def _details(fetch, event):
    if event['url'].startswith(feed.GOYANG_DETAIL):
        _, text = municipal.goyang_detail(fetch, event['url'], event['number'], event['date'])
        return text, []
    if event['url'].startswith(feed.INCHEON_DETAIL):
        _, text = municipal.incheon_detail(fetch, event['url'], event['number'])
        return text, []
    body = fetch(event['url']).decode('cp949', 'replace')
    if _compact(event['number']) not in _compact(html.unescape(body)):
        raise ValueError('unexpected notice detail')
    content = re.search(r'<p class="title"[^>]*>.*?</p>(.*?)<p class="content mt20 con_date"', body, re.S)
    if not content:
        content = re.search(r'<p class="content"[^>]*>(.*?)</p>', body, re.S)
    text = ' '.join(html.unescape(re.sub('<[^>]*>', '', content[1])).split()) if content else ''
    files = documents.attachments(body)
    if not text and not files:
        raise ValueError('missing notice text')
    return text, files


def excluded(event):
    title = _compact(event['title'])
    return (bool(re.search('항만재개발|투자선도지구', title))
            or ('도시계획시설' in title and not re.search('재건축|주택재개발|정비계획.*지정', title)))


def _registry(required, texts):
    # Scan the national registry once per batch. Keep only relevant parcels.
    members, lots = {}, defaultdict(list)
    wanted = set()
    for text in texts:
        wanted.update(_lots(text))
    with city.MASTER.open(encoding='utf-8-sig') as stream:
        for row in csv.DictReader(stream):
            key = row['단지고유번호']
            addr = row['주소'].split()
            if len(addr) < 3:
                continue
            province, lot = addr[0], addr[-1]
            district = addr[1] if len(addr) > 3 else province
            dong = ' '.join(addr[2:-1]) if len(addr) > 3 else addr[1]
            match = (addr[-2], lot)
            if key not in required and (row['단지종류'] != '1' or match not in wanted):
                continue
            names = [row[k] for k in ('단지명_공시가격', '단지명_건축물대장', '단지명_도로명주소') if row[k]]
            if not names or not key.isdecimal() or not row['필지고유번호'].startswith(key[:5]):
                continue
            members[key] = dict(apartmentId=key, province=province, district=district, legalDong=dong,
                                jibun=lot, name=names[0], address=row['주소'], households=int(row['세대수'] or 0),
                                approvedAt=row['사용승인일'], aliases=sorted(set(names)),
                                pnu=row['필지고유번호'])
            if match in wanted:
                lots[match].append((key, names))
    return members, lots


LOT = re.compile(r'(?<![가-힣0-9])([가-힣0-9]+(?:동|가|리))\s+(산?\d+(?:-\d+)?)(?=번지|\s|[,.)]|$)')


def _lots(text):
    return {match.groups() for match in LOT.finditer(text)}


def _apartment_name(text):
    return re.sub(r'아파트|신시가지|(?<=\d)(?:차|단지)', '', _compact(text))


def _name_matches(alias, title, local, dong):
    name = _apartment_name(alias)
    if len(name) < 2 or name in {'주공', '시영', '현대', '삼성', '대우'}:
        return False
    place = re.escape(dong.removesuffix('동'))
    prefix = r'(?:^|[·,(「]|' + place + r'(?:동)?)'
    raw = _compact(alias).removesuffix('아파트')
    if re.search(prefix + re.escape(raw) + r'(?=아파트|재건축|재개발|정비|주택|[·,)]|$)', title):
        return True
    # Alias normalization is only permitted with the project name next to
    # the same parcel in the official body or its attachment.
    return bool(re.search(prefix + re.escape(name) + r'(?=[·,()번지]|재건축|재개발|소규모|$)',
                          _apartment_name(local)))


def parcel_matches(event, text, members, lots, boundaries=None):
    # "OO동 10번지 일원" is only a representative point. Require a matching
    # complex name in the project title as well as jurisdiction and exact lot.
    title = _compact(event['title'])
    result = {}
    for occurrence in LOT.finditer(text):
        lot = occurrence.groups()
        local = text[max(0, occurrence.start()-100):occurrence.end()+40]
        candidates = set()
        for key, aliases in lots.get(lot, []):
            row = members[key]
            district, province = row['district'], row['province']
            if not _agency_matches(event, province, district):
                continue
            if not province.endswith('도') and _agency(event) == province and district != province and district not in text:
                continue
            if ' ' in row['legalDong'] and row['legalDong'] not in text:
                continue
            if (any(_name_matches(alias, title, local, lot[0]) for alias in aliases)
                    or _boundary_support(title, (boundaries or {}).get(key, ()))):
                candidates.add(key)
        if len(candidates) == 1:
            result[next(iter(candidates))] = 'parcel'
    return result


def _boundary_support(title, names):
    return any(re.search(r'(?:^|[,(·])' + re.escape(name)
                         + r'(?=아파트|재건축|재개발|정비|[,)·])', title) for name in names)


def boundary_index(day):
    """Corroborate a named project and explicit parcel with the official map."""
    import redevelopment_planning as planning

    snapshot = planning._read_snapshot(*planning._snapshot_key())
    if not snapshot:
        return {}
    areas = {}
    for key, area in snapshot['planningAreas'].items():
        label = _compact(area['name'])
        as_of = planning.date(area.get('geometryAsOf'))
        if (area['type'] in ('maintenance_zone', 'special_maintenance_zone')
                and area['status'] in ('unknown', 'designated')
                and len(label) >= 4 and re.search(r'\d', label)
                and as_of and dt.timedelta(0) <= day - as_of <= planning.BOUNDARY_MAX_AGE
                and planning.official_url(area.get('geometrySourceUrl'))):
            areas[key] = label
    result = {}
    for key, row in snapshot['complexPlanningMatches'].items():
        labels = {areas[match['areaId']] for match in row['matches']
                  if match['areaId'] in areas
                  and match['matchMethod'] in ('polygon', 'parcel_union')
                  and (match.get('intersectionRatio') or 0) >= 0.999}
        if labels:
            result[key] = labels
    return result


def project_index(day):
    """Only accept an existing official membership and the complete project name."""
    import apartment_zone_evidence as evidence
    import redevelopment_planning as planning

    snapshot = planning._read_snapshot(*planning._snapshot_key())
    result = defaultdict(list)
    if not snapshot:
        return result
    areas = {key for key, rules in snapshot['planningRules'].items()
             if any(r['ruleType'] == 'project_membership' for r in rules)}
    for key, rec in snapshot['complexPlanningMatches'].items():
        if not any(m['areaId'] in areas for m in rec['matches']):
            continue
        entity = rec['identity']
        project = evidence.from_snapshot(entity, day, snapshot).get('project')
        if project:
            result[_compact(project['projectName']).replace(',', '·').replace('ㆍ', '·')].append(entity)
    return result


def _projects(event, projects):
    title = _compact(event['title']).replace(',', '·').replace('ㆍ', '·')
    return {e['apartmentId']: 'block' for name, entities in projects.items()
            if len(name) >= 6 and title.startswith(name) for e in entities
            if _agency_matches(event, e['province'], e['district'])}


def _sources(fetch, cutoff):
    yield 'goyang', municipal.goyang(fetch, cutoff)
    yield 'incheon', municipal.incheon(fetch, cutoff)
    yield 'seongnam', city.notices(fetch)
    yield 'national', pages(fetch, NATIONAL, cutoff)
    yield 'special', pages(fetch, regional.INDEX)


def _sync(previous, run, fetch, day, download=None):
    regions = json.loads(regional.OUTPUT.read_text())
    bundang = json.loads(city.OUTPUT.read_text())
    projects = project_index(day)
    boundaries = boundary_index(day)
    fingerprint = hashlib.sha256(json.dumps([5, regions['members'], bundang['members'], projects,
                                 city.MASTER.stat().st_size], sort_keys=True).encode()).hexdigest()
    records = dict(previous.get('records', {}))
    members = dict(previous.get('members', {}))
    old = previous.get('through')
    cutoff = min(day - dt.timedelta(days=14), dt.date.fromisoformat(old) if old else day)
    if not previous.get('deepScan') or (day - dt.date.fromisoformat(previous['deepScan'])).days >= 7:
        cutoff = min(cutoff, day - dt.timedelta(days=60))
    incoming = {}
    blocked = False
    through, deep = old, previous.get('deepScan')
    for source, rows in _sources(fetch, cutoff):
        count = 0
        try:
            for event in rows:
                count += 1
                if not feed.URL.fullmatch(event['url']) or dt.date.fromisoformat(event['date']) > day:
                    raise ValueError('invalid notice URL or date')
                if TOPIC.search(_compact(event['title'])):
                    incoming[event['url']] = event
            if not count and source not in ('goyang', 'incheon'):
                raise ValueError('empty notice source')
            if source == 'national':
                through = day.isoformat()
                if (day - cutoff).days >= 60:
                    deep = through
        except Exception as exc:
            run['errors'][source] = type(exc).__name__
            LOG.warning('Notice list failed: %s', source, exc_info=True)
            if source in ('national', 'special') and _blocked(exc):
                blocked = True
        run['sources'][source] = count
    for url, row in records.items():
        if row['state'] == 'pending' or row.get('retry') or previous.get('catalogue') != fingerprint:
            incoming.setdefault(url, {k: row[k] for k in ('date', 'title', 'number', 'url')})
    canonical = {}
    duplicates = {}
    for url, event in sorted(incoming.items(), key=lambda pair: (
            not pair[0].startswith(city.NOTICES), not bool(records.get(pair[0], {}).get('matches')), pair[0])):
        key = feed.publication_key(event)
        winner = canonical.setdefault(key, url)
        if winner != url:
            duplicates[url] = winner
    for url in duplicates:
        incoming.pop(url)
    texts = {}
    attachment_paths = {}
    calls = 0
    required = set()
    for url, event in sorted(incoming.items(), key=lambda pair: (bool(re.search('아파트|재건축|특별정비', pair[1]['title'])), pair[1]['date']), reverse=True):
        prior = records.get(url)
        if (prior and not prior.get('retry') and prior['state'] != 'pending' and previous.get('catalogue') == fingerprint
                and all(prior[k] == v for k, v in event.items())):
            continue
        matches = known_zones(event, regions, bundang) or _projects(event, projects)
        state = 'linked' if matches else 'unresolved'
        if excluded(event):
            records[url] = dict(event, kind='notice', state='unresolved', matches={}, reason='out_of_scope')
            continue
        if not matches and url.startswith((eum.DETAIL, feed.GOYANG_DETAIL, feed.INCHEON_DETAIL)) and not excluded(event):
            state = 'pending'
            if not blocked and calls < MAX_DETAILS:
                calls += 1
                try:
                    texts[url], attachment_paths[url] = _details(fetch, event)
                    state = 'unresolved'
                except Exception as exc:
                    blocked = _blocked(exc)
                    run['errors'][url] = type(exc).__name__
                    LOG.warning('Notice detail failed: %s', url, exc_info=True)
            if state == 'pending' and prior and prior['state'] == 'linked':
                # Preserve the verified link during an interrupted refresh.
                records[url] = dict(prior, retry=True)
                continue
        required.update(matches)
        records[url] = dict(event, kind=classify(event['title']), state=state, matches=matches)
    if texts and download:
        # Read the parcel schedules only for notices the web body cannot bind.
        candidates, parcel_rows = _registry(set(), texts.values())
        for url, paths in attachment_paths.items():
            if not paths or parcel_matches(records[url], texts[url], candidates, parcel_rows, boundaries):
                continue
            failed = False
            for path in paths:
                try:
                    extracted = documents.extract(download(path), Path(path).suffix.lower())
                    if extracted:
                        texts[url] += '\n' + extracted
                except Exception as exc:
                    failed = True
                    run.setdefault('attachmentErrors', {})[url] = type(exc).__name__
                    if _blocked(exc):
                        blocked = True
                        break
            if failed:
                attempts = records.get(url, {}).get('attachmentAttempts', 0)
                attempts = (previous.get('records', {}).get(url) or {}).get('attachmentAttempts', attempts) + 1
                records[url]['attachmentAttempts'] = attempts
                if attempts < 3:
                    records[url]['retry'] = True
            if blocked:
                break
    if required or texts:
        registry, lots = _registry(required, texts.values())
        if required - registry.keys():
            raise ValueError('missing registry identity')
        for url, text in texts.items():
            matches = parcel_matches(records[url], text, registry, lots, boundaries)
            if matches:
                records[url].update(state='linked', matches=matches)
                records[url].pop('retry', None)
                required.update(matches)
        for key in required:
            members[key] = registry[key]
    for alias, url in duplicates.items():
        row = records[url]
        prior = records.get(alias)
        if prior and prior['state'] == 'linked' and row['state'] != 'linked':
            continue
        records[alias] = dict(row, url=alias, duplicateOf=url)
    used = {key for row in records.values() for key in row['matches']}
    pending = sum(row['state'] == 'pending' for row in records.values())
    run['retryLinks'] = sum(bool(row.get('retry')) for row in records.values())
    linked = sum(row['state'] == 'linked' for row in records.values())
    run.update(duplicates=sum(bool(row.get('duplicateOf')) for row in records.values()),
               outOfScope=sum(row.get('reason') == 'out_of_scope' for row in records.values()),
               total=len(records), linked=linked, complexes=len(used), unprocessed=pending,
               processed=len(records)-pending, unresolved=len(records)-pending-linked, detailRequests=calls)
    if not records or (not incoming and run['errors']):
        raise ValueError('no usable notice records')
    return dict(version=1, status='stale' if run['errors'] else 'ready', catalogue=fingerprint,
                through=through, deepScan=deep, records=records, members={key: members[key] for key in sorted(used)})


def _blocked(exc):
    return isinstance(exc, subprocess.CalledProcessError) and bool(
        re.search(r'\b(?:401|403|429)\b', str(exc.stderr)))


def _fetch(url):
    time.sleep(0.4)
    return city.fetch(url)


def collect(*, fetch=_fetch, force=False, download=None):
    shared_data.require_writer()
    path, status = shared_data.cache_path(feed.FILE), shared_data.cache_path(feed.RUN)
    with store.exclusive_file_lock(path):
        now = _now()
        prior = store.read_json_object(status)
        try:
            next_at = dt.datetime.fromisoformat(prior['nextAt'])
        except (ValueError, KeyError, TypeError):
            next_at = now
        if not force and next_at.tzinfo and now < next_at <= now + INTERVAL:
            return prior
        run = dict(startedAt=now.isoformat(), errors={}, sources={},
                   through=prior.get('through'), deepScan=prior.get('deepScan'))
        try:
            previous = json.loads(path.read_text()) if path.exists() else {}
            if path.exists():
                feed.validate(previous)
            cursor = {key: run[key] for key in ('through', 'deepScan') if run[key] and previous}
            reader = download if download is not None else documents.download if fetch is _fetch else None
            data = _sync({**previous, **cursor}, run, fetch, now.date(), reader)
            through, deep_scan = data.pop('through'), data.pop('deepScan')
            data['publishedAt'] = now.isoformat()
            feed.validate(data)
            if any(data[k] != previous.get(k) for k in data if k != 'publishedAt'):
                store.write_json_atomically(path, data, indent=None)
                run['published'] = True
            else:
                run['published'] = False
            run.update(through=through, deepScan=deep_scan)
        except Exception as exc:
            run['errors']['snapshot'] = type(exc).__name__
            LOG.exception('Keeping last validated renewal notices')
        finished = _now()
        delay = RETRY if run['errors'] or run.get('unprocessed') or run.get('retryLinks') else INTERVAL
        run.update(failed=len(run['errors']), finishedAt=finished.isoformat(), nextAt=(finished + delay).isoformat())
        store.write_json_atomically(status, run)
        LOG.info('Renewal notices: %s', run)
        return run


def _loop():
    while True:
        try:
            collect()
        except Exception:
            LOG.exception('Renewal notice worker will retry')
        time.sleep(300)


def start():
    if shared_data.mode() == 'primary':
        threading.Thread(target=_loop, name='renewal-notices', daemon=True).start()

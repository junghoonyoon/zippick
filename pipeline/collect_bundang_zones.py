"""Compile reviewed Bundang parcel groups against Seongnam's published plan.

Run with the optional ingestion dependencies from requirements-future-transformation.
Only the validated public snapshot is needed by the report server.
"""
import csv
import datetime as dt
import fcntl
import hashlib
import io
import json
import os
import re
import xml.etree.ElementTree as ET
import urllib.request
import tempfile
from pathlib import Path
from urllib.parse import urlencode

import config
import process_runtime

CITY = 'https://www.seongnam.go.kr'
BOARD = CITY + '/bbs010101'
NOTICES = CITY + '/pm010301'
PLAN_POST = 403920
PLAN_DIGEST = '84442ded8631d7bd4f35dd51a54744aa191c9f80c6dee0ecf99186285e0b25ff'
REVIEW = CITY + '/bbs010501/406312'
OUTPUT = config.ROOT / 'data/bundang_zones.json'
MASTER = config.ROOT / 'data/korea_housing_complex_basic_20250918.csv'

# Reviewed against the July map (printed p.127), p.128–130 inventory and
# building registry parcels. The suffix of a village is NOT a complex number.
# Keep unreviewed blocks out even when their household totals happen to match.
PARCELS = {
    '야탑동': {'1': [330], '2': [334], '3': [205], '4': [211],
             '5': [217, 218, 265, 266, 267, 270],
             '6': [173, 176, 177, 179, 180, 181, 182, 183, 185],
             '9': [535, 536], '10': [510, 511, 530], '11': [517, 525],
             '61': [165], 'S2': [512], 'S3': [158]},
    '이매동': {'15': [140, 142], '16': [143], '17': [99, 100],
             '18': [110, 111], '19': [116, 123], '20': [121, 122], '21': [117, 124]},
    '서현동': {'22': [87, 91], '23': [92, 96], '24': [291, 292, 299, 301]},
    '분당동': {'27': [66], '31': [34, 35, 38, 39], 'S4': [41], 'S6': [113]},
    '수내동': {'32': [24, 27, 29, 32, 34, 36], '33': [51, 52, 54, 55], '34': [71, 73, 75]},
    '정자동': {'35': [29], '36': [121], '37': [102], '38': [107, 110, 111],
             '39': [124, 125], '40': [191, 192, 194], '41': [197, 198, 200], '62': [101]},
    '금곡동': {'43': [180, 181], '45': [125, 132, 133], '46': [141, 143], '63': [126]},
    '구미동': {'47': [12, 13, 20, 22], '48': [63, 66], '49': [77, 88],
             '52': [110], '54': [201], '55': [202, 211], '56': [221],
             '57': [212, 213], '58': [222], '59': [225, 242],
             '60': [240, 243], '64': [112]},
}


def fetch(url):
    response = process_runtime.run(
        ['curl', '-fsS', '--max-time', '45', '--retry', '1', '--retry-max-time', '55', url],
        capture_output=True, timeout=105, check=True)
    return response.stdout


def plan_rows():
    from pypdf import PdfReader
    api = f'{BOARD}/atchFileDetail?pstSn={PLAN_POST}'
    attachments = json.loads(fetch(api))['atchFileVO']
    report, = [a for a in attachments if '노후계획도시정비기본계획' in a['orginlFileNm']
               and a['orginlFileNm'].endswith('.pdf')]
    pdf_url = BOARD + '/getFile?' + urlencode(dict(bbsCrtSn=20001, pstSn=PLAN_POST, fileNo=int(report['fileNo'])))
    content = fetch(pdf_url)
    if len(content) != report['fileSize'] or hashlib.sha256(content).hexdigest() != PLAN_DIGEST:
        raise ValueError('성남시 구역도 변경 · 지번 대조 필요')
    reader = PdfReader(io.BytesIO(content))
    return parse_plan(reader), api, pdf_url


def parse_plan(reader):
    rows = {}
    apartments = {}
    pending = None
    for page in (132, 133, 134):
        for line in reader.pages[page].extract_text().splitlines():
            match = re.match(r'^(S?\d+|\(변경\))\s*([가-힣]+\d*) ([\d,.]+) ([\d,]+|-) ', line)
            if match:
                number, name, area, homes = match.groups()
                if number == '(변경)':
                    number = pending
                if not number or number in rows:
                    raise ValueError('중복 또는 누락된 구역 번호')
                rows[number] = dict(name=name, page=page + 1, zoneAreaM2=float(area.replace(',', '')), homes=int(homes.replace(',', '')) if homes != '-' else None)
                fields = line[match.end():].split()
                if len(fields) >= 5 and fields[3] in ('아파트', '연립'):
                    apartments[number] = (float(fields[0]), float(fields[1]), float(fields[2]), fields[3], fields[4])
            elif line.isdigit() and int(line) <= 70:
                pending = line
    if set(rows) != {str(n) for n in range(1, 71)} | {f'S{n}' for n in range(1, 11)}:
        raise ValueError('예정구역 총괄표 누락')
    # The city uses land for contribution assessment, not the whole district.
    # Both tables retain superseded lines. Only use the amended column.
    if len(apartments) != 74:
        raise ValueError('공동주택 구역 목록 재검토 필요')
    for page in (238, 239):
        for line in reader.pages[page - 1].extract_text().splitlines():
            fields = line.replace(',', '').split()
            if not fields or fields[0] not in apartments:
                continue
            key = fields[0]
            if '기정' in fields:
                fields = [key, *fields[fields.index('변경') + 1:]]
            _, area, old, standard, equivalent, amount = fields
            existing, base, cap, housing, category = apartments.pop(key)
            area, old = float(area), float(old)
            if not (0 < existing <= cap and base == float(standard) and 0 < old < base <= cap
                    and area > 0 and (int(amount) > 0 if amount != '-' else category == '4-2') and int(equivalent) > 0
                    and abs(area * (base - old) / 1000 - int(equivalent)) <= area * .00005 + 1):
                raise ValueError(f'{key}구역 공공기여 표 대조 필요')
            rows[key]['density'] = dict(landSqm=area, districtCurrentFar=existing,
                                        previousFar=old, standardFar=base,
                                        maximumFar=cap, contributionAreaSqm=int(equivalent),
                                        contributionEok=int(amount) if amount != '-' else None,
                                        housingType=housing, category=category, page=page)
    if apartments:
        raise ValueError(f'공공기여 자료 누락 {sorted(apartments)}')
    return rows


def notices(fetcher=fetch):
    seen = set()
    for number in range(1, 51):
        query = urlencode(dict(srchText='노후계획도시', srchKey='sj', cntPerPage=100, curPage=number))
        page = fetcher(NOTICES + '/list?' + query).decode()
        rows = list(_notice_rows(page))
        if not rows or not {row['url'] for row in rows} - seen:
            raise ValueError('성남시 고시 목록을 확인할 수 없어요.')
        for row in rows:
            if row['url'] not in seen:
                seen.add(row['url'])
                yield row
        if not re.search(rf'curPage={number + 1}(?![0-9])', page):
            return
    raise ValueError('성남시 고시 페이지 범위 초과')


def _notice_rows(page):
    for tr in re.findall(r'<tr\b[^>]*>(.*?)</tr>', page, re.S):
        link = re.search(r"f_view\('(\d+)'\); return false;\x22>([^<]+)", tr)
        number = re.search(r'성남시 고시 제(\d+-\d+)호', tr)
        date = re.search(r'\d{4}\.\d{2}\.\d{2}', tr)
        if link and number and date:
            yield dict(title=link[2], number=number[1], date=date[0].replace('.', '-'),
                       url=NOTICES + '/' + link[1])


def apply_events(rows, events, review, pilot):
    groups = re.findall(r'<(\d+(?:, S\d+)?)><[가-힣]+동 \d+번지', pilot)
    if len(groups) != 4 or '제2025-435호' not in pilot:
        raise ValueError('선도지구 고시 표 확인 필요')
    for group in groups:
        for zone in group.split(', '):
            rows[zone]['pilot'] = True
    for event in sorted(events, key=lambda e: e['date']):
        title = event['title']
        if re.search('해제|취소|철회', title):
            raise ValueError(f'구역 상태 재검토 필요 {title}')
        if not title.startswith('분당 노후계획도시 '):
            continue
        if '사업시행자 지정 고시' in title:
            field = 'trustee'
        elif '특별정비구역 지정' in title and '결정' in title:
            field = 'designation'
        else:
            continue
        for number, name in re.findall(r'(S?\d+)구역\(([^)]+)\)', title):
            if rows[number]['name'] != name:
                raise ValueError(title)
            rows[number][field] = event
    if '도시계획위원회 심의를 모두 통과' not in review or '2026-12-15' not in review:
        raise ValueError('심의 결과 확인 필요')
    decisions = re.findall(r'△(\d+)구역\(([^)]+)\) (\d+)호', review)
    if len(decisions) != 5:
        raise ValueError('심의 구역 목록 누락')
    for number, name, homes in decisions:
        if (rows[number]['name'], rows[number]['homes']) != (name, int(homes)):
            raise ValueError(name)
        rows[number]['review'] = dict(date='2026-12-15', url=REVIEW)
    for number, row in rows.items():
        if row.get('pilot') and not (row.get('designation') and row.get('trustee')):
            raise ValueError(f'{number}구역 후속 고시 누락')


def bind(rows):
    lots = {(dong, str(lot)): zone for dong, groups in PARCELS.items()
            for zone, parcels in groups.items() for lot in parcels}
    members = {}
    totals = {}
    with MASTER.open(encoding='utf-8-sig') as stream:
        for record in csv.DictReader(stream):
            address = record['주소'].split()
            if len(address) != 4 or address[:2] != ['경기도', '성남분당구']:
                continue
            dong, lot = address[2:]
            zone = lots.get((dong, lot))
            if not zone:
                continue
            apartment_id = record['단지고유번호']
            if apartment_id in members:
                raise ValueError(apartment_id)
            members[apartment_id] = dict(zone=zone, legalDong=dong, jibun=lot,
                address=record['주소'], pnu=record['필지고유번호'],
                complexName=record['단지명_공시가격'], households=int(record['세대수']),
                approvedAt=record['사용승인일'])
            totals[zone] = totals.get(zone, 0) + int(record['세대수'])
    for zone in set(lots.values()):
        # These two integrated sites have a registry/plan count discrepancy.
        # Compare their reviewed register totals, never use them for scoring.
        required = {'32': 4392, '33': 3028}.get(zone, rows[zone]['homes'])
        if totals.get(zone) != required:
            raise ValueError((zone, totals.get(zone), required))
    return members


def eum_links(events):
    """Optional 토지이음 arMapList cross-check. Only accept matching dated city titles."""
    credentials = {'id': os.getenv('EUM_API_ID'), 'key': os.getenv('EUM_API_KEY')}
    if not all(credentials.values()):
        return 'credentials_missing'
    for date in sorted({e['date'] for e in events}):
        day = date.replace('-', '')
        page = 1
        while True:
            query = urlencode(dict(credentials, areaCd='41130', startDt=day, endDt=day, PageNo=page))
            try:
                with urllib.request.urlopen('https://api.eum.go.kr/web/Rest/OP/arMapList?' + query,
                                            timeout=12) as response:
                    root = ET.fromstring(response.read())
            except (OSError, ET.ParseError, ValueError):
                raise ValueError('토지이음 고시정보 연결 실패') from None
            if root.findtext('totalPage') is None:
                raise ValueError('토지이음 인증 또는 응답 형식 확인 필요')
            for entry in root.findall('ArMap'):
                title = re.sub(r'\s*\[고시.*$', '', entry.findtext('TITLE', ''))
                url = entry.findtext('LINK', '')
                if not re.fullmatch(r'https://(?:www\.)?eum\.go\.kr/web/gs/gv/gvGosiDet\.jsp\?seq=\d+', url):
                    continue
                for event in events:
                    if (event['date'] == entry.findtext('NTC_DATE') == date
                            and '성남' in entry.findtext('AUTHOR', '')
                            and title.split() == event['title'].split()):
                        event['eumUrl'] = url
            if page >= int(root.findtext('totalPage')):
                break
            page += 1
    return 'checked'


def collect():
    import olefile
    events = list(notices())
    plan, = [e for e in events if e['number'] == '2026-171']
    pilot, = [e for e in events if e['number'] == '2025-435']
    if '기본계획 변경 고시' not in plan['title'] or plan['date'] != '2026-07-23':
        raise ValueError('기본계획 고시 불일치')
    rows, api, pdf_url = plan_rows()
    eum_status = eum_links(events)
    document = fetch(CITY + '/comm/getFileGosi?notAncmtMgtNo=' + pilot['url'].split('/')[-1] + '&fileSeq=1')
    with olefile.OleFileIO(io.BytesIO(document)) as hwp:
        text = hwp.openstream('PrvText').read().decode('utf-16le')
    apply_events(rows, events, fetch(REVIEW).decode(), text)
    adjustment = CITY + '/bbs010501/386133'
    explanation = fetch(adjustment).decode()
    match = re.search(r'특별정비예정구역 (\d+)구역', explanation)
    if not match or '한솔 4단지를 단독 구역으로 재편' not in explanation or rows[match[1]]['name'] != '한솔마을1':
        raise ValueError('기본계획 변경 범위 재검토 필요')
    rows[match[1]]['separation'] = dict(date='2026-07-13', url=adjustment)
    return dict(checkedAt=dt.date.today().isoformat(), plan=plan, pilot=pilot, attachmentApi=api,
                eumStatus=eum_status,
                report=pdf_url, sha256=PLAN_DIGEST, zones=rows, members=bind(rows))


def main():
    started = dt.datetime.now().isoformat()
    with Path(__file__).open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        snapshot = collect()
        with tempfile.NamedTemporaryFile('w', dir=OUTPUT.parent, delete=False) as out:
            json.dump(snapshot, out, ensure_ascii=False, indent=2)
            out.write('\n')
        Path(out.name).chmod(0o644)
        os.replace(out.name, OUTPUT)
    covered = {member['zone'] for member in snapshot['members'].values()}
    print(started, dt.datetime.now().isoformat(), len(snapshot['zones']), 'zones,',
          len(covered), 'mapped,', len(snapshot['members']), 'complexes')


if __name__ == '__main__':
    main()

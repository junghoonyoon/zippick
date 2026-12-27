"""Join reviewed municipal blocks to registry parcels and the EUM national notice index.

Review new titles before expanding a block. '번지 일원' alone never establishes
which neighbouring complexes participate. Run independently of report requests.
"""
import csv
import datetime as dt
import fcntl
import json
import os
import re
import tempfile
from collections import defaultdict
from pathlib import Path

from collect_bundang_zones import MASTER, fetch
from redevelopment_notice_batch import DETAIL, recent_rows
from renewal_notices import GOYANG_DETAIL

OUTPUT = MASTER.parent / 'regional_zones.json'
INDEX = 'https://www.eum.go.kr/web/gs/gv/gvGosiList.jsp?zonenm=%C6%AF%BA%B0%C1%A4%BA%F1&listSize=100'
# City, date of the published list, membership source.
SOURCES = {
    '평촌': ('2024-11-27', 'https://m.anyang.go.kr/DATA/contents/main/gongyak/2-13.pdf#page=3'),
    '산본': ('2024-11-27', 'https://www.molit.go.kr/USR/NEWS/dtl.jsp?id=95090410'),
    '중동': ('2024-11-27', 'https://www.bucheon.go.kr/site/homepage/menu/viewMenu?menuid=173002001004'),
    '일산': ('2024-11-27', 'https://www.goyang.go.kr/news/user/bbs/BD_selectBbs.do?q_bbsCode=1090&q_bbscttSn=20241127151711650&q_estnColumn1=All'),
    '인천': ('2026-08-25', 'https://www.incheon.go.kr/IC010205/view?repSeq=DOM_0000000015394292'),
    '부산': ('2025-12-12', 'https://www.korea.kr/news/policyNewsView.do?newsId=148956408'),
    '대전': ('2026-07-16', 'https://www.daejeon.go.kr/its/ItsdjNormalboardView.do?boardGubun=itsdj02&boardSeq=3861&menuSeq=5942&pageIndex=1'),
}
# Register check totals count all listed buildings, not projected post-renewal homes.
# Identical addresses with separate registry IDs are retained, never merged.
BLOCKS = [
    ('평촌 A-17구역', '경기도 안양동안구 평촌동', '932-2 932-4 932-6 932-7', 1750, 628545, 634878),
    ('평촌 A-18구역', '경기도 안양동안구 평촌동', '933 933-6 933-7', 1376, 628544, 634888),
    ('평촌 A-19구역', '경기도 안양동안구 호계동', '1115 1116 1117 1121', 2334, 641456, None),
    ('산본 9-2구역', '경기도 군포시 산본동', '1119 1119-3 1119-4', 1862, 625924, None),
    ('산본 11구역', '경기도 군포시 산본동', '1052 1063 1092', 2758, 625925, None),
    ('중동 은하마을', '경기도 부천원미구 중동', '1036 1037 1038 1039', 2387, 636087, 643323),
    ('중동 반달마을A', '경기도 부천원미구 상동', '395 397', 3570, None, None),
    ('일산 후곡마을 7구역', '경기도 고양일산서구 일산동', '1066 1069 1074 1077', 2564, None, None),
    ('일산 백송마을 1·2·3·5단지', '경기도 고양일산동구 백석동', '1183 1186 1187 1190', 2732, None, None),
    ('일산 강촌마을 3·5·7·8단지', '경기도 고양일산동구 마두동', '787 789 794 796', 3616, None, None),
    ('일산 정발마을 2·3단지', '경기도 고양일산동구 마두동', '859 861', 262, None, None),
    ('일산 강촌·백마마을 16구역', '경기도 고양일산동구 마두동', '739 755 757 783', 2906, None, None),
    ('인천 구월 B1구역', '인천광역시 미추홀구 관교동', '13-3 13-6 13-7 13-8 13-9 13-10 13-11', 2756, None, None),
    ('인천 연수·선학 A7구역', '인천광역시 연수구 동춘동', '928 929 931 932', 4748, None, None),
    ('인천 연수·선학 A12구역', '인천광역시 연수구 동춘동', '917 918 922', 857, None, None),
    ('인천 만수 A4구역', '인천광역시 남동구 만수동', '1036 1037 1038 1048', 1530, None, None),
    ('인천 갈산·부평·부개 A3구역', '인천광역시 부평구 부개동', '477 477-1 477-2 477-3 477-5', 2958, None, None),
    ('인천 계산 A5구역', '인천광역시 계양구 작전동', '580 915-1', 3418, None, None),
    ('부산 화명·금곡 12구역', '부산광역시 북구 화명동', '2288 2290', 2624, None, None),
    ('부산 해운대 2구역', '부산광역시 해운대구 좌동', '1394 1396 1398', 4694, None, None),
    ('대전 둔산 13구역', '대전광역시 서구 둔산동', '1509 1510', 2798, None, None),
    ('대전 둔산 14구역', '대전광역시 서구 탄방동', '834 835', 2454, None, None),
    ('대전 송촌 6구역', '대전광역시 대덕구 법동', '190 191-1', 2545, None, None),
]
HEARINGS = {'일산 후곡마을 7구역': 4837, '일산 강촌·백마마을 16구역': 4838}
# 고양시가 토지이음 목록보다 먼저 게시한 지정 고시를 기본 자료에도 보존한다.
MUNICIPAL_DESIGNATIONS = {
    '일산 백송마을 1·2·3·5단지': dict(
        number='고양시 고시 제2026-352호', date='2026-12-18', url=GOYANG_DETAIL + '151847',
        title='일산 노후계획도시 아파트21구역(백송마을1,2,3,5단지) 특별정비계획 결정, 특별정비구역(선도지구) 지정 및 지형도면고시'),
}
# 군포시 고시 원문. 토지이음의 특별정비 제목 검색에 나오지 않아
# LH 노후계획도시 통합정보포털에 게시된 고시를 연결한다.
GUNPO_TRUSTEES = {
    '산본 9-2구역': ('2026-33', '2026-03-19', 250, 64),
    '산본 11구역': ('2026-36', '2026-03-27', 249, 65),
}


def bind():
    addresses = {f'{place} {lot}': name for name, place, lots, *_ in BLOCKS for lot in lots.split()}
    if len(addresses) != sum(len(row[2].split()) for row in BLOCKS):
        raise ValueError('overlapping block assignments')
    members, totals, used = {}, defaultdict(int), set()
    with MASTER.open(encoding='utf-8-sig') as stream:
        for row in csv.DictReader(stream):
            name = addresses.get(row['주소'])
            if not name:
                continue
            key = row['단지고유번호']
            if not key or key in members or not row['필지고유번호'].startswith(key[:5]):
                raise ValueError(row['주소'])
            used.add(row['주소'])
            totals[name] += int(row['세대수'])
            members[key] = dict(name=name, address=row['주소'], pnu=row['필지고유번호'],
                                complexName=row['단지명_공시가격'], households=int(row['세대수']),
                                approvedAt=row['사용승인일'])
    errors = [(name, totals[name], expected) for name, _, _, expected, *_ in BLOCKS if totals[name] != expected]
    if errors or addresses.keys() - used:
        raise ValueError((errors, addresses.keys() - used))
    return members


def compile_snapshot(events, checked):
    lookup = {event['url']: event for event in events}
    zones = {}
    for name, place, _, _, designation, trustee in BLOCKS:
        city, label = name.split(' ', 1)
        date, url = SOURCES[city]
        zone = zones[name] = dict(name=name, pilot=dict(date=date, url=url))
        if name in HEARINGS:
            zone['hearing'] = dict(date='2026-08-26',
                url=f'https://www.goyangcouncil.go.kr/committee/C801/billview.do?uid={HEARINGS[name]}')
            if HEARINGS[name] == 4838:
                del zone['pilot']
        for kind, seq in [('designation', designation), ('trustee', trustee)]:
            if not seq:
                continue
            event = lookup[DETAIL + str(seq)]
            title = re.sub(r'\s', '', event['title'])
            agency = place.split()[1][:2] + '시'
            if (agency not in event['number'] or label.removesuffix('구역') not in title
                    or ('사업시행자지정' if kind == 'trustee' else '정비구역') not in title
                    or '지정' not in title or re.search('해제|취소|폐지', title)
                    or not date <= dt.date.fromisoformat(event['date']).isoformat() <= checked):
                raise ValueError(event)
            zone[kind] = event
        municipal = MUNICIPAL_DESIGNATIONS.get(name)
        if municipal and municipal['date'] <= checked and 'designation' not in zone:
            zone['designation'] = municipal
        if 'designation' in zone:
            zone['projectType'] = 'reconstruction'
        if name in GUNPO_TRUSTEES and not zone.get('trustee'):
            number, published, attachment, post = GUNPO_TRUSTEES[name]
            if published <= checked:
                zone['trustee'] = dict(
                    number=f'경기도 군포시 고시 제{number}호', date=published,
                    url=('https://tongtong.lh.or.kr/nohu/aps/10156/api/aps/ancmntPbanc/download'
                         f'?atchFileDtlId={attachment}&pstNo={post}'),
                    title=f'군포 {name} 재건축사업 사업시행자(한국토지주택공사) 지정 고시')
    return dict(checkedAt=checked, indexUrl=INDEX, zones=zones, members=bind(),
                noticeIndex=events)


def main():
    started = dt.datetime.now().isoformat()
    with Path(__file__).open() as lock, tempfile.TemporaryDirectory() as temp:
        fcntl.flock(lock, fcntl.LOCK_EX)
        (Path(temp) / 'index.html').write_bytes(fetch(INDEX))
        events = list(recent_rows(Path(temp)))
        snapshot = compile_snapshot(events, dt.date.today().isoformat())
        if OUTPUT.exists():
            previous = json.loads(OUTPUT.read_text())
            if {x['url'] for x in previous['noticeIndex']} - {x['url'] for x in events}:
                raise ValueError('고시 목록 누락 또는 페이지 변경')
        with tempfile.NamedTemporaryFile('w', dir=OUTPUT.parent, delete=False) as out:
            json.dump(snapshot, out, ensure_ascii=False, indent=2)
            out.write('\n')
        Path(out.name).chmod(0o644)
        os.replace(out.name, OUTPUT)
        print(started, dt.datetime.now().isoformat(), len(events), 'notices,',
              len(snapshot['zones']), 'zones,', len(snapshot['members']), 'complexes')


if __name__ == '__main__':
    main()

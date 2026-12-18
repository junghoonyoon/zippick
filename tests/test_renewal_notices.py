"""End-to-end notice collection against isolated public-format responses."""
import datetime as dt
import json
import re
import subprocess

import pytest

import apartment_development as dev
import collect_renewal_notices as c
import renewal_notices as feed
import shared_data

DAY = dt.date(2026, 12, 17)
ENTITY = dict(apartmentId='41135100006261', province='경기도', district='성남분당구',
              legalDong='정자동', jibun='102', name='한솔4단지')
TITLE = '분당 노후계획도시 37구역(한솔마을1) 특별정비계획 결정 및 특별정비구역 지정 고시'


def event(title=TITLE, seq=1, agency='경기도 성남시'):
    return dict(title=title, number=agency + ' 고시 제2026-123호',
                date=DAY.isoformat(), url=c.eum.DETAIL + str(seq))


@pytest.fixture
def batch(tmp_path, monkeypatch):
    monkeypatch.setenv('ZIPPICK_DATA_MODE', 'isolated')
    monkeypatch.setattr(shared_data, 'cache_path', lambda name: tmp_path / name)
    monkeypatch.setattr(c, '_now', lambda: dt.datetime(2026, 12, 17, 22, tzinfo=c.KST))
    entries = [event()]
    monkeypatch.setattr(c, '_sources', lambda fetch, cutoff: [('national', iter(entries))])
    return entries


def test_incremental_report_and_revocation(batch):
    before = shared_data.data_revision(), dev.revision()
    assert 'designation' not in dev.special_zone(ENTITY, DAY)
    run = c.collect()
    assert run['complexes'] == run['linked'] == 1 and run['failed'] == 0
    assert all(a != b for a, b in zip(before, (shared_data.data_revision(), dev.revision())))
    version = feed.revision()
    batch.append(event('분당 노후계획도시 37구역(한솔마을1) 특별정비구역 지정 해제 고시', 2))
    assert c.collect() == run and version == feed.revision()
    assert 'designation' not in dev.special_zone(ENTITY, DAY - dt.timedelta(days=1))
    assert 'designation' not in (dev.special_zone(dict(ENTITY, jibun='103'), DAY) or {})
    result = dev.attach({'apartmentId': ENTITY['apartmentId']}, ENTITY, DAY)
    assert result['ownDevelopment']['specialZone']['designation']['url'] == event()['url']
    assert c.collect(force=True)['linked'] == 2
    zone = dev.special_zone(ENTITY, DAY)
    assert 'designation' not in zone and zone['latestNotice']['kind'] == 'withdrawal'
    assert not c.collect(force=True)['published']
    script = (c.city.MASTER.parents[1] / '앱화면/real-estate-search.html').read_text()
    render = re.search(r'    function zippickSpecialZoneHtml\(.*?\n    \}', script, re.S).group()
    view = dict(apartmentId=ENTITY['apartmentId'], futureTransformation={'ownDevelopment': {
        'apartmentId': ENTITY['apartmentId'], 'identity': ENTITY, 'specialZone': zone}})
    code = render + '\nconst esc=String;console.log(zippickSpecialZoneHtml(' + json.dumps(view) + '));'
    shown = subprocess.check_output(['node'], input=code, text=True)
    assert '해제' in shown and 'seq=2' in shown and 'seq=1' not in shown


@pytest.mark.parametrize('source, key, title, number, path', [
    ('goyang', '41287100007905', '일산 노후계획도시 아파트7구역(후곡3,4,10,15) 특별정비계획 결정 및 특별정비구역(선도지구) 지정',
     '고양시 고시 제2026-900호', feed.GOYANG_DETAIL),
    ('incheon', '28185100009617', '인천 연수·선학지구 A-7구역 특별정비계획 결정 및 특별정비구역 지정',
     '인천광역시 고시 제2026-900호', feed.INCHEON_DETAIL),
    ('seongnam', '41135100006260', '분당 노후계획도시 38구역(한솔마을2) 특별정비계획 결정 및 특별정비구역 지정',
     '2026-900', c.city.NOTICES + '/'),
])
def test_new_designation_updates_report_and_map_together(batch, key, title, number, path, source):
    import living_area_map
    import living_area_metro as metro

    fixture = metro.plan_parcels()['members'][key]
    registry, _ = c._registry({key}, [])
    member = registry[key]
    point = {field: fixture[field] for field in ('longitude', 'latitude')}
    day = DAY
    builder = metro.bundang_renewal_plan if source == 'seongnam' else metro.regional_renewal_plan
    assert builder(member, point, day)['ownZone']['stage'] not in ('designation', 'trustee')
    url = path + '99999'
    batch[:] = [dict(title=title, number=number, date=day.isoformat(), url=url)]
    assert c.collect()['linked'] == 1
    assert dev.special_zone(member, day)['designation']['url'] == url
    assert dev._special_reconstruction_project(dev.special_zone(member, day), key)['stageAsOf'] == day.isoformat()
    plan = builder(member, point, day)
    report_map = living_area_map.map_context(member, dict(
        apartmentId=key, modelVersion='living-area-v2-beta', mapCenter=point,
        asOfDate=day.isoformat(), renewalPlanArea=plan))
    own = report_map['renewalPlanArea']['ownZone']
    assert (own['stage'], own['sourceUrl'], own['sourceDate']) == ('designation', url, day.isoformat())
    assert own['geometry']['type'] in ('Polygon', 'MultiPolygon')
    assert not dev.special_zone(dict(member, jibun='0'), day)


def test_missing_source_preserves_last_good_and_does_not_advance(batch):
    c.collect()
    stamp = feed.revision()
    batch.clear()
    run = c.collect(force=True)
    assert run['failed'] and feed.status()['status'] == 'stale'
    assert feed.revision() == stamp and dev.special_zone(ENTITY, DAY)['designation']
    assert dt.datetime.fromisoformat(run['nextAt']) - c._now() == c.RETRY


def test_replica_does_not_launch_or_write(batch, monkeypatch):
    monkeypatch.setenv('ZIPPICK_DATA_MODE', 'replica')
    monkeypatch.setattr(c.threading, 'Thread', lambda **kw: pytest.fail('replica worker'))
    c.start()
    with pytest.raises(shared_data.SharedDataError):
        c.collect()


def test_national_parcel_outside_reviewed_blocks_retry_and_disambiguation(batch):
    batch[:] = [event('신대주공아파트 재건축사업 정비구역 지정', 8, '대전광역시')]
    assert c.collect(fetch=lambda url: b'bad')['unprocessed'] == 1
    def detail(url):
        return (batch[0]['number'] + '<p class="content">대전광역시 대덕구 신대동 179번지 일원</p>').encode('cp949')
    run = c.collect(fetch=detail, force=True)
    assert run['linked'] == 1 and run['failed'] == 0
    key = '30230100011729'
    member = feed.read(feed.revision())['members'][key]
    assert dev.special_zone(member, DAY)['latestNotice']['method'] == 'parcel'
    assert dev.special_zone(dict(member, district='서구'), DAY) is None
    assert dev.zone_suggestions('신대주공', '대덕구')[0]['apartmentId'] == key
    assert c.collect(fetch=lambda url: pytest.fail('duplicate'), force=True)['detailRequests'] == 0
    assert not c.parcel_matches(batch[0], '대덕구 신대동 179-1번지', {key: member}, {('신대동','179'): [(key, member['aliases'])]})
    assert not c.parcel_matches(batch[0], '대덕구 신대동 179번지', {key: member, '2': member},
                                {('신대동','179'): [(key, member['aliases']), ('2', member['aliases'])]})


def test_agency_and_zone_number_are_exact():
    data = json.loads(c.regional.OUTPUT.read_text())
    bd = json.loads(c.city.OUTPUT.read_text())
    assert not c.known_zones(event(TITLE.replace('한솔마을1', '다른마을')), data, bd)
    assert not c.known_zones(event(agency='경기도 광명시'), data, bd)
    for code in ('A-190', 'BA-19', 'A-1'):
        assert not c.known_zones(event('특별정비구역(' + code + ') 지정', agency='경기도 안양시'), data, bd)
    assert '41173100006762' in c.known_zones(event('특별정비구역(A-19) 지정', agency='경기도 안양시'), data, bd)
    assert c.classify(TITLE + ' 공람') == 'notice'
    assert c.classify(TITLE + ' 변경') == 'change'


def test_pagination_and_repeated_or_damaged_page():
    def page(n):
        return ''.join(f"""<tr class="center"><td>2026-12-17</td>
              <td title="서울특별시 고시">번호</td><td><a href='gvGosiDet.jsp?seq={i}' title='재건축'></a></td></tr>"""
              for i in n).encode('cp949')
    pages = [page(range(100)), page([100])]
    assert len(list(c.pages(lambda url: pages.pop(0), c.NATIONAL))) == 101
    with pytest.raises(ValueError):
        list(c.pages(lambda url: page(range(100)), c.NATIONAL))
    with pytest.raises(ValueError):
        list(c.pages(lambda url: page([1]) + b'<tr class="center"></tr>', c.NATIONAL))


def test_shared_snapshot_rejects_unbound_or_nonofficial_notice(batch, tmp_path):
    c.collect()
    path = tmp_path / feed.FILE
    def verify():
        shared_data._validate_snapshot(tmp_path, {feed.FILE: [path.stat().st_size, 1]})
    verify()
    data = json.loads(path.read_text())
    data['records'][event()['url']]['url'] = 'https://invalid.example'
    path.write_text(json.dumps(data))
    with pytest.raises(shared_data.SharedDataError):
        verify()


def test_citywide_plan_does_not_hide_project_event(batch):
    batch[:] = [dict(event('분당 노후계획도시 31구역(샛별마을) 재건축사업 사업시행자 지정 고시'), date='2026-06-26')]
    assert c.collect()['linked'] == 1
    row = dict(ENTITY, apartmentId='41135100006209', legalDong='분당동', jibun='34')
    shown = dev.special_zone(row, DAY)
    assert shown['plan']['date'] > shown['latestNotice']['date']
    assert shown['latestNotice']['kind'] == 'trustee'


def test_scheduled_no_change_and_delayed_registration(batch, monkeypatch):
    now = c._now()
    run = c.collect()
    stamp = feed.revision()
    assert dt.datetime.fromisoformat(run['nextAt']) == now + dt.timedelta(hours=6)
    monkeypatch.setattr(c, '_now', lambda: now + c.INTERVAL)
    assert not c.collect()['published']
    assert feed.revision() == stamp
    assert 'designation' in dev.special_zone(ENTITY, DAY)
    monkeypatch.setattr(c, '_now', lambda: now + c.INTERVAL * 2)
    batch.append(event('분당 노후계획도시 37구역(한솔마을1) 사업시행자 지정 고시', 3))
    assert c.collect()['published']
    assert 'trustee' in dev.special_zone(ENTITY, DAY)


def test_same_publication_is_read_once_and_retained_as_source_alias(batch):
    batch[:] = [event(seq=10), event(seq=11)]
    run = c.collect()
    assert run['duplicates'] == 1
    assert len(feed.read(feed.revision())['byId'][ENTITY['apartmentId']]) == 1


def test_municipal_attachment_and_named_boundary_match():
    from io import BytesIO
    from zipfile import ZipFile
    from renewal_notice_documents import attachments, extract

    path = '/20261125/webcommon/mapboard/조서.hwpx'
    assert attachments(f"""download('/web/FileDownload.do', '{path}')""") == [path]
    doc = BytesIO()
    with ZipFile(doc, 'w') as book:
        book.writestr('Contents/section0.xml', '<section><p>목동6단지 아파트, 양천구 목동 911번지</p></section>')
    text = extract(doc.getvalue(), '.hwpx')
    notice = event('정비계획 결정(변경)', agency='서울특별시 양천구')
    member = dict(province='서울특별시', district='양천구', legalDong='목동')
    lots = {('목동', '911'): [('6', ['목동신시가지6'])]}
    assert c.parcel_matches(notice, text, {'6': member}, lots) == {'6': 'parcel'}
    assert not c.parcel_matches(notice, text.replace('911', '911-1'), {'6': member}, lots)
    notice = event('목동6단지 재건축 정비계획 결정', agency='서울특별시 양천구')
    assert c.parcel_matches(notice, '목동 911번지', {'6': member}, lots,
                            {'6': {'목동6단지'}}) == {'6': 'parcel'}
    assert not c.parcel_matches(notice, '목동 911번지', {'6': member}, lots,
                                {'6': {'목동16단지'}})

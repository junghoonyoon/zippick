import datetime as dt
import io
import json

import pytest
import apartment_development as development
import collect_bundang_zones as collector


DAY = dt.date(2026, 12, 17)


def lookup(apartment_id, lot, dong='정자동', day=DAY):
    entity = dict(apartmentId=apartment_id, province='경기도', district='성남분당구',
                  legalDong=dong, jibun=lot)
    return development.special_zone(entity, day)


def test_bundang_plan_and_review_do_not_become_designations():
    row = lookup('41135100006261', '102')
    assert row['number'] == '37' and row['plan']['number'] == '2026-171'
    assert row['separation']['url'].endswith('/386133')
    assert not {'pilot', 'review', 'designation', 'trustee'}.intersection(row)
    reviewed = lookup('41135100006260', '111')
    assert reviewed['number'] == '38' and 'review' in reviewed
    assert 'designation' not in reviewed and 'pilot' not in reviewed
    assert 'review' not in lookup('41135100006260', '111', day=dt.date(2026, 12, 10))
    assert not lookup('41135100006261', '102', day=dt.date(2026, 7, 22))
    assert lookup('41135100006268', '51', '수내동')['number'] == '33'


@pytest.mark.parametrize('key,lot,dong', [
    ('41135100050260', '112', '정자동'), ('41135100050261', '117', '정자동'),
    ('41135100006261', '111', '정자동'), ('41135100006261', '102', '수내동'),
    ('unknown', '102', '정자동')])
def test_exclusions_and_conflicts(key, lot, dong):
    assert lookup(key, lot, dong) is None


def test_rebuild_all_members_and_pilot_progress():
    data = json.loads(collector.OUTPUT.read_text())
    assert collector.bind(data['zones']) == data['members']
    for key, member in data['members'].items():
        assert lookup(key, member['jibun'], member['legalDong'])['number'] == member['zone']
    for key, dong, lot, zone in [('41135100006267', '수내동', '24', '32'),
                                  ('41135100006209', '분당동', '34', '31')]:
        record = lookup(key, lot, dong)
        assert record['number'] == zone
        assert record['pilot']['number'] == '2025-435'
        assert record['designation']['date'] < record['trustee']['date']


def test_optional_eum_requires_same_agency_date_and_title(monkeypatch):
    monkeypatch.setenv('EUM_API_ID', 'test')
    monkeypatch.setenv('EUM_API_KEY', 'test')
    events = [dict(date='2026-07-23', title='기본계획 변경'), dict(date='2026-07-23', title='기본계획')]
    xml = """<response><totalPage>1</totalPage><ArMap><AUTHOR>성남시</AUTHOR>
    <TITLE>기본계획 변경 [고시 2026.07.23]</TITLE><NTC_DATE>2026-07-23</NTC_DATE>
    <LINK>https://eum.go.kr/web/gs/gv/gvGosiDet.jsp?seq=123</LINK></ArMap></response>"""
    monkeypatch.setattr(collector.urllib.request, 'urlopen', lambda *a, **kw: io.BytesIO(xml.encode()))
    assert collector.eum_links(events) == 'checked'
    assert events[0]['eumUrl'].endswith('seq=123') and 'eumUrl' not in events[1]


def test_nearby_bundang_plan_counts_combined_zones_and_excludes_subject(monkeypatch):
    import living_area_metro as metro

    identity = dict(apartmentId='41135100006261', province='경기도', district='성남분당구',
                    legalDong='정자동', jibun='102')
    points = {
        '41135100006261': dict(latitude=37.368, longitude=127.118),  # 37
        '41135100006260': dict(latitude=37.369, longitude=127.118),  # 38
        '41135100006209': dict(latitude=37.370, longitude=127.118),  # 31
        '41135100006359': dict(latitude=37.367, longitude=127.118),  # 45
        '41135100006267': dict(latitude=37.388, longitude=127.118),  # outside 2 km
    }
    snapshot = json.loads(collector.OUTPUT.read_text())
    combined_member = next(aid for aid, member in snapshot['members'].items() if member['zone'] == 'S4')
    points[combined_member] = dict(latitude=37.370, longitude=127.119)
    monkeypatch.setattr(metro, '_bundang_member_points', lambda *args: points)

    center = points[identity['apartmentId']]
    result = metro.bundang_renewal_plan(identity, center, DAY)
    assert result['ownZone']['numbers'] == ['37']
    assert [zone['numbers'] for zone in result['nearby']] == [['38'], ['45'], ['31', 'S4']]
    assert result['countsByStage'] == {'planned': 1, 'review': 1, 'designation': 0, 'trustee': 1}
    assert all(0 < zone['distanceMeters'] <= 2000 and 'plannedHouseholds' not in zone
               for zone in result['nearby'])
    assert result['locatedZoneCount'] == 5
    assert result['totalZoneCount'] == 77
    previous = metro.bundang_renewal_plan(identity, center, dt.date(2026, 12, 14))
    assert previous['countsByStage']['review'] == 0
    assert previous['countsByStage']['planned'] == 2
    assert not metro.bundang_renewal_plan(identity, None, DAY)['nearby']
    assert metro.bundang_renewal_plan({**identity, 'district': '성남수정구'}, center, DAY) is None


def test_bundang_briefing_acknowledges_nearby_plan_without_making_up_score():
    import living_area_context as context

    summary = '주변에 특별정비계획에 포함된 구역이 여러 곳 있어요.'
    result = context.conclude({
        'renewalPlanArea': {'nearby': [{'id': 'bundang-plan:45'}], 'summary': summary},
        'planRating': {'subScores': {'housing': None, 'transport': 0}, 'score': None},
    }, {'name': '청솔9단지'})
    assert result['briefing']['reason'].startswith(summary)
    assert '주거환경 자료는 아직 없어요' not in result['briefing']['reason']
    assert result['planRating']['score'] is None
    assert '정비계획에 포함된 구역' in result['planRating']['missingReasons']['housing']


def test_map_draws_exact_member_parcels_and_keeps_plan_out_of_score(monkeypatch):
    from shapely.geometry import shape
    import living_area_context
    import living_area_map
    import living_area_metro as metro

    entity = dict(apartmentId='41135100006261', name='한솔4단지', province='경기도',
                  district='성남분당구', legalDong='정자동', jibun='102')
    source = metro.plan_parcels()
    keys = [entity['apartmentId'], '41135100006267', '41135100006260']
    points = {key: {field: source['members'][key][field] for field in ('latitude', 'longitude')}
              for key in keys}
    monkeypatch.setattr(metro, '_bundang_member_points', lambda *_: points)
    center = points[entity['apartmentId']]
    plan = metro.bundang_renewal_plan(entity, center, DAY)
    result = dict(apartmentId=entity['apartmentId'], modelVersion='living-area-v2-beta',
                  asOfDate=DAY.isoformat(), center=center, renewalPlanArea=plan,
                  planRating={'score': 2.3, 'subScores': {'housing': 2.3, 'transport': 0}})
    living_area_context.conclude(result, entity)
    assert result['planRating']['score'] == 2.3
    assert result['briefing']['planHeadline']
    assert '지정된 특별정비구역' in result['briefing']['reason']
    monkeypatch.setattr(metro, 'supported', lambda *_: False)
    mapped = living_area_map.map_context(entity, result)['renewalPlanArea']
    assert all(row['geometryBasis'] == 'member_parcels' for row in [mapped['ownZone'], *mapped['nearby']])
    assert shape(mapped['ownZone']['geometry']).equals(shape(source['members'][entity['apartmentId']]['geometry']))
    assert mapped['ownZone']['containsSubject']
    assert not any(row['id'] == mapped['ownZone']['id'] for row in mapped['nearby'])


def test_regional_plan_uses_same_map_data():
    import living_area_metro as metro
    key = '41173100006762'
    row = metro.plan_parcels()['members'][key]
    entity = dict(apartmentId=key, province='경기도', district='안양동안구', legalDong='호계동', jibun='1121')
    result = metro.regional_renewal_plan(entity, row, DAY)
    assert result['ownZone']['numbers'] == ['A-19']
    assert result['ownZone']['stage'] == 'designation'
    assert result['ownZone']['containsSubject']
    assert result['nearby']
    assert not any(neighbor['id'] == result['ownZone']['id'] for neighbor in result['nearby'])

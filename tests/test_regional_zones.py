import datetime as dt
import json
import re
import subprocess

import pytest

import apartment_development as development
import apartment_zone_evidence as evidence
import collect_regional_zones as collector

DAY = dt.date(2026, 12, 17)


def test_public_index_and_registry_round_trip():
    snapshot = json.loads(collector.OUTPUT.read_text())
    assert collector.compile_snapshot(snapshot['noticeIndex'], snapshot['checkedAt']) == snapshot
    for key, member in snapshot['members'].items():
        province, district, dong, lot = member['address'].split()
        row = dict(apartmentId=key, province=province, district=district, legalDong=dong, jibun=lot)
        result = development.special_zone(row, DAY)
        assert result['name'] == member['name']
        for field in ('province', 'district', 'legalDong', 'jibun', 'apartmentId', 'sectionIdentity'):
            assert development.special_zone({**row, field: 'different'}, DAY) is None
    with pytest.raises(KeyError):
        collector.compile_snapshot([], snapshot['checkedAt'])


def test_pilot_and_hearing_never_imply_designation():
    row = dict(apartmentId='41173100006762', province='경기도', district='안양동안구', legalDong='호계동', jibun='1121')
    assert development.special_zone(row, dt.date(2024, 11, 26)) is None
    early = development.special_zone(row, dt.date(2026, 9, 17))
    assert 'pilot' in early and 'designation' not in early
    assert development.special_zone(row, DAY)['designation']['number'].endswith('제2026-180호')
    g = development.special_zone(dict(apartmentId='41287100050174', province='경기도', district='고양일산서구',
                                     legalDong='일산동', jibun='1077'), DAY)
    assert 'hearing' in g and 'pilot' in g and 'designation' not in g


def test_designated_zones_render_dated_reconstruction_steps():
    from future_transformation import registry_entity

    for key, step, day in [
        ('41173100006779', '정비구역 지정', '2026-09-18'),
        ('41410100007562', '사업시행자 지정', '2026-03-27'),
        ('41135200006309', '사업시행자 지정', '2026-06-29'),
    ]:
        entity = registry_entity(key) or development.zone_only_entities()[key]
        result = development.for_apartment(entity, day=DAY)
        project, = result['projects']
        assert result['status'] == 'confirmed'
        assert project['stageLabel'] == step and project['stageAsOf'] == day
        assert any(event['stageLabel'] == '정비구역 지정' for event in project['stageHistory'])
        assert not development.for_apartment({**entity, 'jibun': '0'}, day=DAY).get('specialZone')


def test_planning_group_does_not_join_adjacent_lot_or_wrong_phase():
    area = dict(type='special_planning_zone', name='하안1·2 특별계획구역', verified=True)
    info = dict(areas=[area], groupParcels=['4121010300106820000', '4121010300106810000'])
    row = dict(legalDong='하안동', jibun='681', projectType='reconstruction', name='하안주공1·2단지')
    entity = dict(legalDong='하안동', jibun='682')
    assert evidence.joint_project(info, row, entity)
    assert not evidence.joint_project(info, row, dict(entity, jibun='683'))
    assert not evidence.joint_project(info, dict(row, name='하안주공10·11단지'), entity)
    assert not evidence.joint_project({}, row, entity)


def test_existing_verified_membership_is_used_with_or_without_center(monkeypatch):
    import redevelopment_planning_import as importer
    import real_estate_search
    path = collector.MASTER.parent / 'redevelopment_planning/haan4.json'
    data = json.loads(path.read_text())
    snapshot = importer.compile_snapshot(data)
    entity = next(e for e in real_estate_search.APARTMENT_MASTER if e.get('apartmentId') == '41210100007468')
    monkeypatch.setattr(evidence, 'for_apartment', lambda e, day: evidence.from_snapshot(e, day, snapshot))
    for center in (None, {'latitude': 37.47, 'longitude': 126.88}):
        result = development.for_apartment(entity, day=DAY, center=center)
        assert result['rating']['stageLabel'] == '사업시행자 지정'
        assert result['projects'][0]['matchMethod'] == 'verified_planning_membership'
    assert not evidence.from_snapshot(entity, DAY, snapshot, stale=True).get('project')
    assert not evidence.from_snapshot(dict(entity, jibun='650'), DAY, snapshot).get('project')


def test_zone_only_does_not_enter_price_catalogue():
    import real_estate_search
    rows = development.zone_suggestions('둔산동크로바', '서구')
    assert len(rows) == 1 and rows[0]['zoneOnly']
    assert rows[0]['apartmentId'] not in {x.get('apartmentId') for x in real_estate_search.APARTMENT_MASTER}
    assert not development.zone_suggestions('둔산동크로바', '광명시')


def test_renderer_distinguishes_area_kind_and_rejects_wrong_address():
    page = (collector.MASTER.parents[1] / '앱화면/real-estate-search.html').read_text()
    render = re.search(r'    function zippickSpecialZoneHtml\(.*?\n    \}', page, re.S).group()
    js = render + r"""
const assert = require('node:assert/strict');
const esc = String;
const own = {apartmentId:'100', identity:{district:'구',jibun:'23'}, specialZone:{
  kind:'regional', name:'지역 A구역',pilot:{date:'2024-01-01',url:'https://evil.test/'}}};
const item = {apartmentId:'100', jibun:'23', futureTransformation:{ownDevelopment:own}};
assert.equal(zippickSpecialZoneHtml({...item, jibun:'24'}),'');
assert.match(zippickSpecialZoneHtml(item), /선도지구/);
assert.doesNotMatch(zippickSpecialZoneHtml(item), /evil/);
own.specialZone.designation={date:'2025-01-01',url:'https://www.eum.go.kr/notice'};
assert.match(zippickSpecialZoneHtml(item), /특별정비구역.*[\s\S]*구역 지정 고시/);
delete own.specialZone;
own.planningZones={areas:[{type:'special_planning_zone',verified:true,name:'계획1',date:'2026'}]};
assert.match(zippickSpecialZoneHtml(item), /별도 절차/);
"""
    subprocess.run(['node', '-e', js], check=True)

import datetime as dt
import json

import pytest

import apartment_development as dev
import living_area_metro as metro
import living_area_plan_rating as policy


DAY = dt.date(2026, 12, 18)


def test_bundang_pilot_notice_preserves_later_milestones_for_neighbors(monkeypatch):
    data = json.loads(dev.BUNDANG_ZONES.read_text())
    key, member = next((key, m) for key, m in data['members'].items() if m['zone'] == '31')
    neighbor = dict(apartmentId=key, province='경기도', district='성남분당구',
                    legalDong=member['legalDong'], jibun=member['jibun'])
    hansol = dict(apartmentId='41135100006261', province='경기도', district='성남분당구',
                  legalDong='정자동', jibun='102')
    point = dict(latitude=37.368, longitude=127.118)
    notice = dict(data['pilot'], kind='pilot', method='zone')
    feed = dict(status='ready', publishedAt=DAY.isoformat(), members={key: neighbor}, byId={key: [notice]})
    monkeypatch.setattr(metro.renewal_notices, 'read', lambda stamp: feed)
    monkeypatch.setattr(metro, '_bundang_member_points', lambda *args: {key: point})
    plan = metro.bundang_renewal_plan(hansol, point, DAY)
    assert plan['ownZone']['numbers'] == ['37']
    assert len(plan['nearby']) == 1
    project = plan['nearby'][0]
    assert set(project['numbers']) == {'31', 'S4'}
    assert project['stage'] == 'trustee'
    assert project['sourceUrl'] == data['zones']['31']['trustee']['url']


def test_hansol_nearby_counts_joint_notice_once_and_excludes_own(monkeypatch):
    identity = dict(apartmentId='41135100006261', province='경기도', district='성남분당구',
                    legalDong='정자동', jibun='102')
    members = json.loads(dev.BUNDANG_ZONES.read_text())['members']
    points = {key: dict(latitude=37.368, longitude=127.118) for key, row in members.items()
              if row['zone'] in ('37', '38', '31', 'S4', '45')}
    monkeypatch.setattr(metro, '_bundang_member_points', lambda *args: points)
    plan = metro.bundang_renewal_plan(identity, points[identity['apartmentId']], DAY)
    duplicate = dict(id='seongnam:bundang-31-s4', name='샛별', projectType='reconstruction',
                     stage='designated', plannedHouseholds=5050, distanceMeters=300)
    result = dict(renewalPlanArea=plan, displayProjects=[duplicate])
    rating = policy.calculate(policy.rating_projects(result, identity), {}, DAY)
    rows = rating['components']['housing']['inputs']
    assert len(rows) == 3
    assert {r['projectId'] for r in rows} == {z['id'] for z in plan['nearby']}
    assert all(r['scaleSourceUrl'] for r in rows)
    assert sorted(r['stageCoefficient'] for r in rows) == [.1, .15, .2]
    assert [r['plannedHouseholds'] for r in rows if r['plannedHouseholds']] == [5050]
    assert rating['components']['housing']['areaOnlyProjectCount'] == 2
    assert rating['subScores']['housing'] > 0
    assert rating['subScores']['transport'] is None and rating['score'] is None


@pytest.mark.parametrize('distance,stage,scale,eligible', [
    (2000, 'pilot', {'siteAreaM2': 300000}, True),
    (2001, 'review', {'siteAreaM2': 300000}, False),
    (50, 'withdrawal', {'plannedHouseholds': 4000}, False),
    (50, 'designation', {'existingHomes': 4000}, False),
    (50, 'trustee', {'plannedHouseholds': 4000, 'siteAreaM2': 800000}, True),
])
def test_special_project_gates(distance, stage, scale, eligible):
    group = dict(id='r', memberIds=['a'], stage=stage, stageLabel=stage, distanceMeters=distance,
                 scale=scale, name='area')
    plan = dict(nearby=[group, group])
    result = dict(renewalPlanArea=plan)
    projects = policy.rating_projects(result, dict(apartmentId='b'))
    rating = policy.calculate(projects, {}, DAY)
    assert (rating['subScores']['housing'] is not None) == eligible
    if eligible:
        assert rating['components']['housing']['projectCount'] == 1
        if stage == 'trustee':
            row = rating['components']['housing']['inputs'][0]
            assert row['householdEquivalent'] == 4000 and row['stageCoefficient'] == .2
    assert not policy.rating_projects(result, dict(apartmentId='a'))


def test_official_scale_registry_and_latest_notice():
    registry = json.loads(dev.REGIONAL_ZONES.read_text())
    scales = json.loads(metro.SCALES.read_text())
    for name, zone in registry['zones'].items():
        scale = metro._reviewed_scale(scales, name, zone, DAY)
        assert scale and scale['url'].startswith('https://')
        assert scale['existingHomes'] == sum(m['households'] for m in registry['members'].values()
                                              if m['name'] == name)
        assert scale.get('plannedHouseholds', 0) > 0 or scale.get('siteAreaM2', 0) > 0
    name = '일산 백송마을 1·2·3·5단지'
    zone = registry['zones'][name]
    assert metro._reviewed_scale(scales, name, zone, DAY)['plannedHouseholds'] == 3675
    assert metro._reviewed_scale(scales, name, zone, dt.date(2026, 12, 17))['siteAreaM2'] == 157742.3
    for event in [dict(withdrawal=dict(date='2026-12-19')),
                  dict(latestNotice=dict(kind='change', date='2026-12-19'))]:
        assert metro._reviewed_scale(scales, name, event, dt.date(2026, 12, 20)) is None


def test_bound_parcel_precedes_primary_only_geocoding(monkeypatch):
    import shared_data
    key = '41135200006250'
    identity = dict(apartmentId=key, name='느티마을경남', province='경기도',
                    district='성남분당구', legalDong='정자동', jibun='29')
    monkeypatch.setattr(metro, 'audited_center', lambda *args: None)
    monkeypatch.setattr(metro, 'shared_station_center', lambda *args: None)
    monkeypatch.setattr(metro, '_center', lambda *args: pytest.fail('must not geocode a verified parcel'))
    expected = metro.renewal_member_center(identity, DAY)
    assert expected and expected['coordinateBasis'] == 'member_parcel_reference'
    for replica in [True, False]:
        monkeypatch.setattr(shared_data, 'read_only', lambda: replica)
        assert metro.center_for(identity, DAY) == expected
    assert metro.renewal_member_center(dict(identity, jibun='30'), DAY) is None


def test_standalone_renewal_report_shows_shared_rating():
    import re
    import subprocess
    from pathlib import Path

    html = (Path(__file__).resolve().parents[1] / '앱화면/real-estate-search.html').read_text()
    functions = '\n'.join(re.search(r'    function ' + name + r'\(.*?\n    \}', html, re.S).group()
                          for name in ('zippickLifestyleChangeHtml', 'zippickLifestylePlanRating',
                                       'zippickLifestyleChangeRatingData', 'zippickLifestyleChangeRatingView',
                                       'zippickSectionRatingHtml', 'zippickSectionRatingData'))
    js = functions + r"""
const assert = require('node:assert/strict');
const esc = value=>String(value??'');
const zippickFutureSourceIsOfficial=()=>false, zippickReportMapHtml=()=>'',
    zippickReviewRailReferences=()=>[], zippickLivingTransportHtml=()=>'',
    zippickFutureSourceLink=()=>'', zippickLivingProjectSourceUrl=()=>'';
const planRating={version:'living-area-plan-v10-beta',score:3.3,status:'ready',
    components:{},subScores:{housing:3.3,transport:0}};
const futureTransformation={modelVersion:'living-area-v2-beta',status:'insufficient_data',planRating};
const item={futureTransformation,reportScope:'renewal_only'};
const output=zippickLifestyleChangeHtml(item);
assert.match(output,/생활권 변화<\/span>.*zpr-section-rating/);
assert.match(output,/3.3\/5/);
assert.match(zippickLifestyleChangeHtml({futureTransformation}),/data-zpr-step="생활권 변화"/);
"""
    subprocess.run(['node', '-e', js], check=True)

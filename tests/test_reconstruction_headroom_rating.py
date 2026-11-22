"""Regression: a real site comparison must not disappear due to age/count scope."""
import copy
import json
from concurrent.futures import Future

import pytest
import apartment_reconstruction as r
import reconstruction_refresh as refresh
from test_apartment_reconstruction import DAY, ENTITY, entry, context, ordinance_context
from test_reconstruction_report import HARNESS, NAMES
from test_report_loading import run_js
from test_report_renewal_titles import renewal_run


@pytest.mark.parametrize('age', [None, '2020-01-01', '2000-11-07', '1995-06-12'])
@pytest.mark.parametrize('ceiling,points', [(250, 5), (175, 3), (160, 1), (150, 1)])
def test_every_age_uses_same_observed_comparison(age, ceiling, points, monkeypatch):
    monkeypatch.setattr(r.reconstruction_project_plans, 'for_apartment', lambda *a, **k: {})
    model = r.analyze({**ENTITY, 'approvedAt': age}, entry(), context(kind="approved_plan", floorAreaRatio=ceiling), day=DAY)
    assert 'rating' not in model['feasibility']
    assert model['feasibility']['comparison']['referenceFloorAreaRatio']==ceiling
    assert model['feasibility']['financialStatus'] == 'not_assessed'


def test_different_household_scope_needs_exact_name_parcel_and_independent_land_area(monkeypatch):
    monkeypatch.setattr(r.reconstruction_project_plans, 'for_apartment', lambda *a, **k: {})
    c = ordinance_context(parcelAreaSqm=40000, zoneAreaSqm=40000)
    e = entry(hhldCnt=2303)
    model = r.analyze(ENTITY, e, c, day=DAY)
    assert model['profile']['households'] == 2303
    assert ENTITY['households'] == 884
    assert 'rating' not in model['feasibility']
    for bad in (ordinance_context(), {}, ordinance_context(checkedAt='2020-01-01')):
        assert r.analyze(ENTITY, e, bad, day=DAY)['status'] == 'identity_unverified'
    for patch in ({'bldNm': '다른단지'}, {'bldNm': '예시아파트2단지'}, {'ji': '0009'}):
        assert r.analyze(ENTITY, entry(hhldCnt=2303, **patch), c, day=DAY)['status'] == 'identity_unverified'
    duplicate = copy.deepcopy(e)
    duplicate['snapshot']['records'] *= 2
    duplicate['snapshot']['totalCount'] = 2
    assert r.analyze(ENTITY, duplicate, c, day=DAY)['status'] == 'identity_unverified'


def test_unknown_or_failed_source_never_receives_a_score(monkeypatch):
    monkeypatch.setattr(r.reconstruction_project_plans, 'for_apartment', lambda *a, **k: {})
    for e,c in ((entry(vlRat=0), context()), (entry(), {}),
                (entry(), context(checkedAt='2020-01-01'))):
        assert 'rating' not in r.analyze(ENTITY, e, c, day=DAY)['feasibility']


def test_header_shows_shared_density_rating_and_preserves_official_stage(monkeypatch):
    monkeypatch.setattr(r.reconstruction_project_plans, 'for_apartment', lambda *a, **k: {})
    f = r.analyze(ENTITY, entry(), context(kind='approved_plan'), day=DAY)['feasibility']
    # Include the real section header functions along with the existing report harness.
    from test_report_renewal_titles import DEVELOPMENT_FUNCTIONS
    DEVELOPMENT_FUNCTIONS.extend(['zippickSectionRatingData', 'zippickSectionRatingHtml'])
    try:
        renewal_run('const f=' + json.dumps(f, ensure_ascii=False) + r''';
const item=oldApartment();
item.reconstructionConditions={version:'reconstruction-conditions-v1',apartmentId:item.apartmentId,
 identity:{legalDong:item.legalDong,jibun:item.jibun},status:'reference_partial',feasibility:f};
assert.ok(zippickSectionRatingData(item,'단지 변화')?.points==null);
assert.equal(zippickSectionRatingHtml(item,'단지 변화'),'');
attach(item);assert.equal(zippickSectionRatingData(item,'단지 변화').points,2.5);
item.reconstructionConditions.status='stale';delete item.futureTransformation;
assert.ok(zippickSectionRatingData(item,'단지 변화')?.points==null);
''')
    finally:
        del DEVELOPMENT_FUNCTIONS[-2:]


def test_verified_snapshot_finishes_even_when_production_explanation_uses_old_policy(monkeypatch):
    local = {'status': 'reference_partial', 'feasibility': {'status': 'conditional', 'rating': {'points': 1}}}
    remote = {'status': 'reference_partial', 'feasibility': {'status': 'not_assessed'}}
    job = Future()
    job.set_result({'status': 'ready'})
    monkeypatch.setattr(refresh, '_SYNC_JOB', job)
    monkeypatch.setattr(refresh.shared_data, 'read_only', lambda: True)
    monkeypatch.setattr(refresh, '_request_primary', lambda entity: remote)
    monkeypatch.setattr(r, 'confirm_primary_snapshot', lambda *args: False)
    monkeypatch.setattr(r, 'analyze', lambda *args: local)
    assert refresh.refresh(ENTITY) == local
    assert refresh._SYNC_JOB is None


def test_haengdang_hanjin_real_source_regression_for_59_84_59(monkeypatch):
    from pathlib import Path
    import datetime as dt
    fixture = json.loads((Path(__file__).parent / 'fixtures/haengdang_hanjin_reconstruction_20261115.json').read_text())
    monkeypatch.setattr(r.reconstruction_project_plans, 'for_apartment', lambda *a, **k: {})
    results = [r.analyze({**fixture['entity'], 'areaLabel': area}, fixture['entry'], fixture['context'],
                         day=dt.date(2026, 11, 15)) for area in ('59', '84', '59')]
    assert results[0] == results[1] == results[2]
    model = results[0]
    assert model['profile']['floorAreaRatio'] == 294.6
    assert model['profile']['households'] == 2303
    assert model['profile']['householdScopeDiffers'] is True
    assert 'rating' not in model['feasibility']
    assert model['feasibility']['status'] == 'unknown'
    assert model['feasibility']['comparison'] is None
    assert [row['status'] for row in model['reliefReview']['rows']] == ['unverified', 'not_applicable', 'not_applicable', 'unverified']

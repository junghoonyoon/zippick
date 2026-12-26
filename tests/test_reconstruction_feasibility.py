"""Business-condition conclusions use shared facts without inventing returns."""
import pytest

import apartment_reconstruction as r
from test_apartment_reconstruction import DAY, ENTITY, context, entry, ordinance_context
from test_reconstruction_report import HARNESS, NAMES
from test_report_loading import run_js
from test_report_renewal_titles import renewal_run


@pytest.fixture(autouse=True)
def plan_source(monkeypatch, tmp_path):
    monkeypatch.setattr(r.shared_data, 'cache_path', lambda name: tmp_path / name)
    monkeypatch.setattr(r.reconstruction_project_plans, 'for_apartment', lambda *a, **k: {'status': 'not_found'})


def analyze(**kwargs):
    return r.analyze(ENTITY, kwargs.pop('entry', entry()), kwargs.pop('context', context(kind='approved_plan')), day=DAY, **kwargs)


@pytest.mark.parametrize('ceiling,direction', [(250, 'favorable'), (175, 'limited'), (160, 'unfavorable'), (150, 'unfavorable')])
def test_good_small_and_no_capacity_are_explained_without_financial_score(ceiling, direction):
    model = analyze(context=context(kind='approved_plan', floorAreaRatio=ceiling))
    f = model['feasibility']
    assert f['direction'] == 'not_assessed'
    assert f['comparison']['relationship']==('higher_reference' if ceiling>160 else 'lower_reference' if ceiling<160 else 'equal')
    assert f['status'] == 'assessed'
    assert f['comparison']['differencePp'] == ceiling - 160
    assert f['financialStatus'] == 'not_assessed'
    assert '확인된 기준의 용적률' in f['headline']
    assert '공사비' in f['financialLimitation']
    assert not {'score', 'probability', 'profit', 'generalSaleHouseholds'}.intersection(f)
    assert '불가능' not in f['headline'] + f['reason']


def test_exact_plan_is_a_conditional_direction_even_with_different_boundary(monkeypatch):
    plan = {'status': 'ready', 'apartmentId': ENTITY['apartmentId'],
            'identityMatch': 'district_dong_parcel_and_name', 'plannedFloorAreaRatio': 249.99,
            'plannedHouseholds': 1126, 'projectAreaSqm': 63257}
    monkeypatch.setattr(r.reconstruction_project_plans, 'for_apartment', lambda *a, **k: plan)
    f = analyze(context={})['feasibility']
    assert f['direction'] == 'not_assessed'
    assert f['status'] == 'conditional'
    assert '땅 범위' in f['headline'] and '확인되지' in f['headline']
    assert f['comparison']['differencePp'] is None
    assert f['comparison']['siteScopeVerified'] is False
    assert '범위가 다를 수 있어' in f['scopeNote']
    assert not {'householdIncrease', 'additionalFloorAreaSqm', 'generalSaleHouseholds'}.intersection(f)
    # No new designation or profit is invented from an exact-name plan.
    assert 'stage' not in f


@pytest.mark.parametrize('patch', [{'status': 'stale'}, {'status': 'ambiguous'},
                                  {'apartmentId': 'another'}, {'identityMatch': 'name_only'},
                                  {'plannedFloorAreaRatio': 0}])
def test_bad_plan_cannot_create_a_favorable_verdict(monkeypatch, patch):
    plan = {'status': 'ready', 'apartmentId': ENTITY['apartmentId'],
            'identityMatch': 'district_dong_parcel_and_name', 'plannedFloorAreaRatio': 250, **patch}
    monkeypatch.setattr(r.reconstruction_project_plans, 'for_apartment', lambda *a, **k: plan)
    assert analyze(context={})['feasibility']['direction'] == 'not_assessed'


def test_parcel_is_explicitly_conditional_and_plan_takes_precedence(monkeypatch):
    f = analyze(context=ordinance_context())['feasibility']
    assert f['status'] == 'unknown'
    assert f['comparison'] is None
    assert 'rating' not in f
    assert f['reliefRequired'] is True
    monkeypatch.setattr(r.reconstruction_project_plans, 'for_apartment', lambda *a, **k: {
        'status': 'ready', 'apartmentId': ENTITY['apartmentId'],
        'identityMatch': 'district_dong_parcel_and_name', 'plannedFloorAreaRatio': 160})
    f = analyze(context=ordinance_context())['feasibility']
    assert f['basisKind'] == 'project_plan'
    assert f['direction'] == 'not_assessed'


def test_zero_stale_or_failed_building_source_does_not_become_a_bad_or_good_verdict():
    for value in [None, 0, -1, 'NaN', 'Infinity']:
        assert analyze(entry=entry(vlRat=value))['feasibility']['direction'] == 'not_assessed'
    for change in ['old', 'failed']:
        e = entry()
        if change == 'old':
            e['snapshot']['fetchedAt'] = '2020-01-01'
        else:
            e['lastError'] = {'status': 'connection_error'}
        f = analyze(entry=e)['feasibility']
        assert f['direction'] == 'not_assessed'
        assert f['status'] == 'unavailable'


def test_building_coverage_age_and_household_counts_do_not_manufacture_profitability():
    low = analyze(entry=entry(bcRat=5, archArea=2000))['feasibility']
    high = analyze(entry=entry(bcRat=50, archArea=20000))['feasibility']
    assert low == high
    assert analyze(context={})['feasibility']['direction'] == 'not_assessed'
    young = r.analyze({**ENTITY, 'approvedAt': '2020-01-01'}, entry(), context(kind='approved_plan'), day=DAY)
    assert young['feasibility']['status'] == 'assessed'
    assert 'rating' not in young['feasibility']


def test_verified_active_plan_is_not_hidden_just_because_the_master_is_under_thirty(monkeypatch):
    monkeypatch.setattr(r.reconstruction_project_plans,'for_apartment',lambda *a,**k:{
        'status':'ready','apartmentId':ENTITY['apartmentId'],'identityMatch':'district_dong_parcel_and_name',
        'plannedFloorAreaRatio':250,'stageLabel':'조합설립인가'})
    model=r.analyze({**ENTITY,'approvedAt':'1999-01-01'},entry(),{},day=DAY)
    assert model['projectPlan']['stageLabel'] == '조합설립인가'
    assert model['feasibility']['status'] == 'conditional'
    assert model['feasibility']['comparison']['referenceFloorAreaRatio'] == 250
    assert model['feasibility']['comparison']['siteScopeVerified'] is False


@pytest.mark.parametrize('households_match', [True, False])
def test_missing_recap_can_only_use_published_before_after_density_with_matching_households(monkeypatch, households_match):
    monkeypatch.setattr(r.reconstruction_project_plans,'for_apartment',lambda *a,**k:{
        'status':'ready','apartmentId':ENTITY['apartmentId'],'identityMatch':'district_dong_parcel_and_name',
        'plannedFloorAreaRatio':250,'existingFloorAreaRatio':160,'subjectHouseholdsMatch':households_match,
        'sourceDate':'2026-09-30','sourceUrl':'https://www.gg.go.kr/plan','stageLabel':'추진위원회승인'})
    model=r.analyze(ENTITY,{'status':'no_records'}, {},day=DAY)
    f=model['feasibility']
    assert f['direction'] == 'not_assessed'
    if households_match:
        assert f['status'] == 'conditional'
        assert f['comparison']['currentSource'] == 'official_project_inventory'
        assert f['comparison']['differencePp'] is None
        assert '통계' in f['scopeNote']
        assert model['profile'].get('floorAreaRatio') is None
    else:
        assert f['comparison'] is None


def test_all_existing_attach_consumers_receive_identical_analysis_for_each_area():
    # analyze() is the one path reused by candidate, location, report, and refresh APIs.
    model = analyze()
    for area in [59, 84, 59.87]:
        other = r.analyze({**ENTITY, 'areaLabel': str(area)}, entry(), context(kind='approved_plan'), day=DAY)
        assert other == model


def test_actual_render_and_failed_refresh_never_keep_a_positive_conclusion():
    import json
    f = analyze()['feasibility']
    run_js(NAMES, HARNESS + 'const f=' + json.dumps(f, ensure_ascii=False) + ';' + r'''
item.reconstructionConditions=model({status:'ready', feasibility:f});
const html=zippickReconstructionHtml(item);
const headline=f.headline;
assert.ok(html.includes(headline));assert.ok(html.includes(f.financialLimitation));
assert.ok(html.indexOf(headline)<html.indexOf('160%'));
assert.match(html,/건폐율<\/th><td>18%<\/td><td>건물의 대지 점유 비율/);
for(const status of ['stale','connection_error','loading']) {
 item.reconstructionConditions.status=status;
 assert.ok(!zippickReconstructionHtml(item).includes(headline));
}
''')


def test_stage_and_feasibility_share_a_heading_while_scores_and_order_are_preserved():
    import json
    f = analyze()['feasibility']
    renewal_run('const f=' + json.dumps(f, ensure_ascii=False) + ';' + r'''
const item=attach(oldApartment());const original=verdict(item), before=zippickDevelopmentHtml(item);
item.reconstructionConditions={version:'reconstruction-conditions-v1',apartmentId:item.apartmentId,
 identity:{legalDong:item.legalDong,jibun:item.jibun},status:'ready',profile:{},feasibility:f};
const after=verdict(item), html=zippickDevelopmentHtml(item);
for(const key of ['tone','stars','scores','priceTitle','price','reason']) assert.deepEqual(after[key],original[key]);
assert.match(after.reviewHeadline,/재건축|추진위원회/);
assert.doesNotMatch(after.summary,/사업성에 유리|사업성에 불리/);assert.equal(after.propertyHeading,original.propertyHeading);
assert.ok(!after.summary.includes(f.financialLimitation));
assert.match(html,/추진위원회승인/);
assert.doesNotMatch(html,/사업성에 유리|사업성에 불리/);
assert.equal(html.split('단지 변화 별점 기준').length, before.split('단지 변화 별점 기준').length);
assert.ok(html.includes('단지 변화 별점 기준'));
assert.doesNotMatch(html,/리모델링 평가|재건축·리모델링 AI 비교/);
// Remodeling and terminal projects cannot inherit a reconstruction business conclusion.
item.futureTransformation.ownDevelopment.rating.projectType='remodeling';
assert.equal(zippickReconstructionFeasibility(item),null);
item.futureTransformation.ownDevelopment.rating.projectType='reconstruction';
item.futureTransformation.ownDevelopment.status='completed_or_cancelled';
assert.equal(zippickReconstructionFeasibility(item),null);
''')

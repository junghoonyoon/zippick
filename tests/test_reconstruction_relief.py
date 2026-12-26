"""Actual relief decisions, reference-only ceilings and full-site screening."""
import copy
import datetime as dt
import json
from pathlib import Path

import pytest
import apartment_reconstruction as r
import reconstruction_relief as policy
from test_apartment_reconstruction import ENTITY, entry, context, ordinance_context
from test_reconstruction_report import HARNESS, NAMES
from test_report_loading import run_js
from test_report_renewal_titles import renewal_run, DEVELOPMENT_FUNCTIONS

DAY = dt.date(2026, 11, 15)


@pytest.fixture(autouse=True)
def no_project(monkeypatch):
    monkeypatch.setattr(r.reconstruction_project_plans, 'for_apartment', lambda *a, **k: {'status':'not_found'})


def decision_context(scheme='reconstruction_300', far=300):
    return {'identity':dict(ENTITY), 'reliefApplications': {scheme: {
        'scheme':scheme, 'status':'applied', 'floorAreaRatio':far,
        'landAreaSqm':40000, 'siteScopeVerified':True, 'conditionsVerified':True,
        'decisionNumber':'격리-시험-고시-1', 'decisionDate':'2026-11-14',
        'checkedAt':DAY.isoformat(), 'legalBasis':'격리 시험용 결정 근거',
        'reason':'단지 전체에 적용되는 고시를 확인한 격리 시험 자료예요.',
        'sourceUrl':'https://urban.seoul.go.kr/test-only-decision', 'inForce':True}}}


def analyze(c=None, e=None, entity=None):
    return r.analyze(entity or ENTITY, e or entry(), c or {}, day=DAY)


@pytest.mark.parametrize('c', [{}, context(), ordinance_context(), ordinance_context(floorAreaRatio=300), ordinance_context(floorAreaRatio=500)])
def test_no_general_ceiling_even_300_or_500_can_create_a_verdict_or_score(c):
    m=analyze(c)
    assert m['feasibility']['direction']=='not_assessed'
    assert 'rating' not in m['feasibility']
    assert m['summary']==''
    assert len(m['reliefReview']['rows'])==4


@pytest.mark.parametrize('scheme,far,score', [('reconstruction_300',300,5), ('station_activation_500',500,5),
                                           ('reconstruction_300',175,3), ('reconstruction_300',150,1)])
def test_only_actual_current_site_decision_supplies_the_score(scheme,far,score):
    m=analyze(decision_context(scheme,far))
    assert m['feasibility']['basisKind']=='verified_relief'
    assert 'rating' not in m['feasibility']
    assert m['feasibility']['direction']=='not_assessed'
    assert m['feasibility']['comparison']['referenceFloorAreaRatio']==far
    assert m['feasibility']['comparison']['siteScopeVerified'] is True
    assert m['reliefReview']['selectedDecision']['decisionNumber']=='격리-시험-고시-1'


@pytest.mark.parametrize('patch', [{'siteScopeVerified':False}, {'landAreaSqm':30000},
    {'conditionsVerified':False}, {'decisionNumber':''}, {'legalBasis':''}, {'reason':''},
    {'sourceUrl':'https://example.com/decision'}, {'inForce':False}, {'lastError':{}},
    {'floorAreaRatio':0}, {'floorAreaRatio':True}, {'checkedAt':'2020-01-01'},
    {'decisionDate':'2027-01-01'}, {'expiresAt':'2026-11-14'}, {'status':'proposed'}])
def test_bad_or_proposed_decision_does_not_become_actual_relief(patch):
    c=decision_context();c['reliefApplications']['reconstruction_300'].update(patch)
    if patch == {'lastError':{}}:
        c['reliefApplications']['reconstruction_300']['lastError']={'status':'connection_error'}
    assert 'rating' not in analyze(c)['feasibility']


@pytest.mark.parametrize('field', ['apartmentId','province','district','legalDong','jibun','cortarNo'])
def test_same_name_different_identity_cannot_reuse_a_relief_decision(field):
    c=decision_context();c['identity'][field]='다른 값'
    assert 'rating' not in analyze(c)['feasibility']


def test_later_decision_replaces_older_one_but_equal_date_conflict_is_not_a_maximum():
    c=decision_context();other=decision_context('station_activation_500',500)
    c['reliefApplications'].update(other['reliefApplications'])
    assert analyze(c)['reliefReview']['status']=='conflict'
    assert 'rating' not in analyze(c)['feasibility']
    c['reliefApplications']['station_activation_500']['decisionDate']='2026-11-15'
    assert analyze(c)['feasibility']['comparison']['referenceFloorAreaRatio']==500
    c['basis']=context(kind='approved_plan')['basis']
    assert 'rating' not in analyze(c)['feasibility']


def test_current_whole_site_area_has_strict_scope_and_does_not_rule_out_other_programmes():
    m=analyze()
    rows={row['scheme']:row for row in m['reliefReview']['rows']}
    assert rows['station_longlease_500']['status']=='not_applicable'
    assert rows['station_activation_500']['status']=='unverified'
    assert rows['reconstruction_300']['status']=='unverified'
    assert '현재 단지 전체' in rows['station_longlease_500']['reason']
    # Exactly 30,000 m² is within the committee exception size, not automatic eligibility.
    e=entry(platArea=30000, vlRat=160, vlRatEstmTotArea=48000, archArea=5400)
    assert next(row for row in analyze(e=e)['reliefReview']['rows'] if row['scheme']=='station_longlease_500')['status']=='unverified'
    bad=entry();bad['lastError']={'status':'connection_error'}
    assert all(row['status']=='unverified' for row in analyze(e=bad)['reliefReview']['rows'])


def test_outside_seoul_is_not_given_seoul_300_or_500_and_failed_proofs_stay_unknown():
    m=analyze(entity={**ENTITY,'province':'경기도'})
    assert all(row['status']=='unverified' for row in m['reliefReview']['rows'])
    for c in ({'reliefApplications':[]}, {'identity':[], 'reliefApplications':{'reconstruction_300':False}},
              {**decision_context(), 'lastError':{'status':'connection_error'}}):
        assert 'rating' not in analyze(c)['feasibility']


def test_real_haengdang_source_cannot_keep_the_previous_one_star():
    fixture=json.loads((Path(__file__).parent/'fixtures/haengdang_hanjin_reconstruction_20261115.json').read_text())
    # Exercise the current common-rule view after its review date. Before that
    # date the local age rule correctly stays unverified and the view is hidden.
    m=r.analyze(fixture['entity'],fixture['entry'],fixture['context'],day=dt.date(2026,11,17))
    assert m['aiReview']['method']=='common_rules'
    assert m['aiReview']['rating']['points'] is None
    assert 'rating' not in m['feasibility']
    run_js(NAMES,HARNESS+'item.apartmentId='+json.dumps(fixture['entity']['apartmentId'])+';item.jibun="346";item.legalDong="행당동";item.reconstructionConditions='+json.dumps(m,ensure_ascii=False)+r''';
const html=zippickReconstructionHtml(item);
assert.equal(item.reconstructionConditions.feasibility.direction,'not_assessed');
assert.doesNotMatch(html,/두 방식의 별점|리모델링이 더 맞는 검토 방향/);
assert.match(html,/예상 용적률<\/th><td><strong>300%/);assert.match(html,/역세권 장기전세 500%/);
assert.match(html,/77,198\.8/);assert.match(html,/확인된 역세권 완화 결정이 없어 별점에 가산하지 않았어요/);
assert.doesNotMatch(html,/사업성에 불리|같은 기준으로 더 짓기는 어려워요|건축 여력 1.0/);
''')


def test_old_api_policy_is_rejected_and_actual_relief_score_reaches_real_header():
    f=analyze(decision_context())['feasibility']
    DEVELOPMENT_FUNCTIONS.extend(['zippickSectionRatingData','zippickSectionRatingHtml'])
    try:
        renewal_run('const f='+json.dumps(f,ensure_ascii=False)+r''';
const item=oldApartment();
item.reconstructionConditions={version:'reconstruction-conditions-v1',apartmentId:item.apartmentId,
 identity:{legalDong:item.legalDong,jibun:item.jibun},status:'ready',feasibility:f};
assert.ok(zippickSectionRatingData(item,'단지 변화')?.points==null);
item.reconstructionConditions.feasibility.version='reconstruction-feasibility-v1';
assert.ok(zippickSectionRatingData(item,'단지 변화')?.points==null);
assert.doesNotMatch(zippickReconstructionHtml(item),/건축 여력 5.0/);
''')
    finally:
        del DEVELOPMENT_FUNCTIONS[-2:]

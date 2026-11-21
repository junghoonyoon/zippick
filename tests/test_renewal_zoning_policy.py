import copy
import datetime as dt
import json
from pathlib import Path

import pytest
import reconstruction_ai as ai
import renewal_comparison as comparison
import renewal_rating as rating
import renewal_zoning_policy as policy
from test_reconstruction_ai import DAY, isolated_ai, response
from test_report_renewal_titles import renewal_run

FIXTURE = json.loads((Path(__file__).parent/'fixtures/woosung_zoning_20261116.json').read_text())


@pytest.fixture(autouse=True)
def no_live_development(monkeypatch):
    monkeypatch.setattr(ai, '_development', lambda *a: {'status':'unresolved', 'projects':[]})


def prepared():
    return ai.prepare(FIXTURE['entity'], FIXTURE['model'], day=DAY)


def answers(p, choice='conditional_candidate', reconstruction=2.4, remodeling=2.0):
    rows = {key: {'score':reconstruction if key.startswith('reconstruction') else remodeling}
            for key, spec in p['state']['ratingQuestions'].items() if spec.get('type') != 'choice'}
    rows[policy.SCHEME] = {'choice':choice, 'probabilities':{k:float(k==choice) for k in policy.CRITERIA}, 'confidence':1}
    return {'checkedAt': DAY.isoformat(), 'answers':rows}


def test_actual_woosung_density_compares_conditional_400_instead_of_assuming_300_or_approved_400():
    p = prepared()
    cap = p['rating']['state']['capacity']
    assert {k:cap[k] for k in ('current','target','differencePp','kind')} == {'current':294.59, 'target':400, 'differencePp':105.41, 'kind':'conditional_policy_scenario'}
    assert cap['basisLabel']=='조건부 완화 기준' and cap['siteScopeVerified'] is False
    rules = p['rating']['state']['zoningPolicy']
    assert rules['basicApartmentFar']==250 and rules['conditionalMaximumFar']==400
    assert rules['siteApproved'] is False and rules['zoneCoverageVerified'] is False
    q = rating.question(p['rating']['state'],0,policy.SCHEME)
    assert q['type']=='choice' and set(q['criteria'])==set(policy.CRITERIA)
    view = rating.review(p['rating'],answers(p['rating']))
    assert view['preferredMethod'] is None
    assert view['points'] is None
    assert p['rating']['state']['zoningPolicy']['siteApproved'] is False
    assert view['approvalProbability'] is None and view['affectsOverallScore'] is False
    text = str(p['rating']['state']['zoningPolicy'])
    assert all(v in text for v in ('250', '400'))
    assert rules['requirements']
    assert '사업 조건은' not in text and '적용은 확인되지' not in text


@pytest.mark.parametrize('change',[{'zoning':{}}, {'zoning':{'zoneName':'준공업지역'}},
                                  {'zoning':{'zoneName':'주거지역 미확인','sourceUrl':'https://eum.go.kr','checkedAt':DAY.isoformat()}}])
def test_policy_does_not_invent_rules_when_zoning_or_provenance_is_missing(change):
    state=copy.deepcopy(prepared()['state'])
    state.update(change)
    assert policy.prepare(state,day=DAY) is None


@pytest.mark.parametrize('raw,base,target',[
    ('제1종일반주거지역',150,200),('제2종일반주거지역(7층이하)',200,250),
    ('제3종일반주거지역(2025-01-23)',250,300),('준주거지역',400,500),
    ('준공업지역(사전협의)',250,400),('일반상업지역',None,None),('자연녹지지역',50,None)])
def test_zone_specific_baseline_and_ceiling_preserve_annotations(raw,base,target):
    state=copy.deepcopy(prepared()['state']);state['zoning']['zoneName']=raw
    result=policy.prepare(state,day=DAY)
    assert result['rawZoneName']==raw
    assert result['basicApartmentFar']==base and result['conditionalMaximumFar']==target


def test_other_city_never_inherits_seoul_basic_and_mixed_zones_never_pick_a_maximum():
    state=copy.deepcopy(prepared()['state']);state['identity']['province']='경기도'
    result=policy.prepare(state,day=DAY)
    assert result['basicApartmentFar'] is None and result['localOrdinanceStatus']=='not_collected_or_use_specific'
    state['zoning']['zoneName']='제2종일반주거지역(7층이하), 제3종일반주거지역'
    result=policy.prepare(state,day=DAY)
    assert result['mixedZones'] and result['conditionalMaximumFar'] is None
    state['zoning']['zoneName']='제3종일반주거지역(입안중)'
    result=policy.prepare(state,day=DAY)
    assert result['proposedZoningUnresolved'] and result['conditionalMaximumFar'] is None


def test_different_household_scopes_are_named_instead_of_silently_replacing_catalogue_count():
    state=copy.deepcopy(prepared()['rating']['state'])
    state['building']['households']=350
    state['catalogue']['households']=296
    text=policy.reasons(None,state,'remodeling')[0]['text']
    assert '건축물대장 350세대(목록 296세대)' in text


def test_expired_policy_and_source_failure_do_not_gain_an_ai_policy_opinion():
    p=prepared()
    assert policy.prepare(p['state'],day=DAY+dt.timedelta(days=181)) is None
    for issue in ('loading','stale','identity_unverified'):
        cp=comparison.prepare(p['state'],day=DAY,source_issue=issue,model=FIXTURE['model'])
        rp=rating.prepare(p['state'],cp,day=DAY,source_issue=issue)
        assert 'zoningPolicy' not in rp['state']
        assert rating.review(rp,None)['status']==('pending' if issue=='loading' else 'unavailable')


@pytest.mark.parametrize('choice',list(policy.CRITERIA))
def test_all_ai_choices_preserve_the_actual_verdict_without_claiming_approval(choice):
    p=prepared()['rating']
    view=rating.review(p,answers(p,choice))
    assert view['points'] is None and view['preferredMethod'] is None
    assert p['state']['zoningPolicy']['siteApproved'] is False
    assert view['approvalProbability'] is None
    assert view['status']=='insufficient'


def test_absent_policy_answer_cannot_reuse_the_previous_incomplete_rating():
    p=prepared()['rating'];value=answers(p)
    del value['answers'][policy.SCHEME]
    assert rating.review(p,value)['points'] is None
    old=copy.deepcopy(FIXTURE['model']);old['planningReference']['zoneName']='제3종일반주거지역'
    assert ai.prepare(FIXTURE['entity'],old,day=DAY)['rating']['fingerprint']!=p['fingerprint']


@pytest.mark.parametrize('score,expected',[(1,'낮아요'),(2,'보통이에요'),(3,'좋아요')])
def test_stars_never_become_a_financial_grade(score,expected):
    p=prepared()['rating']
    view=rating.review(p,answers(p,reconstruction=score,remodeling=0))
    assert view['businessAssessment']['status']=='not_assessed'
    assert view['businessAssessment']['level'] is None
    assert '사업성은 '+expected not in view['headline']
    assert view['businessAssessment']['includesConstructionCost'] is False
    assert view['businessAssessment']['includesOwnerContribution'] is False
    assert view['points'] is None


def test_one_batched_inference_is_reused_for_59_84_59_and_real_frontend_displays_its_reasons(monkeypatch):
    calls=[]
    def fake(items):
        calls.append(items)
        result=response(items)
        for index,item in enumerate(items):
            if policy.SCHEME in item['schemes']:
                result['reviews'][f'item_{index}_{policy.SCHEME}']=answers({'state':item})['answers'][policy.SCHEME]
        return result
    monkeypatch.setattr(ai.typesafe_jev,'review_reconstruction_paths',fake)
    entity,model=FIXTURE['entity'],copy.deepcopy(FIXTURE['model'])
    ai.evaluate_many([(entity,model)],day=DAY)
    expected=ai.review(entity,model,day=DAY)
    assert expected['rating']['zoningReview']['conditionalMaximumFar']==400
    for area in ('59','84','59'):
        assert ai.review({**entity,'areaLabel':area},model,day=DAY)==expected
    assert ai.evaluate_many([(entity,model)],day=DAY)['requests']==0 and calls==[]
    model['aiReview']=expected
    renewal_run('const item=oldApartment();Object.assign(item,'+json.dumps(entity,ensure_ascii=False)+');'
                'item.reconstructionConditions='+json.dumps(model,ensure_ascii=False)+';'+r'''
const html=zippickDevelopmentHtml(item);
assert.match(html,/250%/);assert.match(html,/400%/);assert.doesNotMatch(html,/105.41%p/);
assert.doesNotMatch(html,/사업 조건은.*더 맞는|재건축 용적률 완화 적용은 확인되지/);
assert.doesNotMatch(html,/두 방식의 별점/);assert.match(html,/단지 전체에 적용된 승인값으로 쓰지 않았고/);
''')

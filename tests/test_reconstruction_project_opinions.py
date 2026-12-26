"""The reported Byeoksan facts use the same free rules as other complexes."""
import copy
import json
from pathlib import Path

import pytest
import apartment_reconstruction as r
import reconstruction_ai as ai
from test_reconstruction_ai import DAY
from test_reconstruction_report import HARNESS, NAMES
from test_report_loading import run_js

WALL=json.loads((Path(__file__).parent/'fixtures/byeoksan_reconstruction_20261116.json').read_text())


@pytest.fixture(autouse=True)
def fixtures(monkeypatch):
    monkeypatch.setattr(ai.typesafe_jev,'configured',lambda:False)
    monkeypatch.setattr(ai.typesafe_jev,'review_reconstruction_paths',lambda *a,**k:pytest.fail('Inference forbidden'))
    monkeypatch.setattr(r.reconstruction_project_plans,'for_apartment',lambda *a,**k:{'status':'not_found'})
    monkeypatch.setattr(ai.shared_data,'status',lambda:{'status':'ready'})


def model():
    return r.analyze(WALL['entity'],WALL['entry'],WALL['context'],day=DAY)


def test_actual_byeoksan_register_accepts_generic_suffix_without_merging_other_phases():
    m=model()
    assert m['profile']['floorAreaRatio']==219.07
    assert m['profile']['landAreaSqm']==84501.7
    assert m['profile']['households']==1807
    assert WALL['entity']['households']==1707
    assert m['profile']['householdScopeDiffers'] is True
    for change in ({'jibun':'634'},{'name':'벽산2차'}):
        e={**WALL['entity'],**change}
        bad=r.analyze(e,WALL['entry'],WALL['context'],day=DAY)
        assert bad['profile'].get('floorAreaRatio') is None
    c=copy.deepcopy(WALL['context']);c['parcelReference']['parcelAreaSqm']=1
    assert r.analyze(WALL['entity'],WALL['entry'],c,day=DAY)['profile'].get('floorAreaRatio') is None


def test_both_methods_preserve_conditional_capacity_without_choosing_a_route():
    before=model();result=ai.evaluate_many([(WALL['entity'],before)],day=DAY)
    m=model();v=m['aiReview']
    assert result['requests']==result['paidCalls']==0
    assert v['opinions']==[] and v['method']=='common_rules'
    assert [x['method'] for x in v['rating']['methods']]==['reconstruction','remodeling']
    assert v['comparison']['capacityMetrics'] is None
    reference = v['comparison']['capacityReference']
    assert (reference['current'], reference['target'], reference['differencePp']) == (219.07, 300, None)
    assert v['routeDecision']['status'] == 'deferred' and v['routeDecision']['method'] is None
    assert v['rating']['points'] is v['possibilityDecision']['points'] is None
    assert all(row['points'] is None for row in v['rating']['methods'])
    assert m['feasibility'] == before['feasibility'] and 'rating' not in m['feasibility']
    assert v['regulatoryComparison']['observed']['households'] == 1807
    run_js(NAMES, HARNESS+'Object.assign(item,'+json.dumps(WALL['entity'],ensure_ascii=False)+');'
           'item.reconstructionConditions='+json.dumps(m,ensure_ascii=False)+r''' ;
const html=zippickReconstructionHtml(item);
assert.match(html,/219\.07%/);
assert.match(html,/예상 용적률<\/th><td><strong>300%/);
assert.doesNotMatch(html,/리모델링이 더 맞는 검토 방향|두 방식의 별점|AI 잠정/);
''')


def test_missing_whole_register_preserves_zoning_without_creating_a_rating():
    m=model();m['status']='identity_unverified';m['profile']={'status':'identity_unverified'}
    state=ai.prepare(WALL['entity'],m,day=DAY)['state']
    assert state['facts']['floorAreaRatio'] is None
    assert state['zoning']['zoneName']=='제3종일반주거지역'
    assert 'reconstruction_300' in state['schemes'] and 'remodeling' in state['schemes']
    ai.evaluate_many([(WALL['entity'],m)],day=DAY)
    v=ai.review(WALL['entity'],m,day=DAY)
    assert v['rating']['status']=='unavailable'
    assert v['rating']['points'] is None
    assert v['comparison']['capacityMetrics'] is None
    assert v['rating']['zoningReview']['rawZoneName']=='제3종일반주거지역'


def test_general_route_is_calculated_without_a_pending_ai_job_or_small_project_rejection():
    v=model()['aiReview']
    assert v['status']=='ready' and v['rating']['status']=='insufficient'
    assert v['rating']['points'] is None
    assert '맞기 어려워요' not in v['headline']
    assert ai.request(WALL['entity'],model()) is False


def test_confirmed_remodeling_stage_is_preserved_and_comparison_is_hidden(monkeypatch):
    own={'status':'confirmed','projects':[{'name':'검증 사업','stageLabel':'조합 설립'}],
         'rating':{'projectType':'remodeling','stageLabel':'조합 설립','sourceUrl':'https://www.seoul.go.kr/example'}}
    monkeypatch.setattr(ai,'_development',lambda *a:own)
    m=model();v=m['aiReview']
    assert v['rating']['status']=='official_project'
    assert v['rating']['points'] is None and v['rating']['methods']==[]
    assert v['possibilityDecision']['status']=='official_progress'
    run_js(NAMES,HARNESS+'item.reconstructionConditions='+json.dumps(m,ensure_ascii=False)+';item.futureTransformation={ownDevelopment:'+json.dumps(own,ensure_ascii=False)+'};assert.equal(zippickReconstructionHtml(item),"");')


def test_real_shared_connection_failure_cannot_be_presented_as_a_current_opinion(monkeypatch):
    m=model();ai.evaluate_many([(WALL['entity'],m)],day=DAY)
    monkeypatch.setattr(ai.shared_data,'status',lambda:{'status':'stale'})
    v=ai.review(WALL['entity'],m,day=DAY)
    assert v['status']=='unavailable' and v['rating']['points'] is None
    assert v['possibilityDecision']['level'] is None


def test_no_model_or_cache_answer_can_change_the_rules_or_invent_a_zone_change(monkeypatch):
    m=model();before=ai.review(WALL['entity'],m,day=DAY)
    monkeypatch.setenv('TYPESAFE_MODEL','another-model')
    monkeypatch.setattr(ai,'_cached',lambda *a,**k:pytest.fail('Legacy judgment cache is forbidden'))
    ai.evaluate_many([(WALL['entity'],m)],day=DAY)
    v=ai.review(WALL['entity'],m,day=DAY)
    assert v==before and v['affectsScore'] is False
    assert v['comparison']['capacityMetrics'] is None
    reference = v['comparison']['capacityReference']
    assert reference['target']==300
    assert reference['differencePp'] is reference['additionalSaleUnits'] is None
    assert v['rating']['zoningReview']['siteApproved'] is False
    assert '용도지역 변경' not in v['routeDecision']['reason']

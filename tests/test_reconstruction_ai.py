"""Evidence changes, failed requests and hypothetical capacity never grant approval."""
import copy
import datetime as dt
import json
from pathlib import Path
from unittest.mock import Mock
import threading
from urllib.parse import urlencode
from urllib.request import urlopen

import pytest
import requests

import apartment_reconstruction as r
import reconstruction_ai as ai
import reconstruction_refresh as refresh
import reconstruction_statutory as statutory
import typesafe_jev as jev
from test_reconstruction_report import HARNESS, NAMES
from test_report_loading import run_js

DAY = dt.date(2026, 11, 16)
FIXTURE = json.loads((Path(__file__).parent/'fixtures/haengdang_hanjin_reconstruction_20261115.json').read_text())
BACKGROUND_REQUEST = ai.request


@pytest.fixture(autouse=True)
def isolated_ai(tmp_path, monkeypatch):
    monkeypatch.setattr(ai, 'DB_PATH', tmp_path / 'ai.sqlite3')
    monkeypatch.setattr(jev, 'configured', lambda: True)
    monkeypatch.setattr(r.reconstruction_project_plans, 'for_apartment', lambda *a, **k: {'status':'not_found'})
    monkeypatch.setattr(ai, '_station', lambda *a: {'name':'시험역','distanceMeters':150,'legalBoundaryVerified':False})
    monkeypatch.setattr(ai.shared_data,'status',lambda:{'status':'ready'})


def model():
    return r.analyze(FIXTURE['entity'], FIXTURE['entry'], FIXTURE['context'], day=DAY)


def answer(choice='plausible', probability=.96):
    others = [value for value in ('plausible','limited','unlikely','insufficient') if value != choice]
    return {'type':'choice','choice':choice,'confidence':.94,
            'probabilities':{choice:probability,**{key:(1-probability)/3 for key in others}}}


def response(items):
    def review(item,key):
        if item.get('kind')=='remodeling-conditions-v1':
            if key in ('remodeling_main_basis','remodeling_route'):
                choices=['layout_support','density_burden','coordination_burden','manageable_scope','mixed_conditions'] if key=='remodeling_main_basis' else ['remodeling','defer']
                selected='mixed_conditions' if key=='remodeling_main_basis' else 'remodeling'
                return {'type':'choice','choice':selected,'confidence':.94,
                        'probabilities':{k:.96 if k==selected else .04/(len(choices)-1) for k in choices}}
            return {'type':'score','score':2,'confidence':1,'probabilities':{str(i):float(i==2) for i in range(5)}}
        if key in (item.get('ratingQuestions') or {}):
            if item['ratingQuestions'][key].get('type') == 'choice':
                import renewal_zoning_policy
                return {'type':'choice','choice':'conditional_candidate','confidence':1,
                        'probabilities':{key:float(key=='conditional_candidate') for key in renewal_zoning_policy.CRITERIA}}
            n=1 if key.startswith('reconstruction') else 2
            return {'type':'score','score':n,'confidence':.94,'probabilities':{str(i):float(i==n) for i in range(5)}}
        if key=='renewal_comparison':
            options=list(item['comparisonOptions'])
            age=(item.get('catalogue') or {}).get('yearsSinceApproval')
            growth=(item.get('capacityMetrics') or {}).get('increasePercentOfCurrent')
            selected=('remodeling' if age is not None and age>=15 and growth is not None and growth<=15 else
                      'reconstruction' if age is not None and age>=30 and growth is not None and growth>15 else 'defer')
            selected=selected if selected in options else options[0]
            return {'type':'choice','choice':selected,'confidence':.94,
                    'probabilities':{k:.96 if k==selected else .04/(len(options)-1) for k in options}}
        return answer('limited' if key.startswith('station_') else 'plausible')
    return {'status':'ok','model':'jev-test','usage':{'input_tokens':100,'output_tokens':20},
            'reviews':{f'item_{i}_{key}':review(item,key)
                       for i,item in enumerate(items) for key in item['schemes']}}


def evaluate(monkeypatch):
    mock = Mock(side_effect=response)
    monkeypatch.setattr(jev,'review_reconstruction_paths', mock)
    before = model()
    result = ai.evaluate_many([(FIXTURE['entity'],before)],day=DAY)
    return before, model(), result, mock


def test_haengdang_rules_keep_physical_capacity_and_scores_distinct(monkeypatch):
    before,after,result,mock=evaluate(monkeypatch)
    review=after['aiReview'];comparison=review['comparison']
    assert comparison['capacityMetrics'] is None
    metrics=comparison['capacityReference']
    assert review['status']=='ready' and review['method']=='common_rules'
    assert metrics['differencePp'] is None and metrics['current']==294.6 and metrics['target']==300
    assert metrics['siteScopeVerified'] is False
    assert review['regulatoryComparison']['capacityReview']['differencePp'] is None
    assert metrics['beforePublicHousingAndContribution'] is True
    assert after['feasibility']==before['feasibility'] and 'rating' not in after['feasibility']
    assert review['approvalProbability'] is None and review['affectsScore'] is False
    assert result['requests']==result['paidCalls']==0
    mock.assert_not_called()



def test_scope_identity_and_source_changes_invalidate_but_flat_size_does_not(monkeypatch):
    _, after, _, _ = evaluate(monkeypatch)
    key = after['aiReview']['fingerprint']
    for size in ('59','84','59'):
        entity={**FIXTURE['entity'],'areaLabel':size}
        reviewed = {**after, 'aiReview': ai.review(entity, after, day=DAY)}
        assert statutory.apply(reviewed, entity, day=DAY)['aiReview'] == after['aiReview']
    for field in ('apartmentId','district','legalDong','jibun'):
        review=ai.review({**FIXTURE['entity'],field:'other'},after,day=DAY)
        assert review['fingerprint'] != key
        assert not any(row['status']=='possible' for row in review['rows'])
    changed=copy.deepcopy(after)
    changed['profile']['floorAreaRatio']=290
    assert ai.review(FIXTURE['entity'],changed,day=DAY)['status']=='ready'
    assert ai.review(FIXTURE['entity'],changed,day=DAY)['fingerprint']!=key
    changed=copy.deepcopy(after)
    changed['planningReference']['zoneName']='제2종일반주거지역'
    assert ai.review(FIXTURE['entity'],changed,day=DAY)['fingerprint'] != key


def test_missing_zoning_never_uses_model_answers_or_a_station_assumption(monkeypatch):
    call=Mock(side_effect=AssertionError('No inference'));monkeypatch.setattr(jev,'review_reconstruction_paths',call)
    m=model();m['planningReference']=None
    view=ai.review(FIXTURE['entity'],m,day=DAY)
    assert view['comparison']['capacityMetrics'] is None
    assert view['rating']['method']=='common_rules'
    call.assert_not_called()



def test_cached_model_uncertainty_cannot_change_the_common_rule_result(monkeypatch):
    m=model();expected=ai.review(FIXTURE['entity'],m,day=DAY)
    monkeypatch.setattr(ai,'_cached',lambda p: {'error':'http_402'})
    assert ai.review(FIXTURE['entity'],m,day=DAY)==expected
    assert expected['comparison']['capacityMetrics'] is None
    assert expected['comparison']['capacityReference']['beforePublicHousingAndContribution'] is True



@pytest.mark.parametrize('status',['loading','stale','connection_error','identity_unverified','access_denied','invalid_source'])
def test_failed_or_stale_source_suppresses_previous_positive_review(status,monkeypatch):
    _, m, _, _=evaluate(monkeypatch)
    m['status']=status
    review=ai.review(FIXTURE['entity'],m,day=DAY)
    assert not any(row['status']=='possible' for row in review['rows'])
    assert all(row['scenario'] is None for row in review['rows'])
    assert ai.prepare(FIXTURE['entity'],m,day=DAY)['state']['facts']['floorAreaRatio'] is None or status=='loading'


def test_missing_local_evidence_is_not_a_low_probability(monkeypatch):
    m=model();m['planningReference']=None
    review=ai.review(FIXTURE['entity'],m,day=DAY)
    assert review['comparison']['capacityMetrics'] is None
    other={**FIXTURE['entity'],'province':'경기도'}
    m=model();m['identity']['province']='경기도'
    m['planningReference'].pop('ordinanceSourceUrl',None)
    m['planningReference'].pop('floorAreaRatio',None)
    review=ai.review(other,m,day=DAY)
    assert review['comparison']['capacityMetrics'] is None
    assert next(v for v in review['rating']['methods'] if v['method']=='reconstruction')['points'] is None
    assert review['approvalProbability'] is None



def test_planning_identity_failure_preserves_independent_building_evidence():
    m=model();m['status']='not_collected';m['planningSourceStatus']='identity_unverified'
    review=ai.review(FIXTURE['entity'],m,day=DAY)
    assert review['comparison']['capacityMetrics'] is None
    assert review['rating']['status']=='insufficient'
    assert review['rating']['points'] is None
    assert review['remodelingConditions']['observed']['floorAreaRatio'] == 294.6
    assert m['planningSourceStatus']=='identity_unverified'



def test_jev_service_failures_do_not_affect_rules_or_source_facts(monkeypatch):
    call=Mock(side_effect=AssertionError('No inference'));monkeypatch.setattr(jev,'review_reconstruction_paths',call)
    m=model();before=copy.deepcopy(m['profile'])
    result=ai.evaluate_many([(FIXTURE['entity'],m)],day=DAY)
    assert result['requests']==0 and m['aiReview']['status']=='ready'
    assert m['profile']==before and ai.request(FIXTURE['entity'],m) is False
    call.assert_not_called()



@pytest.mark.parametrize('change',[{'confidence':float('nan')},{'confidence':True},
    {'probabilities':{'plausible':1,'limited':1,'unlikely':1,'insufficient':1}},
    {'choice':'invented'},{'type':'score'},{'probabilities':{'plausible':1}}])
def test_typed_output_validation_rejects_invalid_distributions(change,monkeypatch):
    m=model();p=ai.prepare(FIXTURE['entity'],m,day=DAY)['state'];p['schemes']=['reconstruction_300']
    body={'answers':{'item_0_reconstruction_300':{**answer(),**change}}}
    monkeypatch.setattr(jev.requests,'post',lambda *a,**k:Mock(json=lambda:body,raise_for_status=lambda:None))
    assert jev.review_reconstruction_paths([p])['status']=='unavailable'


def test_live_request_shape_only_contains_public_state_and_typed_choices(monkeypatch):
    p=ai.prepare(FIXTURE['entity'],model(),day=DAY)['state'];p['schemes']=['reconstruction_300']
    mock=Mock(return_value=Mock(json=lambda:{'model':'jev-test','answers':{'item_0_reconstruction_300':answer()}},raise_for_status=lambda:None))
    monkeypatch.setattr(jev.requests,'post',mock)
    result=jev.review_reconstruction_paths([p])
    assert result['status']=='ok'
    payload=mock.call_args.kwargs['json']
    assert payload['questions']['item_0_reconstruction_300']['type']=='choice'
    assert 'approval probability' in payload['questions']['item_0_reconstruction_300']['instructions']['decision']
    assert 'TYPESAFE_API_KEY' not in json.dumps(payload)
    assert not any(key in p for key in ('cash','budget','areaLabel'))


def test_decimal_validation_boundary_is_stable_and_real_score_mismatch_is_still_rejected():
    question={'type':'score'}
    value={'type':'score','score':1.03,'confidence':1,
           'probabilities':{'0':0,'1':1,'2':0,'3':0,'4':0}}
    assert jev._validated_reconstruction_answer(question,value)['score']==1.03
    with pytest.raises(ValueError,match='invalid score value'):
        jev._validated_reconstruction_answer(question,{**value,'score':1.031})


def test_batch_recalculates_every_identity_without_model_responses(monkeypatch):
    entity2={**FIXTURE['entity'],'apartmentId':'second-public-apartment'}
    model2=copy.deepcopy(model());model2['apartmentId']=entity2['apartmentId']
    call=Mock(side_effect=AssertionError('No inference'));monkeypatch.setattr(jev,'review_reconstruction_paths',call)
    first=model();result=ai.evaluate_many([(FIXTURE['entity'],first),(entity2,model2)],day=DAY)
    assert result['successful']==result['evaluated']==2 and result['failed']==result['requests']==0
    assert first['aiReview']['fingerprint']!=model2['aiReview']['fingerprint']
    assert first['aiReview']['rating']['points']==model2['aiReview']['rating']['points']
    call.assert_not_called()



def test_ai_difference_does_not_trigger_repeated_primary_source_sync():
    assert refresh._same_facts({'status':'ready','aiReview':{'status':'ready'}},{'status':'ready'})
    assert not refresh._same_facts({'profile':{'floorAreaRatio':294.6}},{'profile':{'floorAreaRatio':250}})


def test_no_background_model_jobs_or_key_are_required(monkeypatch):
    call=Mock(side_effect=AssertionError('No inference'));monkeypatch.setattr(jev,'review_reconstruction_paths',call)
    monkeypatch.setattr(jev,'configured',lambda:False)
    m=model()
    for _ in range(3): assert BACKGROUND_REQUEST(FIXTURE['entity'],m) is False
    assert ai.review(FIXTURE['entity'],m,day=DAY)['status']=='ready'
    call.assert_not_called()



def test_http_and_common_attachment_share_ai_judgment_for_59_84_59(monkeypatch):
    import search_server
    _, expected, _, _=evaluate(monkeypatch)
    entity=FIXTURE['entity']
    monkeypatch.setattr(search_server.budget_candidates,'_find_entities',lambda *args:[entity])
    monkeypatch.setattr(refresh,'_refresh_sources',lambda e:model())
    server=search_server.SearchServer(('127.0.0.1',0),search_server.Handler)
    worker=threading.Thread(target=server.serve_forever,daemon=True)
    worker.start()
    try:
        for size in ('59','84','59'):
            params={'apartment_id':entity['apartmentId'],'name':entity['name'],
                    'region':'서울특별시 성동구','legal_dong':entity['legalDong'],'jibun':entity['jibun'],'area_label':size}
            with urlopen(f'http://127.0.0.1:{server.server_address[1]}/api/apartment-reconstruction?'+urlencode(params),timeout=5) as stream:
                actual=json.load(stream)['reconstructionConditions']
            reviewed = {**expected, 'aiReview': ai.review(entity, expected)}
            common = json.loads(json.dumps(statutory.apply(reviewed, entity)['aiReview']))
            assert actual['aiReview'] == common
            assert actual['feasibility']==expected['feasibility']
    finally:
        server.shutdown();server.server_close()


def test_real_report_renders_common_rules_without_ai_or_approval_percentage(monkeypatch):
    _,m,_,_=evaluate(monkeypatch)
    script=HARNESS+'item.apartmentId="11200100000232";item.jibun="346";item.legalDong="행당동";item.reconstructionConditions='+json.dumps(m,ensure_ascii=False)+r''';
const html=zippickReconstructionHtml(item);
assert.match(html,/data-renewal-regulatory="renewal-regulatory-v1"/);
assert.doesNotMatch(html,/5\.4%p/);
assert.doesNotMatch(html,/AI 잠정|AI가|두 방식의 AI 별점|승인 확률 [0-9]/);
'''
    run_js([*NAMES, "zippickCurrentFarDisplay", "zippickReconstructionSourceIsOfficial",
            "zippickPlanningHtml", "zippickReconstructionPlanningData", "zippickFarHeadroomCard", "zippickFarBuildings"], script)



def test_legacy_ai_pending_does_not_keep_verified_building_facts_loading():
    run_js(NAMES,HARNESS+r'''
let calls=0;
const getJson=async()=>{calls++;return {reconstructionConditions:model({aiReview:{version:'reconstruction-ai-v2',status:'pending',
rows:[{scheme:'reconstruction_300',status:'pending',label:'일반 재건축 300% 완화'}]}})};};
(async()=>{
await refreshZippickReconstruction(item);
assert.equal(item.reconstructionConditions.status,'basis_missing');
assert.equal(item.reconstructionConditions.profile.floorAreaRatio,160);
assert.equal(calls,1);
assert.doesNotMatch(zippickReconstructionHtml(item),/role="status"/);
const html=zippickReconstructionHtml(item);
assert.doesNotMatch(html,/AI 판단|승인 확률|자료 확인 중/);
assert.match(html,/160%/);
assert.doesNotMatch(html,/AI 판단 다시 불러오기/);
})().catch(e=>{console.error(e);process.exitCode=1;});
''')

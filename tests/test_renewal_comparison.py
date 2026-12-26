import copy
import json
from pathlib import Path

import pytest
import apartment_development as development
import apartment_reconstruction as r
import reconstruction_ai as ai
import renewal_comparison as comparison
from test_reconstruction_ai import DAY, response, FIXTURE
from test_reconstruction_project_opinions import WALL
from test_report_renewal_titles import renewal_run

REAL_DEVELOPMENT=ai._development


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(ai,'_development',REAL_DEVELOPMENT)
    monkeypatch.setattr(ai.shared_data,'status',lambda:{'status':'ready'})
    monkeypatch.setattr(ai.typesafe_jev,'configured',lambda:True)
    monkeypatch.setattr(ai.typesafe_jev,'review_reconstruction_paths',response)
    monkeypatch.setattr(r.reconstruction_project_plans,'for_apartment',lambda *a,**k:{'status':'not_found'})


def model():
    return r.analyze(WALL['entity'],WALL['entry'],WALL['context'],day=DAY)


def test_byeoksan_official_notice_is_joined_to_the_exact_apartment_and_not_other_walls():
    own=development.for_apartment(WALL['entity'],day=DAY)
    assert own['status']=='confirmed'
    assert own['rating']['projectType']=='remodeling'
    assert own['rating']['sourceStage']=='조합설립인가'
    project=own['projects'][0]
    assert project['noticeNumber']=='서울특별시 성동구 공고 제2026-961호'
    assert project['stageEventLabel']=='주택조합변경인가'
    assert project['sourceDate']=='2026-07-06'
    assert project['associationEstablishedAt']=='2020-12-17'
    for change in ({'jibun':'634'},{'legalDong':'하왕십리동'},{'name':'벽산2차'}):
        assert development.for_apartment({**WALL['entity'],**change},day=DAY)['status']!='confirmed'


def test_byeoksan_uses_official_stage_without_requesting_a_hidden_comparison():
    before=model();ai.evaluate_many([(WALL['entity'],before)],day=DAY)
    after=model();verdict=after['aiReview']['comparison']
    assert verdict['status']=='not_required' and verdict['preferredMethod'] is None
    assert after['aiReview']['rating']['status']=='official_project'
    assert verdict['approvalProbability'] is None and verdict['affectsScore'] is False
    assert after['feasibility']==before['feasibility']
    assert after['aiReview']['opinions']==[]
    assert after['aiReview']['possibilityDecision']['status']=='official_progress'
    for area in ('59','84','59'):
        assert ai.review({**WALL['entity'],'areaLabel':area},after,day=DAY)['comparison']==verdict
    own=development.for_apartment(WALL['entity'],day=DAY)
    renewal_run(r'''
const item=oldApartment();
Object.assign(item, ENTITY);
item.reconstructionConditions=MODEL;
item.futureTransformation={apartmentId:item.apartmentId,ownDevelopment:OWN};
const html=zippickDevelopmentHtml(item);
assert.match(html,/주택조합변경인가.*2026-07-06/);
assert.doesNotMatch(html,/재건축·리모델링 조건 비교 보기|두 방식의 별점|AI 잠정/);
'''.replace('ENTITY',json.dumps(WALL['entity'],ensure_ascii=False))
    .replace('MODEL',json.dumps(after,ensure_ascii=False)).replace('OWN',json.dumps(own,ensure_ascii=False)))


def test_official_stage_is_visible_and_comparison_is_hidden_in_the_real_development_section():
    m=model();ai.evaluate_many([(WALL['entity'],m)],day=DAY);m=model()
    own=development.for_apartment(WALL['entity'],day=DAY)
    renewal_run(r'''
const item=oldApartment();
Object.assign(item,ENTITY);item.buildingAge=25;
item.reconstructionConditions=MODEL;
item.futureTransformation={apartmentId:item.apartmentId,ownDevelopment:OWN};
const html=zippickDevelopmentHtml(item);
assert.match(html,/리모델링.*조합/);
assert.match(html,/주택조합변경인가.*2026-07-06/);
assert.doesNotMatch(html,/AI 결론|재건축·리모델링 AI 비교|재건축 판단 근거/);
assert.doesNotMatch(html,/공식 추진 단계는 아직 확인되지/);
'''.replace('ENTITY',json.dumps(WALL['entity'],ensure_ascii=False)).replace('MODEL',json.dumps(m,ensure_ascii=False)).replace('OWN',json.dumps(own,ensure_ascii=False)))


def test_unknown_score_mapping_keeps_the_official_raw_stage_visible_without_inventing_a_score():
    renewal_run(r'''
const item=attach(oldApartment(),'리모델링','조합변경인가');
const html=zippickDevelopmentHtml(item);
assert.match(html,/조합변경인가/);
assert.doesNotMatch(html,/공식 추진 단계는 확인되지|다만 <b>추진 단계가 확인되지/);
assert.equal(zippickDevelopmentRatingView(item).points,null);
''')


def test_comparison_cache_is_independent_and_does_not_repeat_the_five_path_questions(monkeypatch):
    calls=[]
    def fake(states):
        calls.append(states);return response(states)
    monkeypatch.setattr(ai.typesafe_jev,'review_reconstruction_paths',fake)
    entity=FIXTURE['entity']
    m=r.analyze(entity,FIXTURE['entry'],FIXTURE['context'],day=DAY)
    p=ai.prepare(entity,m,day=DAY)
    # Seed only the existing path evaluation, as with an installed v2 cache.
    ai.save_many([{'fingerprint':part['fingerprint'],'checkedAt':DAY.isoformat(),'model':'test',
        'answers':{key:response([part['state']])['reviews']['item_0_'+key] for key in part['state']['schemes']}}
        for part in (p,p['rating'])])
    ai.evaluate_many([(entity,m)],day=DAY)
    assert calls==[]
    assert ai.review(entity,m,day=DAY)['comparison']['preferredMethod'] is None
    assert ai.review(entity,m,day=DAY)['possibilityDecision']['status']=='insufficient'
    assert ai.evaluate_many([(entity,m)],day=DAY)['requests']==0


@pytest.mark.parametrize('issue',['loading','stale','identity_unverified'])
def test_invalid_identity_or_connection_does_not_show_an_old_comparison(issue,monkeypatch):
    m=model();ai.evaluate_many([(WALL['entity'],m)],day=DAY)
    if issue=='stale':
        monkeypatch.setattr(ai.shared_data,'status',lambda:{'status':'stale'})
    elif issue=='loading':m['status']='loading'
    else:m['identity']['jibun']='other'
    verdict=ai.review(WALL['entity'],m,day=DAY)['comparison']
    assert verdict['status']==('pending' if issue=='loading' else 'unavailable') and verdict['preferredMethod'] is None


def test_an_official_project_change_invalidates_the_comparison(monkeypatch):
    m=model();ai.evaluate_many([(WALL['entity'],m)],day=DAY)
    before=ai.review(WALL['entity'],m,day=DAY)['comparison']
    monkeypatch.setattr(ai,'_development',lambda *a:{'status':'not_found','rating':{},'projects':[]})
    after=ai.review(WALL['entity'],m,day=DAY)['comparison']
    assert after['fingerprint']!=before['fingerprint'] and after['status']=='ready'


def test_recent_buildings_and_empty_sources_do_not_get_forced_into_a_renewal_route():
    p=ai.prepare(WALL['entity'],model(),day=DAY)['state']
    p=copy.deepcopy(p);p['ownDevelopment']={'status':'not_found'};p['facts']={};p['zoning']={}
    p['catalogueFacts'].update(buildingAge=4,yearsSinceApproval=4,approvedAt='2022-01-01')
    young=comparison.prepare(p,day=DAY)
    assert not young['options']
    assert comparison.review(young,None,configured=True)['preferredMethod'] is None
    assert comparison.review(young,None,configured=True)['routeDecision']['status']=='deferred'
    p['catalogueFacts'].update(buildingAge=None,yearsSinceApproval=None,approvedAt=None)
    empty=comparison.prepare(p,day=DAY)
    verdict=comparison.review(empty,None,configured=True)
    assert verdict['status']=='ready' and verdict['preferredMethod'] is None


def test_gyeonggi_inventory_links_do_not_accept_another_household_scope_or_phase():
    import real_estate_search as search
    row=next(r for r in json.loads(development.NOTICES_PATH.read_text())['projects'] if r.get('matchedIdentities'))
    bound=row['matchedIdentities'][0]
    entity=next(e for e in search._search_entities() if e.get('apartmentId')==bound['apartmentId'])
    own=development.for_apartment(entity,day=DAY)
    assert own['status']=='confirmed' and own['rating']['projectType']=='remodeling'
    for changed in ({'households':1},{'name':entity['name']+'2차'},{'jibun':'other'}):
        assert not development.inventory_identity_match(row,{**entity,**changed})


def test_joint_remodeling_projects_keep_each_catalogue_id_and_the_verified_whole_scope():
    import real_estate_search as search
    rows=json.loads(development.NOTICES_PATH.read_text())['projects']
    row=next(p for p in rows if p.get('sourceId')=='yongin-remodeling-sites' and len(p.get('matchedIdentities') or [])==3)
    subjects={e['apartmentId']:e for e in search._search_entities() if e.get('apartmentId')}
    assert sum(b['households'] for b in row['matchedIdentities'])==row['siteIdentityProof']['households']==1620
    for bound in row['matchedIdentities']:
        entity=subjects[bound['apartmentId']]
        own=development.for_apartment(entity,day=DAY)
        assert own['apartmentId']==entity['apartmentId'] and own['status']=='confirmed'
        assert own['projects'][0]['stageLabel']=='이주'
        assert own['projects'][0]['matchMethod']=='official_address_and_household_scope'
        assert not development.official_site_identity_match(row,{**entity,'households':999})
        # A failed scope proof cannot be revived by the ordinary address/name fallback.
        assert development.for_apartment({**entity,'households':999},day=DAY)['status']!='confirmed'


def test_permit_receipt_is_shown_without_promoting_it_to_permit_approval():
    import real_estate_search as search
    entity=next(e for e in search._search_entities() if e.get('name')=='성복역현대홈타운')
    own=development.for_apartment(entity,day=DAY)
    assert own['status']=='confirmed'
    assert own['rating']['points']==3.5
    assert own['rating']['ratedSourceStage']=='건축심의'
    assert own['rating']['sourceStage']=='사업계획승인 접수'
    assert own['projects'][0]['stageEventDate']=='2026-07-10'
    renewal_run(r'''
const item=oldApartment();Object.assign(item,ENTITY);
item.futureTransformation={apartmentId:item.apartmentId,ownDevelopment:OWN};
const html=zippickDevelopmentHtml(item);
assert.match(html,/사업계획승인 접수/);
assert.doesNotMatch(html,/사업계획이 승인됐어요/);
assert.equal(zippickDevelopmentRatingView(item).points,3.5);
assert.match(html,/2025-04-17.*건축심의/);
'''.replace('ENTITY',json.dumps(entity,ensure_ascii=False)).replace('OWN',json.dumps(own,ensure_ascii=False)))


def test_official_inventory_approval_year_difference_is_preserved_with_the_exact_site_proof():
    import real_estate_search as search
    entity=next(e for e in search._search_entities() if e.get('name')=='도담마을7단지뜨리에체')
    own=development.for_apartment(entity,day=DAY)
    assert own['status']=='confirmed'
    project=own['projects'][0]
    assert project['stageLabel']=='사업계획승인(리모델링 허가)'
    assert project['sourceIdentityDifferences']==[{'apartmentId':entity['apartmentId'],
        'field':'approvedAt','sourceValue':'1994-12-20','catalogueValue':'1999-02-27'}]
    assert entity['approvedAt']=='1999-02-27'


def test_registered_project_without_collected_stage_does_not_claim_progress():
    state=ai.prepare(WALL['entity'],model(),day=DAY)['state']
    state=copy.deepcopy(state)
    state['ownDevelopment']['projects'][0].update(stageLabel='',stageEventLabel=None)
    state['ownDevelopment']['rating'].update(stageLabel=None,sourceStage='')
    prepared=comparison.prepare(state,day=DAY)
    assert 'remodeling_progress' not in prepared['options']
    assert not prepared['options']
    renewal_run(r'''
const item=attach(oldApartment(),'리모델링','');
item.futureTransformation.ownDevelopment.stageDataStatus='not_collected';
assert.match(zippickDevelopmentHtml(item),/현재 단계는 아직 수집하지 못했어요/);
assert.equal(zippickDevelopmentRatingView(item).points,null);
''')

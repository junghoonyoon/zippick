"""Municipal approvals missing from the central inventory still use official stages."""
import copy
import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace

import apartment_development as development
import apartment_reconstruction as reconstruction
import reconstruction_ai as ai
from test_report_renewal_titles import renewal_run

DAY=dt.date(2026,11,16)
ENTITIES=json.loads((Path(__file__).parent/'fixtures/changdong_approved_projects_20261116.json').read_text())
REAL_DEVELOPMENT=ai._development


def test_approved_changdong_projects_keep_official_stars_and_hide_all_ai_comparison(monkeypatch):
    monkeypatch.setattr(ai,'_development',REAL_DEVELOPMENT)
    monkeypatch.setattr(ai.shared_data,'status',lambda:{'status':'ready'})
    cases=[]
    for entity in ENTITIES:
        own=development.for_apartment(entity,day=DAY)
        assert own['status']=='confirmed',entity['name']
        assert own['rating']['points']==2.5,entity['name']
        assert own['rating']['stageLabel']=='추진위원회 승인'
        model=reconstruction.analyze(entity,day=DAY)
        prepared=ai.prepare(entity,model,day=DAY)
        assert prepared['rating']['officialActive']
        assert not prepared['rating']['state']['schemes']
        assert not prepared['comparison']['state']['schemes']
        cases.append({'entity':entity,'own':own,'model':model})
    renewal_run('const cases='+json.dumps(cases,ensure_ascii=False)+r''';
for(const row of cases){
 const item={...oldApartment(),...row.entity};
 item.futureTransformation={apartmentId:item.apartmentId,ownDevelopment:row.own};
 item.reconstructionConditions=row.model;
 // Even an old, already received AI response cannot win over an official approval.
 item.reconstructionConditions.aiReview={version:'reconstruction-ai-v2',rating:{version:'renewal-rating-v3',status:'ready',points:4.5},
  comparison:{version:'renewal-comparison-v3',status:'ready',headline:'리모델링 비교',routeDecision:{status:'selected',method:'remodeling'}}};
 const before=JSON.stringify(item);
 for(const area of ['59','84','59']){
  const selected={...item,areaLabel:area};
  const html=zippickDevelopmentHtml(selected);
  assert.match(html,/추진위원회 승인/,item.name);
  assert.equal(zippickSectionRatingData(selected,'단지 변화',{}).points,2.5,item.name);
  assert.doesNotMatch(html,/공식 단계는 확인되지|진행은 판단할 수 없|두 방식의 AI 별점|재건축·리모델링 AI 비교|재건축·리모델링 가능성 검토|리모델링 비교/,item.name);
 }
 assert.equal(JSON.stringify(item),before);
}
''',extra=['zippickSectionRatingData'])


def test_municipal_whole_site_binding_cannot_leak_to_another_parcel_phase_or_identity():
    entity=next(e for e in ENTITIES if e['jibun']=='27')
    own=development.for_apartment(entity,day=DAY)
    project=own['projects'][0]
    assert project['jibun']=='33' and entity['jibun']=='27'
    assert project['stageEventDate']=='2026-09-22'
    assert project['sourceDate']=='2026-09-29'
    assert project['siteIdentityProof']['approvedAtDiscrepancy']
    assert project['matchMethod']=='municipal_named_complex_and_household_scope'
    assert development.official_site_identity_match(project,entity)
    for patch in ({'apartmentId':'other'},{'jibun':'28'},{'name':'주공18단지'},
                  {'legalDong':'쌍문동'},{'district':'노원구'},{'households':910},{'approvedAt':'1989-11-25'}):
        assert not development.official_site_identity_match(project,{**entity,**patch})
    incomplete=copy.deepcopy(project)
    incomplete['siteIdentityProof'].pop('locationMapUrl')
    assert not development.official_site_identity_match(incomplete,entity)
    ambiguous=copy.deepcopy(project)
    ambiguous['siteIdentityProof']['catalogueCandidateCount']=2
    assert not development.official_site_identity_match(ambiguous,entity)


def test_municipal_notice_updates_invalidate_shared_living_area_revision(tmp_path,monkeypatch):
    import living_area_sources as sources
    import shared_data
    import kakao_station_distances as stations
    monkeypatch.setattr(sources,'config',SimpleNamespace(ROOT=tmp_path))
    monkeypatch.setattr(sources,'DB_PATH',tmp_path/'registry.sqlite3')
    monkeypatch.setattr(sources,'BUNDLED_PATH',tmp_path/'snapshot.json')
    monkeypatch.setattr(shared_data,'revision',lambda:'same-raw-facts')
    monkeypatch.setattr(stations,'cache_revision',lambda:'same-stations')
    before=sources.revision()
    notice=tmp_path/'data/apartment_development_notices.json'
    notice.parent.mkdir();notice.write_text('{"projects":[{"stageLabel":"추진위원회승인"}]}')
    after=sources.revision()
    assert before!=after
    assert after==sources.revision()

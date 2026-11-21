import datetime as dt
import json
from pathlib import Path

import pytest
import apartment_development as d
from test_apartment_development import SUBJECT, project, registry
from test_report_renewal_titles import renewal_run

DAY=dt.date(2026,11,16)
ENTITIES=json.loads((Path(__file__).parent/'fixtures/development_stage_gaps_20261116.json').read_text())
EXPECTED={'11710100002363':3.5,'11305100003352':1.5,'11530100001997':1.5,
 '11320100000408':2,'11650100002842':2,'11650100002868':4,'11650100003013':2.5,
 '11650100002772':2,'11650100002813':1.5,'11710100002336':2.5,'11710100002281':3,
 '11710100002200':3,'11560100001010':1.5,'11560100001060':1.5,'11140100000123':2,
 '41370100007380':2,'41465100008433':3.5}


def test_actual_seventeen_gaps_have_source_bound_stars_and_render_without_comparison():
 idx=d.index();cases=[]
 for entity in ENTITIES:
  own=d.for_apartment(entity,day=DAY,registry=idx)
  if entity['apartmentId'] in EXPECTED:
   assert own['status']=='confirmed'
   assert own['rating']['points']==EXPECTED[entity['apartmentId']],entity['name']
   cases.append({'entity':entity,'own':own})
  elif entity['apartmentId']=='11530100001991':
   assert own['status']!='confirmed' and not own['projects']
  else:
   assert entity['name']=='점보' and own['stageDataStatus']=='no_records'
   assert own['rating']['points'] is None
 renewal_run('const cases='+json.dumps(cases,ensure_ascii=False)+r''';
 for(const row of cases){
  const item={...oldApartment(),...row.entity};
  item.futureTransformation={apartmentId:item.apartmentId,ownDevelopment:row.own};
  const rating=zippickDevelopmentRatingView(item),html=zippickDevelopmentHtml(item);
  assert.equal(rating.points,row.own.rating.points,item.name);
  assert.doesNotMatch(html,/재건축·리모델링 비교|두 방식의 AI 별점/);
  if(rating.usesCompletedHistory){
   assert.ok(html.includes(rating.sourceStage));
   assert.equal(html.match(/class="zpr-living-verdict zpr-development-stage">([^<]+)<\/span>/)?.[1],rating.sourceStage);
   assert.match(html,/접수·신청은 승인 완료로 계산하지 않아요/);
  }
 }
 ''')


def test_later_pending_step_scores_only_a_dated_completed_history():
 row=project(projectTypeLabel='리모델링',name='월계삼호4차 리모델링사업',stageLabel='사업계획승인 접수',
  stageHistory=[{'date':'2026-02-01','stageLabel':'건축심의','event':'건축심의 의결'},
   {'date':'2026-09-01','stageLabel':'사업계획승인','event':'사업계획승인 신청'}])
 own=d.for_apartment(SUBJECT,day=DAY,registry=registry(row))
 assert own['rating']['points']==3.5 and own['rating']['sourceStage']=='사업계획승인 접수'
 assert own['rating']['ratedSourceStage']=='건축심의' and own['rating']['usesCompletedHistory']
 row['stageHistory'][0]['date']='2027-01-01'
 assert d.for_apartment(SUBJECT,day=DAY,registry=registry(row))['rating']['points'] is None


def test_later_same_source_stage_supersedes_old_planning_but_keeps_evidence():
 old=project(id='older',sourceId='official-source',projectTypeLabel='정비사업',projectType='other',
  name='월계삼호4차',stageLabel='기획완료',stageAsOf='2024-01-01')
 new=project(id='newer',sourceId='official-source',stageLabel='조합설립인가',stageAsOf='2026-01-01')
 own=d.for_apartment(SUBJECT,day=DAY,registry=registry(old,new))
 assert own['rating']['points']==3 and len(own['projects'])==1 and len(own['evidence'])==2
 # A different procedure is a real conflict, even when its event is newer.
 old.update(projectTypeLabel='리모델링',name='월계삼호4차 리모델링사업')
 own=d.for_apartment(SUBJECT,day=DAY,registry=registry(old,new))
 assert own['rating']['code']=='project_type_conflict'


def test_same_name_wrong_parcel_correction_does_not_move_the_other_complex():
 row=next(r for r in d.index()['rows'] if r['id']=='seoul-plan-renewal:7046')
 assert row['jibun']=='23' and row['originalIdentity']['jibun']=='1058'
 assert row['identityCorrection']['evidenceUrl'].startswith('https://www.seoul.go.kr/')
 assert not row.get('matchedSubjectApartmentId')

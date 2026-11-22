"""Render every audited apartment through the actual report and star helpers."""
import argparse
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'pipeline'),str(ROOT/'tests')]
from test_report_renewal_titles import renewal_run


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('cases',type=Path)
    parser.add_argument('--expected-total',type=int,default=19268)
    args=parser.parse_args()
    cases=json.loads(args.cases.read_text())
    assert len(cases)==args.expected_total, 'full catalogue required'
    assert len({r['entity']['apartmentId'] for r in cases})==args.expected_total, 'unique catalogue required'
    if all(row['model']['aiReview'].get('method')=='common_rules' for row in cases):
        check=r'''
for(const row of cases){
 const item=oldApartment();Object.assign(item,row.entity);
 item.reconstructionConditions=row.model;
 item.futureTransformation={apartmentId:item.apartmentId,ownDevelopment:row.own};
 const view=row.model.aiReview,rating=view.rating;
 const html=zippickDevelopmentHtml(item),stars=zippickSectionRatingData(item,'단지 변화',{});
 assert.equal(view.method,'common_rules',item.apartmentId);assert.equal(view.paidCalls,0,item.apartmentId);
 assert.doesNotMatch(html,/AI 잠정|AI 별점|AI 비교|AI가|TypeSafe/,item.apartmentId);
 if(row.own.status==='confirmed'){
  assert.equal(zippickReconstructionHtml(item),'',item.apartmentId);
  assert.doesNotMatch(html,/가능성 검토의 공통 기준|두 방식의 별점/,item.apartmentId);
  assert.equal(rating.points,null,item.apartmentId);
  if(row.own.rating?.state==='ready')assert.equal(stars.points,row.own.rating.points,item.apartmentId);
 }else if(rating.status==='ready'){
  assert.equal(stars.points,rating.points,item.apartmentId);
  assert.equal(stars.ratio,rating.points/5,item.apartmentId);
  assert.ok(html.includes(rating.conclusionTitle || rating.headline),item.apartmentId);
  assert.match(html,/가능성 검토의 공통 기준|두 방식의 별점/,item.apartmentId);
  const method=rating.methods.find(m=>m.method===rating.possibilityDecision.method);
  assert.equal(rating.points,method.points,item.apartmentId);
  assert.equal(rating.points,rating.possibilityDecision.points,item.apartmentId);
  if(rating.partial){
   assert.equal(rating.assessmentScope,'partial_conditions',item.apartmentId);
   assert.match(stars.scoreText,/부분 평가/,item.apartmentId);
   assert.match(html,/확인된 조건 별점 · 부분 평가/,item.apartmentId);
   assert.match(rating.headline,/확인된 .* 조건/,item.apartmentId);
  }
  const word=rating.points>=3.5?'높게':rating.points>=2.5?'보통으로':'낮게';
  assert.ok(rating.headline.includes(word),item.apartmentId);
  assert.equal(rating.businessAssessment.status,'not_assessed',item.apartmentId);
  for(const reason of rating.conclusionReasons)assert.ok(html.includes(reason.text),item.apartmentId);
  const capacity=view.comparison?.capacityMetrics;
  if(capacity?.current>0 && capacity?.target>0){
   const conditionHtml=zippickReconstructionHtml(item);
   assert.ok(conditionHtml.includes(capacity.basisLabel),item.apartmentId);
   const target=capacity.target.toLocaleString('ko-KR',{maximumFractionDigits:2})+'%';
   assert.ok(conditionHtml.includes('<strong>'+target+'</strong>'),item.apartmentId);
  }
 }else{
  assert.equal(rating.points,null,item.apartmentId);
  assert.ok(!stars||stars.points==null,item.apartmentId);
  assert.doesNotMatch(html,/<td>0\.0\/5<\/td>/,item.apartmentId);
 }
}
'''
        import tempfile
        with tempfile.TemporaryDirectory(prefix='zippick-rule-render-') as directory:
            for start in range(0,len(cases),1000):
                part=Path(directory)/'cases.json'
                part.write_text(json.dumps(cases[start:start+1000],ensure_ascii=False,separators=(',',':')))
                renewal_run('const cases=JSON.parse(require("node:fs").readFileSync('+json.dumps(str(part))+',"utf8"));'+check,extra=['zippickSectionRatingData'])
        from collections import Counter
        print(json.dumps({'rendered':len(cases),'method':'common_rules','paidCalls':0,
            'ratingStatuses':dict(Counter(r['model']['aiReview']['rating']['status'] for r in cases))},ensure_ascii=False))
        raise SystemExit(0)
    renewal_run('const cases=JSON.parse(require("node:fs").readFileSync('+json.dumps(str(args.cases))+',"utf8"));'+r'''
let official=0,aiStars=0,unrated=0,hidden=0;
for(const row of cases){
 const item=oldApartment();Object.assign(item,row.entity);
 item.reconstructionConditions=row.model;
 item.futureTransformation={apartmentId:item.apartmentId,ownDevelopment:row.own};
 const html=zippickDevelopmentHtml(item),stars=zippickSectionRatingData(item,'단지 변화',{});
 const rating=row.model.aiReview.rating;
 assert.doesNotMatch(html,/zpr-ai-conclusion-chip|>AI 결론</,item.apartmentId);
 if(row.own.status!=='confirmed' && rating.routeDecision?.status==='selected'){
  assert.match(html,/data-zpr-step="재건축·리모델링 가능성 검토"/,item.apartmentId);
  assert.deepEqual(zippickSectionRatingData(item,'재건축·리모델링 가능성 검토',{}),stars,item.apartmentId);
  const age=row.model.aiReview.comparison.evidence?.find(row=>row.label==='연식·건축 규모 비교')?.yearsSinceApproval;
  if(Number.isInteger(age)&&age>=15)assert.ok(html.includes(`${age}년차로 건물이 오래돼`),item.apartmentId);
 }else{
  assert.doesNotMatch(html,/년차로 건물이 오래돼, 새로 짓거나 고칠 가능성/,item.apartmentId);
 }
 if(row.own.status==='confirmed'){
  official++;
  assert.doesNotMatch(html,/재건축·리모델링 비교|재건축·리모델링 AI 비교|두 방식의 AI 별점|재건축 판단 근거/,item.apartmentId);
  for(const project of row.own.projects) assert.ok(html.includes(project.stageLabel),item.apartmentId);
  if(row.own.rating?.state==='ready') assert.equal(stars.points,row.own.rating.points,item.apartmentId);
 }else if(rating.status==='ready'){
  aiStars++;
  assert.equal(stars.points,rating.points,item.apartmentId);
  assert.equal(stars.ratio,rating.points/5,item.apartmentId);
  assert.match(html,/두 방식의 AI 별점/,item.apartmentId);
  assert.match(zippickSectionRatingHtml(item,'단지 변화',{}),/AI 잠정평가/,item.apartmentId);
  assert.equal(rating.points,rating.methods.find(row=>row.method===rating.routeDecision.method).points,item.apartmentId);
  assert.equal(rating.points,rating.possibilityDecision.points,item.apartmentId);
  assert.equal(rating.headline,row.model.aiReview.comparison.headline,item.apartmentId);
  assert.ok(html.includes(rating.conclusionTitle || rating.headline),item.apartmentId);
  assert.ok(html.includes((rating.routeDecision.method==='reconstruction'?'재건축':'리모델링')+' · 선택'),item.apartmentId);
  assert.equal(rating.businessAssessment.status,'not_assessed',item.apartmentId);
  assert.equal(rating.businessAssessment.level,null,item.apartmentId);
  assert.doesNotMatch(rating.headline,/사업성은 (좋아요|보통이에요|낮아요)|실제 사업성은|먼저 검토/,item.apartmentId);
  for(const reason of rating.conclusionReasons||[]){
   assert.ok(html.includes(reason.label)&&html.includes(reason.text),item.apartmentId);
  }
 }else{
  unrated++;assert.equal(rating.points,null,item.apartmentId);
  if(rating.status==='insufficient'){
   const comparison=row.model.aiReview.comparison;
   const deferred=comparison.status==='ready'&&comparison.routeDecision?.status==='deferred';
   if(deferred){
    hidden++;
    assert.equal(stars,null,item.apartmentId);
    const age=row.model.aiReview.remodelingAge;
    if(age?.status==='met'&&age.ageConditionMet===true
        && row.own.status!=='completed_or_cancelled'){
     assert.match(html,/리모델링 검토 연한을 채웠어요/,item.apartmentId);
     assert.match(html,/리모델링 연한 검토/,item.apartmentId);
     assert.match(html,/data-zpr-step="재건축·리모델링 가능성 검토"/,item.apartmentId);
     assert.ok(html.includes(age.approvedAt),item.apartmentId);
    }else assert.equal(zippickReconstructionHtml(item),'',item.apartmentId);
    assert.doesNotMatch(html,/두 방식 중 더 맞는 쪽|두 방식의 AI 별점|재건축·리모델링 AI 비교/,item.apartmentId);
   }else assert.equal(stars.points,null,item.apartmentId);
   assert.doesNotMatch(html,/<td>0\.0\/5<\/td>/,item.apartmentId);
   if(!deferred&&rating.methods?.length)assert.match(html,/자료 부족/,item.apartmentId);
  }
 }
}
assert.equal(official+aiStars+unrated,cases.length);
assert.ok(hidden>0);
''',extra=['zippickSectionRatingData','zippickSectionRatingHtml'])
    from collections import Counter
    print(json.dumps({'rendered':len(cases),'ratingStatuses':dict(Counter(r['model']['aiReview']['rating']['status'] for r in cases)),
                      'official':sum(r['own']['status']=='confirmed' for r in cases)},ensure_ascii=False))

"""Verified renewal evidence in report wording and the common purchase verdict."""
import re

import pytest

from test_common_purchase_verdict import HTML, run


DEVELOPMENT_FUNCTIONS = [
    'zippickFarBuildings', 'zippickFarReferenceRange', 'zippickFarHeadroomCard', 'zippickPlanningHtml',
    'zippickSpecialRenewalScenario', 'zippickStationSiteOverlapHtml',
    'zippickDevelopmentArticleSignalAllowed', 'zippickOwnDevelopmentNewsAllowed',
    'zippickValidatedNewsBundle', 'zippickDevelopmentEvidenceText',
    'zippickDevelopmentExclusionText', 'zippickDevelopmentRows',
    'zippickConfirmedOwnDevelopmentRow', 'zippickOwnDevelopmentProgressRow',
    'zippickOwnDevelopmentRows', 'zippickOwnDevelopmentModel', 'zippickOwnDevelopmentZones',
    'zippickConfirmedOwnDevelopmentRows', 'zippickDevelopmentStageTier',
    'zippickDevelopmentProjectWord', 'zippickDevelopmentPolicyKind', 'zippickDevelopmentRatingView',
    'zippickDevelopmentCompletedOfficialZone', 'zippickActiveOfficialDevelopmentZones',
    'zippickDevelopmentIdentityKeys', 'zippickDevelopmentOfficialZoneSelfMatch',
    'zippickDevelopmentRatingBasisHtml', 'zippickReconstructionMilestone', 'zippickReconstructionProgressHtml', 'zippickReconstructionTimelineHtml', 'zippickDevelopmentHtml', 'zippickLocationHeading',
    'zippickReconstructionModel', 'zippickReconstructionFeasibility', 'zippickReconstructionPlanningData',
    'zippickRemodelingMilestones', 'zippickRemodelingMilestone', 'zippickRenewalSectionHeading',
    'zippickRenewalChoiceHeading', 'zippickRenewalRatingHtml',
    'zippickReconstructionHtml', 'zippickReconstructionVerdictCopy',
    'zippickReconstructionConclusion', 'zippickReconstructionReportHtml', 'zippickRenewalDirectionHeadline',
    'zippickRenewalDirectionRatings',
    'zippickSectionRatingHtml',
]


def renewal_run(script,extra=()):
    source = HTML.read_text()
    constants = re.findall(r'^    const ZIPPICK_(?:DEVELOPMENT_PATTERN|DEVELOPMENT_EXCLUDED_PATTERN|MINIMUM_ARTICLE_RECONSTRUCTION_AGE|OWN_DEVELOPMENT_BOUNDARY_TOLERANCE_METERS) = .*?;', source, re.M)
    constants.append(re.search(r'    const ZIPPICK_DEVELOPMENT_STAGE_RATINGS = \[.*?\n    \];', source, re.S).group())
    constants.append(re.search(r'    const ZIPPICK_RECONSTRUCTION_STAGE_RATINGS = \[.*?\n    \];', source, re.S).group())
    constants.append(re.search(r'    const ZIPPICK_REMODELING_STAGE_RATINGS = \[.*?\n    \];', source, re.S).group())
    constants.append(re.search(r'^    const compactText = .*?;', source, re.M).group())
    fixture = r'''
const esc=String, candidateDisplayName=item=>item.name;
const zpJosa=(word,a,b)=>word+a, zippickDevelopmentDistanceText=()=>'', zippickDevelopmentOfficialType=String;
const candidateNewsSourceLabel=()=>'', zippickDevelopmentBadge=()=>'';
const zippickSectionRatingData=(item)=>zippickDevelopmentRatingView(item);
function oldApartment(){
 const item=base();
 Object.assign(item,{apartmentId:'11350100002615',name:'검증아파트',province:'서울특별시',
  district:'노원구',region:'노원구',legalDong:'월계동',jibun:'12',buildingAge:39,households:910});
 item.locationScore.parts[1].details[1].score=15;
 item.locationScore.parts[0].details[0].reason='광운대역 경춘선 · 직선 347m';
 item.locationScore.parts[0].details[1].reason='서울녹천초등학교 · 261m 거리';
 return item;
}
function attach(item, word='재건축', stage='추진위원회승인'){
 const projectType=word==='리모델링'?'remodeling':'reconstruction';
 const rating=(projectType==='remodeling'?ZIPPICK_REMODELING_STAGE_RATINGS:ZIPPICK_RECONSTRUCTION_STAGE_RATINGS).find(row=>row.stages.includes(stage));
 const own={version:'apartment-development-v1',apartmentId:item.apartmentId,status:'confirmed',
  identity:{province:item.province,district:item.district,legalDong:item.legalDong,jibun:item.jibun},
  projects:[{name:`검증아파트 ${word}`,projectTypeLabel:word,stageLabel:stage,sourceUrl:'https://cleanup.seoul.go.kr/test'}],
  rating:rating?{state:'ready',sourceStage:stage,stageLabel:rating.label,points:rating.points,
   scoreText:`${rating.points.toFixed(1)}/5`,checkedAt:'2026-10-20',projectType,version:'own-development-stage-v3'}
   :{state:'missing',points:null,projectType,version:'own-development-stage-v3'}};
 item.futureTransformation={apartmentId:item.apartmentId,ownDevelopment:own};
 return item;
}
function calculation(v){
 const {insightHeadline,reviewHeadline,title,summary,summaryFactors,ownDevelopmentCopy,propertyHeading,propertyRenewalSummary,reconstructionInHeadline,...rest}=v;
 return rest;
}
'''
    if 'zippickSectionRatingData' in [*DEVELOPMENT_FUNCTIONS, *extra]:
        fixture = fixture.replace('const zippickSectionRatingData=(item)=>zippickDevelopmentRatingView(item);', '')
    run('\n'.join(constants)+fixture+script, extra=list(dict.fromkeys([*DEVELOPMENT_FUNCTIONS,*extra])))


@pytest.mark.parametrize('word', ['재건축', '리모델링'])
def test_all_stages_reach_headline_summary_and_detail_without_changing_any_calculation(word):
    renewal_run(r'''
const word=WORD;
const stages=word==='리모델링'?['추진위원회승인','조합설립인가','안전진단(1차)',
 '도시계획심의','건축심의','사업계획승인(리모델링허가)','이주','착공']
 :['현지조사통과','추진위원회승인','정비구역지정(추진위승인)','조합설립인가','사업시행인가','관리처분인가','이주','착공'];
for (const shift of [-4,0,4,12]) for (const stage of stages) {
 const item=oldApartment();item.priceComparison.shiftPp=shift;
 const original=verdict(item), originalScores=JSON.stringify(item.locationScore);
 attach(item,word,stage);
 const updated=verdict(item), copy=updated.ownDevelopmentCopy;
 assert.deepEqual(calculation(updated),calculation(original));
 assert.equal(JSON.stringify(item.locationScore),originalScores);
 assert.equal(updated.priceTitle,original.priceTitle);
 const stageHeadline=word==='재건축'?zippickReconstructionStageHeadline(stage,word):copy.headline;
 assert.ok(updated.reviewHeadline.includes(stageHeadline),updated.reviewHeadline);
 const heading=zippickOverallRatingHtml(updated,updated.label).match(/<h3[^>]*>(.*?)<\/h3>/)[1];
 const officialStage=word==='재건축'?stageHeadline:copy.remodelingPurchaseStage;
 assert.equal(heading.split(officialStage).length,2,heading);
 const primary=heading.replace(/<span class="zpr-overall-detail">[^<]*<\/span>/g,'');
 assert.ok(primary.includes(officialStage),heading);
 assert.ok(updated.summary.includes(copy.detail),updated.summary);
 assert.match(updated.summary,/39년차로 건물은 오래됐/);
 assert.match(updated.summary,/910세대.*광운대역.*347m.*서울녹천초등학교.*261m/);
 assert.ok(zippickLocationHeading(item,updated).includes(copy.detail));
 const section=zippickDevelopmentHtml(item);
 assert.ok(section.includes(`<h5>${copy.sectionHeading}</h5>`));
 if(stage==='추진위원회승인') assert.match(section,new RegExp(`<h5>${word} 추진위원회 승인을 받았어요`));
 if(stage==='정비구역지정(추진위승인)') assert.match(section,/<h5>재건축 정비구역이 지정됐고 추진위원회도 승인을 받았어요/);
 if(stage==='현지조사통과') assert.match(section,/<h5>재건축 현지조사를 통과했어요/);
 assert.doesNotMatch(section,/이 집 자체가 바뀐다|10년을 넘기는|추가분담금|기대가 이미 값에/);
 assert.match(section,/공식 현황 확인일 2026-10-20/);
 assert.equal(updated.reviewHeadline.split(/\.\s*/).filter(Boolean).length,word==='재건축'?3:2);
 assert.equal(zippickDevelopmentRatingView(item).points,item.futureTransformation.ownDevelopment.rating.points);
}
const remodel=verdict(attach(oldApartment(),'리모델링','사업계획승인(리모델링허가)'));
assert.match(remodel.reviewHeadline,/리모델링 사업계획이 승인됐어요/);
const pending=attach(oldApartment(),'리모델링','건축심의');
pending.priceComparison.status='pending';
assert.equal(verdict(pending).pending,true);
assert.match(verdict(pending).insightHeadline,/^리모델링은 건축심의 단계예요.*가격 비교 자료를 확인하고 있어요/);
'''.replace('WORD', repr(word)), extra=['zippickOverallRatingHtml'])


def test_approved_reconstruction_headline_explains_price_without_generalizing_age():
    renewal_run(r"""
const item=oldApartment();
item.buildingAge=48;
item.priceComparison.shiftPp=12;
const original=verdict(item);
assert.match(original.reviewHeadline,/단지 조건에 아쉬움이 있고 가격도 많이 비싸요/);

attach(item,'재건축','사업시행계획인가');
const approved=verdict(item);
assert.deepEqual(calculation(approved),calculation(original));
assert.equal(approved.reviewHeadline,
 '평균 거래 가격은 평소보다 높아요. 재건축 사업계획이 인가됐어요. 입지는 좋아요.');
assert.match(approved.propertyHeading,/건물이 오래된 점은 아쉬워요.*공사·입주 일정/);
assert.doesNotMatch(approved.propertyHeading,/48년차/);
const reportHeading=zippickLocationHeading(item,{...approved,purchaseAssessment:{},insightHeadline:approved.reviewHeadline});
assert.match(reportHeading,/건물이 오래된 점은 아쉬워요.*재건축 공사·입주 일정/);
assert.doesNotMatch(reportHeading,/사업시행계획 인가|사업계획이 인가/);
const unknownHeading=zippickLocationHeading(item,{...approved,purchaseAssessment:{},
  ownDevelopmentCopy:{...approved.ownDevelopmentCopy,state:"unknown"}});
assert.match(unknownHeading,/건물이 오래된 점은 아쉬워요/);
assert.doesNotMatch(unknownHeading,/사업시행계획 인가/);
assert.equal(approved.propertyRenewalSummary,'재건축 사업계획이 인가됐어요');

item.priceComparison.shiftPp=0;
assert.match(verdict(item).reviewHeadline,/평균 거래 가격은 평소 수준이에요/);
item.priceComparison.shiftPp=-4;
assert.match(verdict(item).reviewHeadline,/평균 거래 가격은 평소보다 낮아요/);
item.priceComparison.shiftPp=12;

const early=verdict(attach(structuredClone(item),'재건축','조합설립인가'));
assert.match(early.reviewHeadline,/재건축 조합 설립이 승인됐어요/);
const weakAccess=structuredClone(item);
weakAccess.locationScore.parts[0].details[0].score=30;
assert.match(verdict(weakAccess).reviewHeadline,/역이 멀어요/);
const unverified=structuredClone(item);
unverified.futureTransformation.ownDevelopment.identity.jibun='other';
assert.equal(verdict(unverified).reviewHeadline,original.reviewHeadline);
assert.equal(verdict(unverified).insightHeadline,original.insightHeadline);

const identity=Object.fromEntries(['apartmentId','province','district','legalDong','jibun'].map(key=>[key,item[key]]));
const plan={dataStatus:'ready',status:'approved_plan_verified',far:{approved:322.6},
 farEvidence:{approved:{scope:'project_only',sources:[{verified:true,url:'https://www.songpa.go.kr/test'}]}}};
item.reconstructionConditions={version:'reconstruction-conditions-v1',apartmentId:item.apartmentId,identity,
 redevelopmentPlanning:{complexId:item.apartmentId,planning:plan}};
assert.equal(verdict(item).floorAreaRatioText,'사업시행 인가 용적률은 322.6%예요');
plan.dataStatus='stale';
assert.equal(verdict(item).floorAreaRatioText,'용적률 확인 안 됨');
""")



def test_missing_price_and_trade_drop_keep_their_original_reason_and_rating():
    renewal_run(r'''
for (const kind of ['missing','trade_drop','missing_property','pending']) {
 const item=oldApartment();
 if(kind==='missing')item.priceComparison.status='insufficient_data';
 if(kind==='trade_drop')item.signals={status:'ok',recentDealCount:3,priorDealCount:20};
 if(kind==='missing_property')item.locationScore.parts=[];
 if(kind==='pending')item.priceComparison.status='pending';
 const before=verdict(item),after=verdict(attach(item));
 assert.deepEqual(calculation(after),calculation(before));
 if(kind==='missing')assert.match(after.reviewHeadline,/거래 자료가 부족해 가격은 판단하기 어려워요/);
 if(kind==='trade_drop')assert.equal(after.tradeEvidence,before.tradeEvidence);
 if(kind==='missing_property')assert.match(after.summary,/확인할 자료가 부족/);
 if(kind==='pending')assert.match(after.reviewHeadline,/불러오는 중이에요.*추진위원회가 승인을 받았어요/);
}
''')


@pytest.mark.parametrize('word', ['재건축', '리모델링'])
def test_price_comparison_headline_and_renewal_stage_remain_separate(word):
    renewal_run(r'''
const item=oldApartment();item.latestDealPriceEok=12;
item.valuation={status:'ready',latestTradeExcluded:true,
 fairPrice:{lowEok:9,centerEok:10,highEok:11},dataQuality:{sampleCount:8,periodMonths:6}};
const before=verdict(item);
const after=verdict(attach(item,WORD));
assert.equal(before.tone,'conditional');assert.equal(before.stars,3);
assert.deepEqual(calculation(after),calculation(before));
if(WORD==='재건축'){
 assert.match(after.reviewHeadline,/평소보다 낮지만, 최근 한 건은 단지 내 가격대보다 비쌌어요/);
 assert.match(after.reviewHeadline,/추진위원회가 승인을 받았어요/);
}else{
 assert.ok(after.reviewHeadline.startsWith(before.reviewHeadline+' '));
 assert.ok(after.reviewHeadline.includes(after.ownDevelopmentCopy.headline));
}
assert.doesNotMatch(after.reviewHeadline,/낮아요, 매수는/);
'''.replace('WORD', repr(word)))


def test_news_only_does_not_become_an_official_approval():
    renewal_run(r'''
for(const word of ['재건축','리모델링']) {
 const item=oldApartment(),before=verdict(item);
 item.relatedNews=[{scope:'complex',status:'confirmed',title:`검증아파트 ${word} 조합설립인가 추진`,
  url:'https://news.example.com/article'}];
 let after=verdict(item);
 assert.equal(after.ownDevelopmentCopy.state,'signal');
 assert.match(after.reviewHeadline,/추진 소식만 있고 공식 단계는 확인되지 않았어요/);
 assert.doesNotMatch(after.summary,/승인받|승인을 받/);
 assert.match(zippickDevelopmentHtml(item),/공식 단계는 확인되지 않았어요/);
 if(word==='리모델링') assert.doesNotMatch(zippickDevelopmentHtml(item),/재건축 일정/);
 assert.deepEqual(calculation(after),calculation(before));
 attach(item,word);item.futureTransformation.ownDevelopment.status='not_found';
 after=verdict(item);assert.equal(after.ownDevelopmentCopy.state,'signal');
 assert.match(zippickDevelopmentHtml(item),/공식 단계는 확인되지 않았어요/);
 delete item.futureTransformation;
 item.relatedNews[0].apartmentId='another';assert.equal(zippickOwnDevelopmentCopy(item),null);
 delete item.relatedNews[0].apartmentId;
 item.relatedNews[0].scope='area';assert.equal(zippickOwnDevelopmentCopy(item),null);
 item.relatedNews[0].scope='complex';item.relatedNews[0].title+= ' 취소';
 assert.equal(zippickOwnDevelopmentCopy(item),null);
}
''')


def test_renewal_direction_compares_only_the_published_reference_scores():
    renewal_run(r"""
const item=oldApartment();
const identity=Object.fromEntries(['apartmentId','province','district','legalDong','jibun'].map(key=>[key,item[key]]));
const regulatory={version:'renewal-regulatory-v1',identity,remodelingAssessment:{stars:3}};
const planning={farAssessment:{stars:1}};
item.reconstructionConditions={version:'reconstruction-conditions-v1',...identity,identity,
  redevelopmentPlanning:{complexId:item.apartmentId,planning},aiReview:{regulatoryComparison:regulatory}};
assert.equal(zippickRenewalDirectionHeadline(item),'재건축 여건은 나쁘고, 리모델링 여건은 보통이에요.');
regulatory.remodelingAssessment.stars=2;
assert.equal(zippickRenewalDirectionHeadline(item),'재건축과 리모델링 여건은 둘 다 나빠요.');
regulatory.methods=[{method:'remodeling',ageStatus:'not_yet'}];
assert.equal(zippickRenewalDirectionHeadline(item),'재건축 건축 여건은 불리한 편이에요.');
delete regulatory.methods;
regulatory.remodelingAssessment.stars=3;
planning.farAssessment.stars=5;
assert.equal(zippickRenewalDirectionHeadline(item),'재건축 여건은 좋고, 리모델링 여건은 보통이에요.');
planning.farAssessment.stars=3;
assert.match(zippickRenewalDirectionHeadline(item),/둘 다 보통이에요/);
planning.farAssessment.stars=null;
assert.equal(zippickRenewalDirectionHeadline(item),'재건축 여건은 아직 평가하기 어렵고, 리모델링 여건은 보통이에요.');
regulatory.statutoryAssessment={status:'insufficient',preliminaryReview:{kind:'comparison',
 verdict:{referencePoints:2,currentFar:270,targetFar:300}}};
assert.equal(verdict(item).propertyRenewalSummary,'참고 시나리오에서 재건축 여건은 나빠요. 리모델링 여건은 보통이에요.');
regulatory.statutoryAssessment.preliminaryReview.target={basis:'zone_limits_scenario',low:200,high:300};
assert.doesNotMatch(zippickRenewalDirectionHeadline(item),/재건축 여건은 나빠요/);

planning.farAssessment.stars=1;
regulatory.statutoryAssessment={status:'ready',stars:5,basis:'national_residential_maximum',targetFar:300,currentFar:180};
item.reconstructionConditions.feasibility={version:'reconstruction-feasibility-v1',status:'conditional',
 basisKind:'national_residential_maximum',direction:'favorable',reason:'현재 용적률과 법령상 최대치를 비교했어요.'};
assert.match(zippickReconstructionReportHtml(item),/<h5>재건축 여건은 좋고, 리모델링 여건은 보통이에요\.<\/h5>/);
assert.equal(verdict(item).propertyRenewalSummary,zippickRenewalDirectionHeadline(item));
assert.deepEqual(verdict(item).scores,verdict(oldApartment()).scores);
const active=attach(structuredClone(item),'재건축','조합설립인가');
assert.equal(verdict(active).propertyRenewalSummary,'재건축 조합 설립이 승인됐어요');
assert.doesNotMatch(zippickReconstructionReportHtml(item),/재건축 추진은 미확인이지만/);
regulatory.remodelingAssessment.stars=5;
assert.match(zippickReconstructionReportHtml(item),/<h5>재건축과 리모델링 여건은 둘 다 좋아요\.<\/h5>/);
delete regulatory.remodelingAssessment;
assert.equal(zippickRenewalDirectionHeadline(item),'재건축 건축 여건은 좋은 편이에요.');
regulatory.statutoryAssessment.status='insufficient';
assert.equal(zippickRenewalDirectionHeadline(item),'');
assert.doesNotMatch(zippickReconstructionReportHtml(item),/<h5>[^<]*추진은 미확인/);
regulatory.sourceState='connection_error';
assert.equal(zippickRenewalDirectionHeadline(item),'');
assert.equal(verdict(item).propertyRenewalSummary,undefined);
""", extra=['zippickFarBuildings', 'zippickFarHeadroomCard', 'zippickPlanningHtml'])


@pytest.mark.parametrize("has_score", [True, False])
def test_active_remodeling_combines_stage_and_its_own_assessment(has_score):
    renewal_run(r'''
const item=attach(oldApartment(),'리모델링','조합설립인가');
const identity=Object.fromEntries(['apartmentId','province','district','legalDong','jibun'].map(key=>[key,item[key]]));
const assessment=HAS_SCORE
 ? {title:'리모델링 잠재력은 보통이에요.',stars:3,reason:'최고 층수와 건폐율을 반영했어요.'}
 : {title:'리모델링은 증축 여건을 평가할 자료가 부족해요.',reason:'주거동 최고 층수 자료가 필요해요.'};
item.reconstructionConditions={version:'reconstruction-conditions-v1',...identity,identity,
 remodelingPlan:{existingHouseholds:605,plannedHouseholds:695,addedHouseholds:90,growthPercent:14.9,
  sourceUrl:'https://www.songpa.go.kr/www/contents.do?key=5851',sourceLabel:'송파구 건축계획안',
  comparison:{region:'송파구',count:4,medianGrowthPercent:11.6,direction:'higher',
   sizeMarginPercent:30,peers:[]}},
 aiReview:{regulatoryComparison:{version:'renewal-regulatory-v1',identity,
  headline:'재건축 사업성은 좋아요.',
  siteAssessment:{title:'재건축 사업성은 좋아요.',stars:5},
  remodelingAssessment:{...assessment,
    highestResidentialFloors:{value:21,method:'주거동 대조',sourceUrl:'https://www.data.go.kr/data/15106866/fileData.do'},
    maxAddedFloors:HAS_SCORE?3:null},
  sources:[{label:'주거동 층수',url:'https://www.data.go.kr/data/15106866/fileData.do'}]}}};
Object.assign(item.reconstructionConditions.aiReview.regulatoryComparison.remodelingAssessment,{
 scoreVersion:'potential-v1',verticalScore:HAS_SCORE?3:null,horizontalScore:3,verticalGrade:HAS_SCORE?'보통':null,
 buildingCoverage:{value:22},horizontalGrade:'보통',verticalEfficiency:HAS_SCORE?14.285714:null
});
const html=zippickDevelopmentHtml(item);
assert.doesNotMatch(html,/<table[^>]*aria-label="증축 방식별 잠재력"/);
const figures = [...html.matchAll(/<figure>([\s\S]*?)<\/figure>/g)].map(match => match[1]);
assert.equal(figures.length,2);
assert.match(figures[0], /<strong>수평증축<\/strong><span class="zpr-extension-grade">보통<\/span>\s*<span class="zpr-extension-score">3\/5<\/span>/);
assert.ok(figures[0].includes('건폐율이 22%로, 옆으로 넓힐 여건은 보통이에요.'));
const horizontal = item.reconstructionConditions.aiReview.regulatoryComparison.remodelingAssessment;
for (const [value, score, clause] of [[49.62,1,'높아 옆으로 넓힐 여건이 좋지 않아요'],[14,5,'낮아 옆으로 넓힐 여건이 좋아요']]) {
 Object.assign(horizontal,{buildingCoverage:{value},horizontalScore:score});
 assert.ok(zippickDevelopmentHtml(item).includes(`건폐율이 ${value}%로 ${clause}.`));
}
Object.assign(horizontal,{buildingCoverage:{value:22},horizontalScore:3});
assert.ok(figures[1].includes(HAS_SCORE ? 'zpr-extension-grade">보통' : 'zpr-extension-grade">미산정'));
assert.equal(html.includes('14.3%'),HAS_SCORE);
assert.match(html,/<table[^>]*aria-label="리모델링 주요 수치"[\s\S]*주거동 최고 층수<\/th><td><strong>21층/);
assert.match(html,/<summary>리모델링 근거 보기<\/summary>[\s\S]*https:\/\/www.data.go.kr\/data\/15106866\/fileData.do/);
assert.match(html,/<article class="zpr-active-renewal">[\s\S]*리모델링 평가[\s\S]*data-zpr-renewal-summary[\s\S]*<h5>리모델링 조합 설립이 승인됐어요\.[\s\S]*리모델링 진행 단계[\s\S]*조합 설립[\s\S]*추진 경과와 공식 자료[\s\S]*공식 자료 보기[\s\S]*<\/article>/);
assert.match(html,/aria-label="리모델링 진행 현황"/);
assert.ok(html.includes(`추진 단계 점수 ${item.futureTransformation.ownDevelopment.rating.scoreText} · 공식 현황 확인일`));
const enriched=zippickDevelopmentHtml({...item,reportHeadline:"리모델링 조합 설립이 승인됐어요. 입지는 좋아요."});
assert.doesNotMatch(enriched,/<h5>리모델링 조합 설립이 승인됐어요/);
assert.match(enriched,/data-zpr-renewal-summary[\s\S]*<h5>[^<]+<\/h5>[\s\S]*리모델링 진행 단계/);
assert.deepEqual(enriched.match(/<[^>]+>/g),html.match(/<[^>]+>/g));
assert.match(html,/aria-label="수평증축과 수직증축 개념도"[\s\S]*?<strong>수평증축<\/strong>[\s\S]*?<strong>수직증축<\/strong>/);
assert.equal(html.includes('최고 21층 건물 위에 최대 3층을 더하는 방안'),HAS_SCORE);
assert.doesNotMatch(html,/zpr-remodeling-chart/);
assert.match(html,/90세대\(14\.9%\)[\s\S]*605 → 695세대[\s\S]*송파구 단지 4곳의 중간값\(11\.6%\)보다 높아요/);
assert.doesNotMatch(html,/일반분양 예정/);
assert.ok(html.includes(assessment.reason));
assert.match(html,HAS_SCORE?/잠재력은 보통이에요/:/증축 여건은 자료를 더 확인해야 해요/);
assert.equal(html.includes('리모델링 잠재력 별점 5점 만점에 3점'),HAS_SCORE);
const numbered = zippickNumberSteps(html,item);
assert.match(numbered,/<span class="zpr-kicker">1\. 리모델링 진행 현황과 평가<\/span>/);
const summaryIndex = numbered.indexOf('data-zpr-renewal-summary');
assert.equal(numbered.slice(0,summaryIndex).includes('zpr-renewal-rating'),HAS_SCORE);
assert.equal((numbered.match(/class="zpr-renewal-option zpr-renewal-card"/g)||[]).length,1);
assert.doesNotMatch(numbered.slice(summaryIndex),/zpr-section-rating/);
assert.doesNotMatch(html,/재건축 평가|재건축 사업성|재건축과 리모델링 적용 기준 비교/);
const receipt=attach(structuredClone(item),'리모델링','건축심의');
const own=receipt.futureTransformation.ownDevelopment;
Object.assign(own.rating,{sourceStage:'사업계획승인 접수',usesCompletedHistory:true,ratedSourceStage:'건축심의',ratedStageDate:'2025-04-17'});
Object.assign(own.projects[0],{stageLabel:'사업계획승인 접수',stageHistory:[{stageLabel:'건축심의',date:'2025-04-17'}]});
const track=zippickDevelopmentHtml(receipt).match(/<ol [^>]*aria-label="리모델링 진행 단계"[\s\S]*?<\/ol>/)[0];
assert.equal((track.match(/건축 심의/g)||[]).length,1);
assert.match(track,/건축 심의<\/span>\s*<span[^>]*>완료<\/span>[\s\S]*aria-current="step"[\s\S]*사업계획승인 접수/);
item.futureTransformation.ownDevelopment.rating.state='missing';
const unscored=zippickDevelopmentHtml(item);
assert.doesNotMatch(unscored,/추진 단계 점수/);
assert.match(unscored,/data-zpr-renewal-summary[\s\S]*<h5>리모델링은 조합 설립 단계예요/);
assert.doesNotMatch(unscored,/<h5>[^<]*현재 공식 단계가 확인되지 않았어요/);
'''.replace('HAS_SCORE', 'true' if has_score else 'false'), extra=['zippickNumberSteps'])


def test_active_reconstruction_combines_stage_and_business_assessment():
    renewal_run(r'''
const item=attach(oldApartment(),'재건축','정비구역지정(추진위승인)');
item.futureTransformation.ownDevelopment.projects[0].stageHistory=[
 {stageLabel:'안전진단통과',date:'2023-01'},
 {stageLabel:'정비구역지정고시',date:'2026-01-15'},
 {stageLabel:'추진위원회승인',date:'2025-12-24',sourceUrl:'https://example.com/approval'},
 {stageLabel:'추진위원회승인',event:'승인 신청',date:'2026-02-28'},
];
const identity=Object.fromEntries(['apartmentId','province','district','legalDong','jibun'].map(key=>[key,item[key]]));
item.reconstructionConditions={version:'reconstruction-conditions-v1', ...identity, identity,
 aiReview:{regulatoryComparison:{version:'renewal-regulatory-v1',identity,
  headline:'재건축 건축 여력은 좋은 편이에요. 현재 용적률은 150%예요.',
  siteAssessment:{title:'재건축 건축 여력은 좋은 편이에요.',stars:5},
  ratioEvidence:{floorAreaRatio:{value:150,method:'건축물대장'}},
  capacityReview:{basisKind:'site_notice',targetFar:297.5,rows:[],sources:[],
    financialEstimate:{proportionalRate:74.42,publishedAt:'2026-10-15',noticeNumber:'2026-567',
      sourceUrl:'https://www.eum.go.kr/web/gs/gv/gvGosiDet.jsp?seq=645184',
      examples:[{existingAreasSqm:[84.70,84.75],newAreaSqm:84.99,minimumWon:366034800,maximumWon:391337600}]}}}}};

const html=zippickDevelopmentHtml(item);
assert.match(html,/<article class="zpr-active-renewal">\s*<div class="zpr-active-summary">[\s\S]*추진 단계[\s\S]*2\.5\/5[\s\S]*zpr-development-stage">정비구역 지정<\/span>[\s\S]*정비구역이 지정됐고 추진위원회도 승인을 받았어요[\s\S]*건축 여력 별점 5점 만점에 5점[\s\S]*건축 여력은 좋은 편이에요[\s\S]*<summary>건축 여력 근거 보기<\/summary>[\s\S]*<section class="zpr-density-criteria" aria-label="고시에 나온 추정분담금">[\s\S]*74\.42%[\s\S]*3\.66억~3\.91억 원[\s\S]*<section class="zpr-active-progress" aria-label="추진 경과와 공식 자료">[\s\S]*공식 자료 보기[\s\S]*<\/article>/);
assert.equal((html.match(/<details\b/g) || []).length,2);
assert.match(html, /zpr-renewal-track[\s\S]*<summary>전체 단계 보기<\/summary>/);
const table=html.match(/<table class="zpr-renewal-progress-table"[^>]*>[\s\S]*?<\/table>/)[0];
assert.equal((table.match(/scope="row"/g) || []).length,11);
assert.match(table,/<tr aria-current="step">\s*<td><span class="zpr-renewal-progress-number">4<\/span><\/td>\s*<th scope="row"><span class="zpr-renewal-progress-label">현재 단계<\/span>정비구역 지정\s*<\/th>\s*<td><time datetime="2026-01-15">2026\.01\.15<\/time>/);
assert.match(table,/<tr>\s*<td><span class="zpr-renewal-progress-number">3<\/span><\/td>\s*<th scope="row">추진위원회 승인\s*<\/th>\s*<td><a href="https:\/\/example\.com\/approval"[^>]*><time datetime="2025-12-24">2025\.12\.24<\/time>/);
assert.match(table,/<time datetime="2023-01">2023\.01<\/time>/);
assert.doesNotMatch(table,/2026\.02\.28/);
item.reconstructionConditions.redevelopmentPlanning={complexId:item.apartmentId,planning:{
  far:{conditionalMax:330},farEvidence:{conditionalMax:{ceiling:true,sources:[
    {ruleId:'max',noticeNumber:'공식 고시',verified:true}]}},
  conditions:[{ruleId:'upper',type:'public_contribution',description:'공공기여'},
    {ruleId:'max',type:'public_contribution',description:'공공기여'}],
  farAssessment:{basis:'conditionalMax',currentFar:150,targetFar:330,differencePp:180,stars:5},
}};
const single=zippickDevelopmentHtml(item);
assert.equal((single.match(/data-zpr-renewal-method="reconstruction"/g)||[]).length,1);
assert.doesNotMatch(single,/data-zpr-renewal-method="remodeling"/);
assert.match(single,/data-zpr-heading-ready>재건축 진행 현황과 평가<\/span>\s*<span class="zpr-section-rating zpr-renewal-rating"/);
item.reconstructionConditions.aiReview.regulatoryComparison.remodelingAssessment={stars:5,title:'리모델링은 증축 여건이 좋아요.',
  highestResidentialFloors:{value:15},maxAddedFloors:3};
assert.match(zippickRenewalDirectionHeadline(item),/재건축과 리모델링 여건은 둘 다 좋아요/);
const combined=zippickDevelopmentHtml(item);
assert.doesNotMatch(combined,/재건축과 리모델링 여건은 둘 다 좋아요/);
assert.match(combined,/리모델링 주요 수치/);
const [beforeRemodeling, afterRemodeling] = combined.split('data-zpr-renewal-method="remodeling"');
assert.match(beforeRemodeling,/data-zpr-renewal-method="reconstruction"[\s\S]*추진 경과와 공식 자료[\s\S]*공식 자료 보기/);
assert.doesNotMatch(afterRemodeling,/추진 경과와 공식 자료|공식 자료 보기/);
assert.equal((combined.match(/class="zpr-renewal-card"/g)||[]).length,2);
assert.match(combined,/<h6>재건축<\/h6>[\s\S]*?>5\.0\/5<\/span>[\s\S]*?<h6>리모델링 잠재력<\/h6>[\s\S]*?>5\.0\/5<\/span>/);
assert.match(combined,/최고 15층 건물 위에 최대 3층을 더하는 방안/);
assert.doesNotMatch(combined,/data-zpr-heading-ready>재건축 진행 현황과 평가<\/span>\s*<span class="zpr-section-rating"/);
assert.match(combined,/재건축 진행 현황과 평가[\s\S]*용적률 여력 별점 5점 만점에 5점[\s\S]*data-zpr-renewal-summary[\s\S]*<h5>재건축 정비구역이 지정됐고, 추진위원회도 승인을 받았어요\.<\/h5>[\s\S]*전체 단계 보기[\s\S]*용적률 330%로 재건축하면[^<]*<strong>약 120\.0% 늘어요[\s\S]*<summary>용적률 근거 보기<\/summary>/);
assert.equal((combined.match(/class="zpr-renewal-stage-preview"/g)||[]).length,1);
const displayedStage="재건축 정비구역이 지정됐고, 추진위원회도 승인을 받았어요.";
const enriched=zippickDevelopmentHtml({...item,reportHeadline:displayedStage+' 입지는 좋아요.'});
assert.doesNotMatch(enriched,/<h5>재건축 정비구역이 지정됐고, 추진위원회도 승인을 받았어요/);
assert.match(enriched,/<h5>재건축으로 늘릴 수 있는 면적은 적용할 용적률에 따라 달라져요[.]<\/h5>/);
assert.match(enriched,/전체 단계 보기/);
assert.match(enriched,/용적률 근거 보기/);
assert.deepEqual(enriched.match(/<[^>]+>/g),combined.match(/<[^>]+>/g));
assert.match(combined,/조건부 최대 330% 이하 · 공식 고시 · 공공기여/);
assert.doesNotMatch(combined,/>2\.5\/5<|<h5>재건축 사업성은/);
assert.doesNotMatch(combined.match(/<section[^>]*data-zpr-business-rated[^>]*>[\s\S]*?<\/section>/)[0], />5\/5</);
item.futureTransformation.ownDevelopment.status='not_found';
assert.doesNotMatch(zippickDevelopmentHtml(item),/zpr-active-renewal/);
''', extra=['zippickFarBuildings', 'zippickFarHeadroomCard', 'zippickPlanningHtml'])


def test_wrong_identity_unavailable_completed_and_unknown_stages_never_become_positive():
    renewal_run(r'''
for(const patch of [own=>own.apartmentId='another',own=>own.identity.jibun='13',
 own=>own.identity.legalDong='다른동',own=>own.identity.district='다른구',
 ...['error','stale','pending','not_found','completed_or_cancelled','not_applicable'].map(status=>own=>own.status=status)]) {
 const item=oldApartment(),before=verdict(item);attach(item);patch(item.futureTransformation.ownDevelopment);
 assert.deepEqual(verdict(item),before);
}
for(const stage of ['조합설립인가 신청','사업계획승인 예정']) {
 const item=attach(oldApartment(),'리모델링',stage),result=verdict(item);
 assert.equal(result.ownDevelopmentCopy.state,'unknown');
 assert.match(result.reviewHeadline,/공식 추진 단계는 확인되지 않았어요/);
 assert.doesNotMatch(result.summary,/승인받|승인을 받|계획이 승인됐/);
}
const unknown=verdict(attach(oldApartment(),'리모델링','알수없음'));
assert.equal(unknown.ownDevelopmentCopy.state,'unknown');
assert.match(unknown.reviewHeadline,/공식 추진 단계는 확인되지 않았어요/);
const young=attach(oldApartment());young.buildYear=new Date().getFullYear()-5;
assert.equal(zippickOwnDevelopmentCopy(young),null);
const mismatched=attach(oldApartment());mismatched.futureTransformation.apartmentId='another';
assert.equal(zippickOwnDevelopmentCopy(mismatched),null);
''')


def test_reentry_and_area_switch_recompute_copy_without_mutating_the_item():
    renewal_run(r'''
const item=attach(oldApartment()),saved=JSON.stringify(item);
for(const area of ['59.49㎡','84.98㎡','59.49㎡']) {
 const selected={...item,areaLabel:area};
 assert.match(verdict(selected).summary,/재건축 추진위원회 승인을 받았지만.*초기.*절차/);
}
assert.equal(JSON.stringify(item),saved);
item.futureTransformation.ownDevelopment.status='completed_or_cancelled';
assert.doesNotMatch(verdict(item).reviewHeadline,/재건축/);
''')


def test_forming_a_committee_or_reviewing_a_plan_does_not_claim_approval():
    renewal_run(r'''
for(const stage of ['추진위구성','추진위원회구성','조합설립','건축심의','도시계획심의']) {
 const item=attach(oldApartment(),'리모델링',stage),result=verdict(item);
 assert.doesNotMatch(result.summary,/승인|인가/);
 assert.equal(result.ownDevelopmentCopy.state,'confirmed');
}
''')


def test_stage_specific_copy_explains_remaining_uncertainty_without_changing_scores():
    renewal_run(r'''
const cases=[
 {word:'리모델링',stage:'도시계획심의',headline:/심의 단계.*일정.*불확실/,
  detail:/도시계획 심의 단계.*공사·입주 일정.*불확실/,noEarly:true},
 {word:'리모델링',stage:'도시계획위원회심의',headline:/심의 단계.*일정.*불확실/,
  detail:/도시계획 심의 단계.*공사·입주 일정.*불확실/,noEarly:true},
 {word:'리모델링',stage:'건축심의',headline:/심의 단계.*일정.*불확실/,
  detail:/건축심의 단계.*공사·입주 일정.*불확실/,noEarly:true},
 {word:'리모델링',stage:'안전진단(1차)',headline:/안전진단 단계.*일정.*불확실/,
  detail:/1차 안전진단 단계.*공사·입주 일정.*불확실/,noEarly:true},
 {word:'리모델링',stage:'안전진단(1차)통과',headline:/1차 안전진단을 통과했지만.*일정.*불확실/,
  detail:/1차 안전진단을 통과했지만.*공사·입주 일정.*불확실/,noEarly:true},
 {word:'재건축',stage:'안전진단통과',headline:/재건축 진단은 통과했어요/,
  detail:/안전진단을 통과했지만.*일정.*불확실/},
 {word:'재건축',stage:'추진위원회승인',headline:/추진위원회가 승인을 받았어요/,
  detail:/추진위원회 승인을 받았지만.*초기.*절차/},
 {word:'리모델링',stage:'조합설립인가',headline:/조합 설립 인가/,
  detail:/조합 설립을 승인받았지만.*공사까지.*절차/},
 {word:'리모델링',stage:'사업계획승인(리모델링허가)',headline:/사업계획이 승인됐어요/,
  detail:/사업계획이 승인됐지만.*일정.*알 수 없어요/},
 {word:'리모델링',stage:'이주',headline:/이주.*단계/,
  detail:/이주.*단계지만.*입주 시기.*알 수 없어요/},
 {word:'리모델링',stage:'착공',headline:/공사가 진행 중/,
  detail:/공사가 진행 중이지만.*입주 시기.*알 수 없어요/},
];
for(const c of cases){
 const item=oldApartment(),before=verdict(item);attach(item,c.word,c.stage);
 const after=verdict(item),section=zippickDevelopmentHtml(item);
 assert.deepEqual(calculation(after),calculation(before));
 assert.equal(zippickDevelopmentRatingView(item).points,item.futureTransformation.ownDevelopment.rating.points);
 assert.match(after.reviewHeadline,c.headline);
 assert.match(after.summary,c.detail);
 assert.match(zippickLocationHeading(item,after),c.detail);
 assert.ok(section.includes(`<h5>${after.ownDevelopmentCopy.sectionHeading}</h5>`));
 if(c.noEarly){
  assert.doesNotMatch(after.reviewHeadline,/초기/);
  assert.doesNotMatch(after.summary,/초기/);
  assert.doesNotMatch(after.ownDevelopmentCopy.sectionHeading,/초기/);
 }
 if(c.stage==='도시계획심의'){
  assert.match(section,/<h5>리모델링은 도시계획 심의 단계예요<\/h5>/);
  assert.match(section,/공식 현황 확인일 2026-10-20/);
  assert.match(section,/3\.0\/5/);
  assert.doesNotMatch(section,/후보지·대상지 선정/);
 }
}
''')


def test_same_official_stage_has_type_specific_score_and_old_scores_are_not_reused():
    renewal_run(r'''
for(const [word,expected] of [['재건축',1.5],['리모델링',3.0]]){
 const item=attach(oldApartment(),word,'도시계획심의');
 const rating=zippickDevelopmentRatingView(item);
 assert.equal(rating.points,expected);
 const fallback=oldApartment(),today=new Date().toISOString().slice(0,10);
 fallback.futureTransformation={apartmentId:fallback.apartmentId,subjectZoneReferences:[{
  id:'example',name:'검증아파트',projectTypeLabel:word,stageLabel:'도시계획심의',stage:'planning',
  containsSubject:true,zoneKind:'renewal',businessNameConfirmed:true,districtCode:'11350',
  distanceMeters:0,sourceUrl:'https://data.seoul.go.kr/official',sourceDate:today}]};
 assert.equal(zippickDevelopmentRatingView(fallback).points,expected);
 assert.equal(zippickDevelopmentRatingView(fallback).projectType,rating.projectType);
 const section=zippickDevelopmentHtml(item);
 assert.match(section,new RegExp(`${expected.toFixed(1)}/5`));
 if(word==='리모델링') {
  assert.match(section,/서울시 리모델링 절차 안내/);
  assert.match(section,/<td>도시계획 심의<\/td><td>3\.0 \/ 5<\/td>/);
  assert.doesNotMatch(section,/<td>후보지·대상지 선정<\/td>/);
 }
}
const stale=attach(oldApartment(),'리모델링','도시계획심의');
Object.assign(stale.futureTransformation.ownDevelopment.rating,
 {version:'own-development-stage-v2',points:1.5,stageLabel:'후보지·대상지 선정'});
assert.equal(zippickDevelopmentRatingView(stale).points,null);
assert.match(zippickDevelopmentHtml(stale),/리포트를 닫고 다시 열어 주세요/);
stale.futureTransformation.ownDevelopment.rating.version='own-development-stage-v3';
assert.equal(zippickDevelopmentRatingView(stale).points,null);
assert.equal(zippickDevelopmentRatingView(stale).code,'policy_mismatch');
const conflict=attach(oldApartment(),'리모델링','조합설립인가');
conflict.futureTransformation.ownDevelopment.projects.push({name:'검증아파트 재건축',
 projectTypeLabel:'재건축',stageLabel:'조합설립인가'});
conflict.futureTransformation.ownDevelopment.rating={state:'missing',points:null,
 code:'project_type_conflict',reason:'공식 자료에 서로 다른 사업 종류가 있어 단계별 점수를 매기지 않았어요.'};
const conflictHtml=zippickDevelopmentHtml(conflict);
assert.equal(zippickDevelopmentRatingView(conflict).points,null);
assert.match(conflictHtml,/사업 종류가 서로 달라 단지 변화 점수를 판단할 수 없어요/);
assert.doesNotMatch(conflictHtml,/단지 변화 별점 기준/);
assert.doesNotMatch(conflictHtml,/이 단지가 리모델링 대상입니다/);
assert.doesNotMatch(conflictHtml,/zpr-development-stage/);
''')


def test_reconstruction_progress_uses_the_official_stage_and_only_recorded_dates():
    renewal_run(r"""
const item=attach(oldApartment(),'재건축','사업시행계획인가 신청');
const own=item.futureTransformation.ownDevelopment;
const project=own.projects[0];
Object.assign(project, {
 stageEventDate:'2025-07-03', stageEventLabel:'사업시행계획인가 신청', checkedAt:'2025-10-01',
 stageHistory:[
  {stageLabel:'기본계획수립',date:'2010-03-01'},
  {stageLabel:'조합설립인가',date:'2024-02-29'},
  {stageLabel:'조합설립인가',date:'2025-02-29'},
  {stageLabel:'관리처분인가',event:'관리처분인가 신청',date:'2025-03-01'},
  {stageLabel:'준공인가',date:'2099-09-01'},
 ],
});
const html=zippickDevelopmentHtml(item);
assert.match(html, /<h6>재건축 진행 현황<\/h6>/);
assert.equal((html.match(/zpr-renewal-progress-number/g)||[]).length,11);
assert.equal((html.match(/aria-current="step"/g)||[]).length,1);
const current=html.match(/aria-current="step".*?<\/tr>/s)[0];
assert.match(current,/사업시행계획인가 신청/);
assert.match(current,/2025\.07\.03/);
assert.match(html,/2010\.03\.01/);
assert.match(html,/2024\.02\.29/);
assert.doesNotMatch(html,/2025\.02\.29|2025\.03\.01|2025\.10\.01|2099\.09\.01/);
for (const row of ZIPPICK_RECONSTRUCTION_STAGE_RATINGS) for (const stage of row.stages)
 assert.ok(zippickReconstructionMilestone(stage),stage);
project.stageLabel='미확인';
assert.doesNotMatch(zippickDevelopmentHtml(item),/aria-current="step"/);
assert.match(zippickDevelopmentHtml(item),/현재 위치를 확인하지 못했어요/);
own.status='completed_or_cancelled';
assert.doesNotMatch(zippickDevelopmentHtml(item),/재건축 진행 현황/);
assert.doesNotMatch(zippickDevelopmentHtml(attach(oldApartment(),'리모델링','조합설립인가')),/재건축 진행 현황/);
""")


def test_reconstruction_progress_renders_earlier_official_dates_and_links_to_source():
    renewal_run(r"""
const item=attach(oldApartment(),'재건축','사업시행계획인가');
const project=item.futureTransformation.ownDevelopment.projects[0];
const source='https://cleanup.seoul.go.kr/cafe/mainIndx/cleanup-prtnelapse/vscr.do?cafeId=test';
Object.assign(project, {
 stageEventDate:'2025-07-03',
 officialStageHistoryUrl:source,
 officialStageHistory:[
  {stageLabel:'정비구역지정',date:'2005-12-15'},
  {stageLabel:'조합설립추진위원회승인',date:'2003-12-29'},
  {stageLabel:'조합설립인가',date:'2013-12-19'},
  {stageLabel:'사업시행인가',date:'2025-07-05'},
  {stageLabel:'관리처분인가',date:'2025-08-01'},
 ],
});
const html=zippickDevelopmentHtml(item);
assert.match(html,/정비구역 지정[\s\S]*?2005\.12\.15/);
assert.match(html,/추진위원회 승인[\s\S]*?2003\.12\.29/);
assert.match(html,/조합 설립 인가[\s\S]*?2013\.12\.19/);
assert.match(html,/aria-current="step"[\s\S]*?2025\.07\.03/);
assert.doesNotMatch(html,/2025\.07\.05|2025\.08\.01/);
assert.ok(html.includes(`href="${source}"`));
""")


def test_reconstruction_track_shows_verified_completion_and_distinguishes_upcoming():
    renewal_run(r"""
const item=oldApartment();
const notice={verified:true,announcedAt:'2025-05-29',url:'https://www.eum.go.kr/',
  stageHistory:[{stageLabel:'정밀안전진단 통과',date:'2024-07',sourceUrl:'https://council.gm.go.kr/'}]};
const render=(stage, notice)=> {
  const completed=new Set();
  const progress=zippickReconstructionProgressHtml(item,notice,completed);
  return zippickReconstructionTimelineHtml(progress,stage,'','',completed);
};
let html=render('정비구역 지정',notice);
assert.match(html,/data-step-state="completed">[\s\S]*?✓[\s\S]*?안전진단[\s\S]*?>완료</);
assert.match(html,/data-step-state="current" aria-current="step">[\s\S]*?정비구역 지정[\s\S]*?>완료</);
assert.match(html,/data-step-state="upcoming">[\s\S]*?추진위원회 승인[\s\S]*?>예정</);
assert.match(html,/<time datetime="2024-07">2024\.07<\/time>/);
notice.stageHistory[0].stageLabel='안전진단 실시';
html=render('정비구역 지정',notice);
assert.doesNotMatch(html,/data-step-state="completed"/);
assert.match(html,/data-step-state="unknown">[\s\S]*?안전진단[\s\S]*?>기록 확인 전</);
""")


def test_reconstruction_changes_the_common_purchase_score_from_verified_evidence():
    renewal_run(r"""
function eligible() {
 const item=oldApartment();
 item.priceIdentityVerified=true;
 item.priceComparison.shiftPp=0;
 item.priceComparison.peers=Array.from({length:2},()=>({tier:0,transactionCount:7,yearlyRatios:{2024:95,2025:99}}));
 return item;
}
function planning(item, stars=5, scope='whole_site') {
 const identity=Object.fromEntries(['apartmentId','province','district','legalDong','jibun'].map(key=>[key,item[key]]));
 item.reconstructionConditions={version:'reconstruction-conditions-v1',apartmentId:item.apartmentId,identity,status:'reference_partial',
   projectPlan:{status:'not_found'},redevelopmentPlanning:{complexId:item.apartmentId,planning:{
     dataStatus:'ready',status:'current_only',conflicts:[],farAssessment:{
       basis:'national_residential_maximum',scope,stars,currentFar:160,targetFar:300,differencePp:140}}}};
 return item.reconstructionConditions.redevelopmentPlanning.planning;
}
function check(item, points, label, baseScore=3) {
 const v=verdict(item);
 assert.equal(v.reconstructionAdjustment?.points,points);
 assert.equal(v.stars,baseScore+(points||0));
 assert.equal(v.label,label);
 return v;
}
const pre=eligible();planning(pre);attach(pre).futureTransformation.ownDevelopment.status='not_found';
const baseline=check(eligible(),undefined,'조건부 검토');
const potential=check(pre,0.5,'조건부 검토');
assert.deepEqual(potential.scores,baseline.scores);
assert.match(potential.reviewHeadline,/건물이 오래됐어요\. 지금보다 더 넓게 지을 여유/);
const early=attach(eligible(),'재건축','추진위원회승인');
check(early,0.5,'조건부 검토');
planning(early);
const promoted=check(early,1,'매수 검토');
assert.equal(promoted.tone,'yes');
assert.match(promoted.reviewHeadline,/추진위원회가 승인을 받았어요.*사업성은 좋아요/);
assert.doesNotMatch(promoted.reviewHeadline,/매수는 신중히/);
assert.deepEqual(promoted.scores,baseline.scores);
const late=attach(eligible(),'재건축','사업시행계획인가');
assert.match(check(late,0.5,'조건부 검토').reviewHeadline,/사업계획이 인가됐어요/);
const weakPlan=planning(late,2);
weakPlan.farAssessment.differencePp=-10;
assert.match(check(late,0.5,'조건부 검토').reviewHeadline,/사업성은 안 좋아요/);
const integrated=eligible(), plan=planning(integrated);
plan.project={scope:'integrated',projectName:'검증 통합 정비사업',sources:[{
 verified:true,url:'https://www.eum.go.kr/test',announcedAt:'2025-06-01',noticeNumber:'고시 제1호'}]};
plan.farAssessment.basis='conditionalMax';
assert.match(check(integrated,1,'매수 검토').reviewHeadline,/통합 재건축 정비구역이 지정됐고/);
integrated.priceComparison.periodMonths=12;
assert.equal(check(integrated,1,'매수 검토').priceRatingCapped,true);
integrated.priceComparison.periodMonths=6;
integrated.signals={status:'ok',recentDealCount:2,priorDealCount:7};
check(integrated,0.5,'조건부 검토');
integrated.signals=eligible().signals;
function latest(item, price) {
 item.latestDealPriceEok=price;
 item.valuation={status:'ready',latestTradeExcluded:true,
  fairPrice:{lowEok:9,centerEok:10,highEok:11},dataQuality:{sampleCount:8,periodMonths:6}};
}
const officialOnly=attach(eligible(),'재건축','사업시행계획인가');
integrated.priceComparison.periodMonths=12;
integrated.priceComparison.shiftPp=-4;
for(const [item, points, label, average, projectCopy] of [
 [integrated,1,'매수 검토','평소보다 낮지만','통합 재건축 정비구역이 지정됐고, 건축 여건으로 보면 사업성은 좋아요'],
 [pre,0.5,'조건부 검토','평소 수준이지만','지금보다 더 넓게 지을 여유가 커서 재건축 여건은 좋은 편이에요'],
 [officialOnly,0.5,'조건부 검토','평소 수준이지만','재건축 사업계획이 인가됐어요'],
]) {
 latest(item,12);
 const result=check(item,points,label);
 assert.equal(result.priceDisagreement,true);
 const title=`평균 가격은 ${average}, 최근 한 건은 단지 내 가격대보다 비쌌어요. ${projectCopy}.`;
 assert.equal(result.reviewHeadline,title);
 for (const fact of projectCopy.replace('지정됐고, ', '지정됐어요. ').split('. ')) assert.ok(result.insightHeadline.includes(fact), fact);
 assert.ok(zippickOverallRatingHtml(result,label).includes(`<h3 class="zpr-overall-opinion">${result.insightHeadline}</h3>`));
}
pre.valuation.dataQuality.periodWidened=true;
assert.match(check(pre,0.5,'조건부 검토').reviewHeadline,/단지 내 과거 가격대보다 비쌌어요/);
integrated.signals={status:'ok',recentDealCount:2,priorDealCount:7};
check(integrated,0.5,'조건부 검토');
integrated.signals=eligible().signals;

pre.priceComparison.shiftPp=6;
const expensivePre=check(pre,0.5,'매수 보류',2);
assert.equal(expensivePre.reconstructionAdjustment.score,2.5);
latest(pre,8);
const reverse=check(pre,0.5,'조건부 검토');
assert.match(reverse.reviewHeadline,/평균 가격은 평소보다 높지만, 최근 한 건은 단지 내 가격대보다 쌌어요/);
delete pre.valuation;
delete pre.latestDealPriceEok;
pre.priceComparison.shiftPp=0;

plan.project.sources[0].verified=false;
check(integrated,undefined,'조건부 검토');

for(const edit of [
 (item,far)=>far.scope='representative_parcel',
 (item,far)=>far.stars=3,
 (item,far)=>far.differencePp=-1,
 (item,far)=>far.useRestriction='아파트 건축 별도 확인',
 (item,far)=>item.buildingAge=12,
 (item,far)=>item.reconstructionConditions.status='stale',
 (item,far)=>item.reconstructionConditions.redevelopmentPlanning.complexId='other',
 (item,far)=>item.futureTransformation.ownDevelopment.status='completed_or_cancelled',
]) {
 const item=eligible(), plan=planning(item);
 attach(item).futureTransformation.ownDevelopment.status='not_found';
 edit(item,plan.farAssessment);
 check(item,undefined,'조건부 검토');
}
for(const edit of [
 item=>{item.priceComparison.shiftPp=6},
 item=>{item.priceComparison.status='insufficient_data'},
 item=>{item.priceIdentityVerified=false},
 item=>{item.futureTransformation.ownDevelopment.projects[0].sourceUrl='https://example.com/news'},
 item=>{item.futureTransformation.ownDevelopment.rating.code='project_type_conflict'},
 item=>{attach(item,'리모델링','착공')},
]) {
 const item=attach(eligible(),'재건축','사업시행계획인가');
 edit(item);
 assert.equal(verdict(item).reconstructionAdjustment,undefined);
}
const headline=zippickOverallRatingHtml(promoted,promoted.label);
assert.match(headline,/zpr-verdict-tag is-yes is-graded">[\s\S]*?zpr-verdict-tag-grade">좋음<\/span>/);
assert.match(headline,/사업성은 좋아요/);
""", extra=['zippickOverallRatingHtml'])


def test_verified_approval_uses_only_the_same_project_scope_for_the_purchase_bonus():
    renewal_run(r"""
const item=attach(oldApartment(),'재건축','사업시행계획인가');
item.priceIdentityVerified=true;
item.priceComparison.peers=Array.from({length:2},()=>({tier:0,transactionCount:7,yearlyRatios:{2024:95,2025:99}}));
const identity=Object.fromEntries(['apartmentId','province','district','legalDong','jibun'].map(key=>[key,item[key]]));
const ref={verified:true,url:'https://www.songpa.go.kr/test'};
const current={currentFar:138,sourceUrl:'https://www.si.re.kr/official-study.pdf'};
const plan={dataStatus:'ready',status:'approved_plan_verified',partialCoverage:true,conflicts:[],far:{approved:322.6},
 farEvidence:{approved:{scope:'project_only',sources:[ref]}},
 farAssessment:{basis:'approved',scope:'project_only',stars:5,targetFar:322.6,currentFar:138,
  differencePp:184.6,currentFarSource:current}};
item.reconstructionConditions={version:'reconstruction-conditions-v1',apartmentId:item.apartmentId,
 identity,redevelopmentPlanning:{complexId:item.apartmentId,planning:plan}};
const good=verdict(item);
assert.equal(good.reconstructionAdjustment.points,1);
assert.equal(good.label,'매수 검토');
assert.match(good.reviewHeadline,/평소보다 낮아요.*사업계획이 인가됐고.*인가된 용적률을 보면 사업성은 좋아요/);
assert.match(good.reason,/인가 용적률 322.6%와 같은 범위의 기존 용적률 138%/);
assert.equal(good.scores.property,verdict(oldApartment()).scores.property);
for (const breakIt of [
 p=>{delete p.farAssessment.currentFarSource;},
 p=>{p.farAssessment.scope='representative_parcel';},
 p=>{p.farAssessment.reviewStatus='needsReview';},
 p=>{p.farAssessment.currentFarSource.sourceUrl='https://example.com/estimate';},
 p=>{p.farAssessment.currentFar=154.65;},
 p=>{p.farEvidence.approved.sources[0].verified=false;},
 p=>{p.farAssessment.stars=2;},
 p=>{p.conflicts=['conflict'];},
]) {
 const copy=structuredClone(item);
 breakIt(copy.reconstructionConditions.redevelopmentPlanning.planning);
 const result=verdict(copy);
 assert.equal(result.reconstructionAdjustment.points,0.5);
 assert.equal(result.label,'조건부 검토');
 assert.doesNotMatch(result.reviewHeadline,/사업성은 좋아요/);
}
item.priceComparison.shiftPp=12;
const expensive=verdict(item);
assert.equal(expensive.reconstructionAdjustment,undefined);
assert.match(expensive.reviewHeadline,/평소보다 높아요.*사업계획이 인가됐고/);
""")

def test_reconstruction_headline_covers_pending_late_and_terminal_stages():
    renewal_run(r"""
const cases={
 '기본계획 수립': /기본계획이 수립됐어요/,
 '신속통합기획 착수': /계획을 마련하는 초기 단계/,
 '후보지선정': /대상지로 선정됐고/,
 '재건축진단 실시': /진단이 진행 중/,
 '안전진단 통과': /진단은 통과/,
 '주민공람': /주민 의견을 받고/,
 '도시계획위원회 심의': /계획을 도시계획위원회에서 심의/,
 '정비구역 지정': /정비구역이 지정됐어요/,
 '추진위원회 구성': /추진위원회 구성 단계/,
 '추진위원회 승인': /추진위원회가 승인을 받았어요/,
 '조합설립인가': /조합 설립이 승인됐어요/,
 '사업시행자지정(신탁사)': /사업시행자가 지정됐어요/,
 '건축심의': /건축계획을 심의 중/,
 '사업시행계획인가 신청': /사업계획을 제출했고, 인가를 기다리고/,
 '사업시행계획인가': /사업계획이 인가됐어요/,
 '관리처분 준비': /새집 배정 계획을 준비 중/,
 '관리처분인가 신청': /새집 배정 계획을 제출했고, 인가를 기다리고/,
 '관리처분계획인가': /새집 배정 계획이 인가됐어요/,
 '이주 중': /주민들이 이주 중/,
 '철거완료': /기존 건물 철거가 끝났어요/,
 '착공': /공사가 시작됐어요/,
 '분양': /일반분양 단계/,
 '부분준공인가': /일부 건물이 준공 승인/,
 '사업 중단': /사업이 중단됐어요/,
};
for(const [stage,expected] of Object.entries(cases)) {
 const item=attach(oldApartment(),'재건축',stage);
 const result=verdict(item);
 assert.match(result.reviewHeadline,expected,stage);
 assert.match(result.reviewHeadline,/평소보다 낮아요/);
 assert.doesNotMatch(result.reviewHeadline,/단지 조건에 아쉬움/);
 const html=zippickOverallRatingHtml(result,result.label);
 assert.match(result.insightHeadline,expected,stage);
 assert.ok(html.includes(`<h3 class="zpr-overall-opinion">${result.insightHeadline}</h3>`),stage);
}
for(const [stage,expected] of [
 ['준공인가',/준공됐어요/],['입주완료',/입주가 시작됐어요/],['정비구역 해제',/취소되거나 해제/],
]) {
 const item=attach(oldApartment(),'재건축',stage);
 const own=item.futureTransformation.ownDevelopment;
 own.status='completed_or_cancelled'; own.terminalProjects=own.projects; own.projects=[];
 const result=verdict(item);
 assert.match(result.reviewHeadline,expected);
 assert.equal(result.reconstructionAdjustment,undefined);
}
const duplicate=attach(oldApartment(),'재건축','정비구역지정');
const own=duplicate.futureTransformation.ownDevelopment;
own.projects.push({...own.projects[0],stageLabel:'착공'});
assert.match(verdict(duplicate).reviewHeadline,/현재 재건축 단계를 확인하기 어려워요/);
own.projects=[{...own.projects[0],stageLabel:'착공',sourceUrl:'https://example.com/news'}];
assert.doesNotMatch(verdict(duplicate).reviewHeadline,/정비구역이 지정됐어요|공사가 시작됐어요/);
""",extra=['zippickOverallRatingHtml'])


def test_purchase_bonus_uses_report_rating_even_if_legacy_plan_rating_differs():
    renewal_run(r'''
const item=oldApartment();
item.priceIdentityVerified=true;
item.priceComparison.shiftPp=0;
item.priceComparison.peers=Array.from({length:2},()=>({tier:0,transactionCount:7,yearlyRatios:{2024:95,2025:99}}));
const identity=Object.fromEntries(['apartmentId','province','district','legalDong','jibun'].map(key=>[key,item[key]]));
const verified={basis:'conditionalMax',scope:'whole_site',currentFar:195.23,targetFar:330,differencePp:134.77,status:'ready',stars:4};
const project={scope:'integrated',sources:[{verified:true,url:'https://www.eum.go.kr/test',announcedAt:'2025-05-29'}]};
item.reconstructionConditions={version:'reconstruction-conditions-v1',apartmentId:item.apartmentId,identity,status:'reference_partial',
 statutoryAssessment:verified,redevelopmentPlanning:{complexId:item.apartmentId,planning:{project,dataStatus:'ready',
 status:'conditional_upgrade_verified',conflicts:[],farAssessment:{...verified,stars:5}}}};
const score=()=>verdict(item).reconstructionAdjustment;
assert.equal(score().reconstructionStars,4);
assert.equal(score().points,1);
assert.equal(verdict(item).label,'매수 검토');
item.priceComparison.periodMonths=12;
item.priceComparison.shiftPp=6;
const expensive=verdict(item);
assert.equal(expensive.tone,'hold');
assert.equal(expensive.stars,2.5);
assert.equal(expensive.reconstructionAdjustment.reconstructionStars,4);
item.priceComparison.periodMonths=6;
item.priceComparison.shiftPp=0;
Object.assign(verified,{stars:3,currentFar:250,differencePp:80});
assert.equal(score().reconstructionStars,3);
assert.equal(score().points,0.5);
Object.assign(verified,{status:'insufficient',stars:null,preliminaryReview:{verdict:{referencePoints:5}}});
assert.equal(score().favorable,false);
assert.equal(score().reconstructionStars,null);
''')


def test_official_renewal_purchase_title_prioritizes_project_price_and_remaining_decision():
    renewal_run(r'''
const cases = [
  ['재건축','정비구역지정', /^재건축 정비구역이 지정됐어요/, /입주까지 기다릴 기간과 분담금/],
  ['재건축','사업시행계획인가', /^재건축 사업계획이 인가됐어요/, /인가된 새 아파트 계획과 분담금/],
  ['리모델링','조합설립인가', /^리모델링 조합 설립이 승인됐어요/, /입주까지 기다릴 기간과 분담금/],
  ['리모델링','사업계획승인 접수', /^리모델링 사업계획 승인 신청이 접수됐어요/, /입주까지 기다릴 기간과 분담금/],
  ['리모델링','리모델링허가', /^리모델링 허가를 받았어요/, /승인된 리모델링 내용과 분담금/],
  ['리모델링','착공', /^리모델링 공사가 진행 중이에요/, /남은 분담금과 입주 일정/],
];
for (const [word,stage,start,next] of cases) {
 const item=oldApartment();
 for (const shift of [-4,0,12]) {
  item.priceComparison.shiftPp=shift;
  const base=verdict(item), v=verdict(attach(structuredClone(item),word,stage));
  const title=v.insightHeadline;
  assert.match(title,start);
  assert.match(title,shift<0 ? /평소보다 낮아요/ : shift===0 ? /평소 수준이에요/ : /평소보다 높아요/);
  assert.match(title,shift>0 ? stage==='착공' ? /남은 분담금을 더해.*입주 일정/ : /분담금까지 더한 비용/ : next);
  assert.doesNotMatch(title,/주거 여건|단지 조건|오래됐|입지가 좋/);
  const html=zippickOverallRatingHtml(v,v.label);
  assert.ok(html.includes(`<h3 class="zpr-overall-opinion">${title}</h3>`));
  assert.deepEqual(v.scores,base.scores);
  assert.equal(v.label,base.label);
 }
}
const remodeling=attach(oldApartment(),'리모델링','사업계획승인 접수');
remodeling.futureTransformation.ownDevelopment.projects[0].sourceUrl='https://example.com/news';
assert.doesNotMatch(verdict(remodeling).insightHeadline,/신청이 접수/);
const historical = attach(oldApartment(),'리모델링','조합설립인가');
historical.futureTransformation.ownDevelopment.projects[0].stageEvidenceScope='historical_milestone';
assert.match(verdict(historical).insightHeadline,/^리모델링 조합 설립 인가 이력이 있어요.*현재 추진 상황과 분담금/);
const planned = attach(oldApartment(),'리모델링','사업계획승인 예정');
assert.doesNotMatch(verdict(planned).insightHeadline,/계획이 승인됐|신청이 접수/);
const withdrawn = attach(oldApartment(),'리모델링','사업계획승인');
const own = withdrawn.futureTransformation.ownDevelopment;
own.status='completed_or_cancelled'; own.terminalProjects=own.projects; own.projects=[];
assert.doesNotMatch(verdict(withdrawn).insightHeadline,/리모델링|분담금/);
''',extra=['zippickOverallRatingHtml'])


def test_partial_report_shows_verified_renewal_stage_while_prices_load():
    renewal_run(r'''
const zippickDevelopmentWithPlanningHtml=()=>'<section>건축 검토</section>';
const item=attach(oldApartment(),'리모델링','조합설립인가');
const identity=Object.fromEntries(['apartmentId','province','district','legalDong','jibun'].map(key=>[key,item[key]]));
item.reconstructionConditions={version:'reconstruction-conditions-v1',apartmentId:item.apartmentId,identity};
item.reportScope='renewal_only';
item.priceDataCollection={status:'collecting'};
assert.match(candidateZippickReportHtml(item),/<h3[^>]*>리모델링 조합 설립이 승인됐어요\. 가격 비교 자료를 확인하고 있어요\./);
item.priceDataCollection.status='error';
assert.match(candidateZippickReportHtml(item),/<h3[^>]*>리모델링 조합 설립이 승인됐어요\. 실거래 자료를 불러오지 못했어요\./);
delete item.futureTransformation;
assert.doesNotMatch(candidateZippickReportHtml(item),/zpr-overall-opinion/);
assert.match(candidateZippickReportHtml(item),/가격 자료 다시 불러오기/);
''',extra=['candidateZippickReportHtml'])


def test_reference_headroom_states_the_assumed_far_in_the_conclusion_without_a_badge():
    renewal_run(r'''
const planning={far:{}, farEvidence:{}};
const statutoryAssessment={status:'insufficient',basis:'national_residential_maximum',
  preliminaryReview:{
    kind:'comparison', current:{low:207.41,high:207.41,label:'추정한 현재 용적률'},
    target:{low:300,high:300,label:'대표 필지 용도지역의 법령상 최대'},
    verdict:{currentFar:207.41,targetFar:300,referencePoints:3}
  }};
const regulatory={statutoryAssessment};
const expected='용적률 300%로 재건축하면 같은 대지에서 용적률 산정 연면적이 <strong>약 44.6% 늘어요.</strong>';
for (const summary of [null,{text:'재건축 조합 설립이 승인됐어요',timeline:''}]) {
  const html=zippickPlanningHtml({planning},regulatory,'',summary,true);
  assert.match(html,/용적률 여력 별점 5점 만점에 3점/);
  assert.match(html,/참고 기준으로 보면 재건축 잠재력은 보통이에요/);
  assert.ok(html.indexOf('재건축 잠재력은 보통이에요') < html.indexOf(expected));
  assert.doesNotMatch(html,/zpr-far-basis|이 기준으로 보면/);
  assert.match(html,/<summary>참고 시나리오 근거 보기<\/summary>/);
}
const standalone = zippickPlanningHtml({planning},regulatory);
assert.equal(standalone.split(expected).length,2);
Object.assign(statutoryAssessment.preliminaryReview.verdict,{targetFar:200,referencePoints:1});
assert.match(zippickPlanningHtml({planning},regulatory),/용적률 200%로 재건축하면.*약 3\.6% 줄어요/);
''', extra=['zippickFarBuildings', 'zippickFarHeadroomCard', 'zippickPlanningHtml'])


def test_reconstruction_preview_reuses_verified_table_dates():
    renewal_run(r"""
const item = attach(oldApartment(), '재건축', '사업시행자지정');
Object.assign(item.futureTransformation.ownDevelopment.projects[0], {
  stageAsOf:'2025-05-29',
  sourceUrl:'https://www.eum.go.kr/web/gs/gv/gvGosiDet.jsp?seq=611908',
  stageHistory:[{stageLabel:'정비구역 지정',date:'2025-05-29',
    sourceUrl:'https://www.eum.go.kr/web/gs/gv/gvGosiDet.jsp?seq=611908'}],
});
const dates = new Map(), done = new Set();
const table = zippickReconstructionProgressHtml(item, null, done, false, dates);
assert.equal(dates.get('designation'), '2025-05-29');
assert.equal(dates.get('association'), '2025-05-29');
const timeline = zippickReconstructionTimelineHtml(table, '사업시행자지정', '', '사업시행자 지정', done, false, dates);
assert.match(timeline, /aria-current="step"[\s\S]*?<time class="zpr-renewal-track-date" datetime="2025-05-29">2025\.05\.29/);
assert.match(table, /href="https:\/\/www\.eum\.go\.kr/);
assert.match(table, /날짜 미확인/);
""")

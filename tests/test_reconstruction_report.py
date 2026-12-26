"""Render the real report helpers and exercise async identity/area transitions."""
import json

from test_report_loading import run_js
from test_report_renewal_titles import renewal_run

NAMES = ["zippickCurrentFarDisplay", "zippickReconstructionSourceIsOfficial", "zippickOwnDevelopmentModel", "zippickReconstructionModel", "zippickReconstructionFeasibility", "zippickReconstructionHtml", "zippickRenewalChoiceHeading", "zippickRenewalRatingHtml", "refreshZippickReconstruction"]
NAMES += ["zippickReconstructionPlanningData", "zippickPlanningHtml", "zippickFarBuildings",
          "zippickFarReferenceRange", "zippickFarHeadroomCard", "zippickSpecialRenewalScenario",
          "zippickStationSiteOverlapHtml"]
HARNESS = """
const esc=value=>String(value).replaceAll('<','&lt;'), spinnerHtml=()=>'<span>loading</span>';
const item={apartmentId:'complex-3',name:'예시3단지',legalDong:'월계동',jibun:'320-11',areaLabel:'59'};
const model=(patch={})=>({version:'reconstruction-conditions-v1',apartmentId:item.apartmentId,
 identity:{legalDong:item.legalDong,jibun:item.jibun},status:'basis_missing',grade:'unknown',
 heading:'현재 용적률은 확인됐지만 늘릴 수 있는 규모는 아직 판단할 수 없어요',reason:'적용 기준 미확인',
 limitation:'용적률만으로 수익을 확정할 수 없어요.',summary:'',
 profile:{scope:'whole_registered_site',floorAreaRatio:160,buildingCoverageRatio:18,landAreaSqm:40000,
 sourceUrl:'https://www.data.go.kr/data/15134735/openapi.do',fetchedAt:'2026-11-11'},...patch});
const rows=[item,{...item,areaLabel:'84'},{...item,apartmentId:'complex-2',jibun:'320-9'}];
const candidateRowsForLookup=()=>rows;
const tick=()=>new Promise(resolve=>setImmediate(resolve));
"""


def test_household_plan_covers_growth_total_only_and_general_sale():
    run_js(NAMES, HARNESS + """
const supply={existingHouseholds:4494,plannedHouseholds:6787,
 plannedFloorAreaRatio:297.5,zoningPlanFloorAreaRatioLimit:247.6,
 sourceUrl:'https://www.eum.go.kr/web/gs/gv/gvGosiDet.jsp?seq=645184',sourceLabel:'서울시 고시'};
item.reconstructionConditions=model({reconstructionSupply:supply});
let html=zippickReconstructionHtml(item);
assert.match(html,/기존 4,494세대에서 <strong>2,293세대\\(51%\\)<\\/strong> 늘리는 계획이에요/);
assert.ok(html.includes('건축계획 용적률 <strong>297.5%</strong> · 정비계획 상한 247.6%'));
assert.doesNotMatch(html,/일반분양 계획/);
item.reconstructionConditions=model({reconstructionSupply:{...supply,existingHouseholds:undefined,generalSaleHouseholds:1200}});
html=zippickReconstructionHtml(item);
assert.match(html,/재건축 후 <strong>총 6,787세대<\\/strong>로 계획돼 있어요/);
assert.match(html,/일반분양 계획 1,200세대/);
assert.doesNotMatch(html,/늘리는 계획/);
const zippickDevelopmentPolicyKind=()=> 'reconstruction';
const identity={apartmentId:item.apartmentId,legalDong:item.legalDong,jibun:item.jibun};
item.futureTransformation={ownDevelopment:{version:'apartment-development-v1',apartmentId:item.apartmentId,
 status:'confirmed',identity,projects:[{projectType:'reconstruction'}]}};
const title='재건축 건축 여력은 공식 용적률 297.5%를 적용하면 좋은 편이에요.';
item.reconstructionConditions=model({identity,reconstructionSupply:supply,
 aiReview:{rating:{calculationVersion:'renewal-evidence-rules-v3'},regulatoryComparison:{version:'renewal-regulatory-v1',identity,headline:title,
 observed:{floorAreaRatio:231.7,buildingCoverageRatio:19},
 siteAssessment:{title,stars:4,coverageImpact:'건폐율을 함께 반영해 4점이 됐어요.'}}}});
html=zippickReconstructionHtml(item);
const [summary,evidence]=html.split('<summary>건축 여력 근거 보기</summary>');
assert.match(summary,/재건축 건축 여력은 좋은 편이에요/);
assert.match(summary,/건축계획 용적률.*297.5%/);
const metrics=summary.split('aria-label="재건축 주요 수치"')[1].split('</table>')[0];
assert.ok(metrics.includes('<th scope="row">세대수 계획</th><td><strong>4,494 → 6,787세대</strong> <small>2,293세대 증가(51%)</small>'));
assert.doesNotMatch(summary,/서울시 고시|건폐율을 함께 반영/);
assert.match(evidence,/서울시 고시/);
assert.match(evidence,/건폐율을 함께 반영/);
item.reconstructionConditions.reconstructionSupply={...supply,memberHouseholds:4494,publicHousingHouseholds:798,
  publicHousingRequiredFarPp:24.9,generalSaleHouseholds:1495};
assert.ok(zippickReconstructionHtml(item).includes('공공주택 798세대(의무 몫 24.9%p) · 조합원 4,494세대 · 일반분양 1,495세대'));
item.reconstructionConditions.reconstructionSupply=supply;
item.futureTransformation.ownDevelopment.status='not_found';
html=zippickReconstructionHtml(item);
assert.equal(html.split('<summary>건축 여력 근거 보기</summary>').length,2);
assert.match(html,/aria-label="재건축 주요 수치"/);
delete item.reconstructionConditions.reconstructionSupply;
const regulatory=item.reconstructionConditions.aiReview.regulatoryComparison;
regulatory.siteAssessment={title,stars:3,targetFar:300,scoreBasis:'seoul_far_estimate'};
regulatory.capacityReview={basisKind:'seoul_far_estimate',targetFar:300,reason:'예상 기준',rows:[],sources:[]};
regulatory.observed.floorAreaRatio=245.9;
html=zippickReconstructionHtml(item);
const forecastMetrics=html.split('aria-label="재건축 주요 수치"')[1].split('</table>')[0];
assert.ok(forecastMetrics.includes('<th scope="row">예상 용적률</th><td><strong>300%</strong>'));
assert.ok(!forecastMetrics.includes('건축계획 용적률'));
assert.ok(forecastMetrics.includes('<th scope="row">예상 용적률과 차이</th><td><strong>54.1%p</strong> <small>여유</small>'));
regulatory.observed.floorAreaRatio=269.77;
assert.ok(zippickReconstructionHtml(item).includes('<th scope="row">연면적 증가 여유</th><td><strong>약 11.2%</strong> <small>같은 대지에서 용적률에 포함되는 면적 기준</small>'));
regulatory.observed.floorAreaRatio=305.5;
assert.ok(zippickReconstructionHtml(item).includes('5.5%p</strong> <small>현재가 예상값을 초과'));
assert.match(zippickReconstructionHtml(item), /연면적 증가 여유<\\/th><td><strong>0%/);
regulatory.observed.floorAreaRatio=300;
assert.ok(zippickReconstructionHtml(item).includes('0%p</strong> <small>여유 없음'));
regulatory.observed.floorAreaRatio=269.77;
item.reconstructionFunding={method:'reconstruction-sale-coverage-v1',status:'estimated',currentFar:269.77,targetFar:300,
 grade:'불리',stars:1,coverageLow:1.124,coverageHigh:1.546,allocation:'area_scenario',generalSaleHouseholds:6,
 reliefAllocation:{publicPp:15.115,memberExpansionPp:13.4885,generalSalePp:1.6265},
 memberGrowthPercent:5,publicExtraSharePercent:50,memberAreaSqm:125483.8,publicAreaSqm:6696,generalSaleAreaSqm:720.5,
 salePriceWon:1100000000,priceLabel:'인근 분양 사례',revenueWon:6600000000,costLowWon:426000000000,
 costHighWon:587000000000,grossAreaIsEstimate:true,grossBuildingAreaSqm:179415,veryLowCoverage:10,fairCoverage:15,goodCoverage:30,highCoverage:50,sources:[]};
html=zippickReconstructionHtml(item);
assert.match(html,/재건축 여력은 불리한 편이에요[.] 일반분양 수입이 공사비의 약 1[.]1~1[.]5%에 그쳐 공사비를 충당할 여력이 적어요/);
assert.ok(html.includes('재건축 일반분양 여력 별점 5점 만점에 1점'));
assert.ok(!html.includes('재건축 건축 여력 별점 5점 만점에 3점'));
assert.match(html,/공사비 충당률<\\/th><td><strong>불리 · 약 1[.]1~1[.]5%/);
assert.match(html,/일반분양 6세대 추정/);
assert.match(html,/<th scope="row">예상 용적률<\\/th>[\\s\\S]*건폐율<\\/th>[\\s\\S]*용적률 여유 사용<\\/th>[\\s\\S]*세대수 계획<\\/th>[\\s\\S]*주택 배분 계획<\\/th>[\\s\\S]*공사비 충당률<\\/th>[\\s\\S]*공사비 추정<\\/th>/);
assert.ok(html.includes('공공주택 약 15.1%p · 조합원 집 확대 약 13.5%p · 일반분양 약 1.6%p'));
assert.match(html.split('<summary>건축 여력 근거 보기</summary>')[1],/모두 완화분으로 보고 절반을 공공주택에 배정/);
delete regulatory.observed.floorAreaRatio;
html=zippickReconstructionHtml(item);
assert.match(html, /예상 용적률과 차이<\\/th><td><strong>자료 부족/);
assert.ok(!html.includes('일반분양 6세대 추정'));
""")


def test_rendered_current_values_unknown_limit_and_retry_states():
    run_js(NAMES, HARNESS + """
item.reconstructionConditions=model();
let html=zippickReconstructionHtml(item);
assert.match(html,/160%/);assert.match(html,/18%/);assert.match(html,/40,000㎡/);
assert.doesNotMatch(html,/300%|재건축 확정|가능성.*[0-9]+%/);
for(const status of ['not_collected','connection_error','stale']){
 item.reconstructionConditions=model({status});
 assert.match(zippickReconstructionHtml(item),/data-reconstruction-retry/);
}
item.reconstructionConditions=model({status:'loading'});
assert.match(zippickReconstructionHtml(item),/role="status"/);
item.reconstructionConditions=model({apartmentId:'other'});assert.equal(zippickReconstructionHtml(item),'');
item.reconstructionConditions=model({identity:{legalDong:'월계동',jibun:'320-9'}});assert.equal(zippickReconstructionHtml(item),'');
""")


def test_rendered_parcel_ordinance_and_district_plan_are_not_shown_as_an_approved_project():
    run_js(NAMES, HARNESS + """
item.reconstructionConditions=model({status:'reference',grade:'reference',differencePp:90,
 heading:'현재 용적률은 대표 지번의 조례 기준보다 낮아요',
 planningReference:{floorAreaRatio:250,buildingCoverageRatio:50,districtPlanName:'월계3택지',
 sourceUrl:'https://www.eum.go.kr/web/ar/lu/luLandDet.jsp',
 districtPlanUrl:'https://www.nowon.kr/plan',checkedAt:'2026-11-11'}});
const html=zippickReconstructionHtml(item);
for(const expected of ['대표 지번 조례 용적률','250%','조례 기준과 단순 차이','90%p',
 '대표 지번 조례 건폐율','50%','월계3택지','토지이음 조례 기준','지구단위계획 자료']) assert.ok(html.includes(expected));
assert.doesNotMatch(html,/공식 정비계획|재건축 확정|세대수 증가/);
""")


def test_auto_parcel_reference_never_displays_an_unverified_gap():
    run_js(NAMES, HARNESS + """
item.reconstructionConditions=model({status:'reference_partial',grade:'reference',
 heading:'대표 지번의 용도지역과 조례 기준을 확인했어요',
 planningReference:{kind:'parcel_zoning',floorAreaRatio:250,buildingCoverageRatio:50,
 districtPlanName:'월계3택지',sourceUrl:'https://www.eum.go.kr/',
 ordinanceSourceUrl:'https://www.law.go.kr/ordinInfoP.do',checkedAt:'2026-11-11'}});
const html=zippickReconstructionHtml(item);
assert.match(html,/250%/);assert.match(html,/50%/);assert.match(html,/도시계획 조례/);
assert.doesNotMatch(html,/단순 차이|NaN|[0-9]+%p/);
item.reconstructionConditions=model({status:'not_collected',profile:{},
 planningReference:{kind:'parcel_zoning',zoneName:'제3종일반주거지역',floorAreaRatio:250,
 buildingCoverageRatio:50,sourceUrl:'https://www.eum.go.kr/'}});
const missing=zippickReconstructionHtml(item);assert.match(missing,/대표 지번 용도지역/);
assert.match(missing,/250%/);assert.doesNotMatch(missing,/단순 차이|NaN/);
""")


def test_official_project_plan_displays_its_own_scope_without_implying_an_approved_ceiling():
    run_js(NAMES, HARNESS + """
item.reconstructionConditions=model({projectPlan:{status:'ready',apartmentId:item.apartmentId,identityMatch:'district_dong_parcel_and_name',
 projectName:'예시3단지',stageLabel:'구역지정',
 stageAsOf:'2026-10-01',plannedFloorAreaRatio:280,plannedBuildingCoverageRatio:25,plannedHouseholds:1000,
 projectAreaSqm:50000,sourceUrl:'https://data.seoul.go.kr/dataList/OA-23112/S/1/datasetView.do'}});
let html=zippickReconstructionHtml(item);
for(const expected of ['계획 용적률','280%','계획 건폐율','25%','계획 세대수','1,000세대',
 '정비사업 범위','50,000㎡','차이를 계산하지 않았어요','서울시 정비사업 자료']) assert.ok(html.includes(expected));
assert.doesNotMatch(html,/일반분양.*확정|사업성.*확정/);
item.reconstructionConditions=model({projectPlan:{status:'ambiguous'}});
html=zippickReconstructionHtml(item);assert.match(html,/사업이 여러 개/);assert.doesNotMatch(html,/계획 용적률/);
""")


def test_collection_updates_all_areas_of_only_the_same_complex():
    run_js(NAMES, HARNESS + """
let calls=0;const getJson=async()=>{calls++;return {reconstructionConditions:model()};};
(async()=>{
 let paints=0;
 for(const area of ['59','84','59']) {item.areaLabel=area;await refreshZippickReconstruction(item,()=>paints++);}
 assert.equal(calls,3);assert.equal(paints,6);
 assert.equal(rows[1].reconstructionConditions.profile.floorAreaRatio,160);
 assert.equal(rows[2].reconstructionConditions,undefined);
 assert.equal(item.areaLabel,'59');
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_loading_rechecks_sources_and_finishes_without_a_stuck_spinner():
    run_js(NAMES, HARNESS + """
const normalSetTimeout=global.setTimeout;
global.setTimeout=(fn,ms)=>normalSetTimeout(fn,ms===1500?0:ms);
let calls=0;const getJson=async()=>({reconstructionConditions:++calls===1
 ? model({status:'loading',projectPlan:{status:'not_collected'}})
 : model({status:'reference_partial',projectPlan:{status:'not_found'},planningReference:{kind:'parcel_zoning',
 zoneName:'제3종일반주거지역',floorAreaRatio:250,buildingCoverageRatio:50,sourceUrl:'https://www.eum.go.kr/'}})});
(async()=>{
 let updates=[];await refreshZippickReconstruction(item,()=>updates.push(zippickReconstructionHtml(item)));
 assert.equal(calls,2);assert.match(updates[1],/불러오고 있어요/);
 assert.doesNotMatch(updates[1],/data-reconstruction-retry/);
 assert.equal(item.reconstructionConditions.status,'reference_partial');
 assert.match(updates.at(-1),/250%/);assert.doesNotMatch(updates.at(-1),/role="status"/);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_late_previous_response_cannot_overwrite_new_view_or_newer_source():
    run_js(NAMES, HARNESS + """
const waiting=[];const getJson=()=>new Promise(resolve=>waiting.push(resolve));
(async()=>{
 const old=refreshZippickReconstruction(item);
 item.areaLabel='84';const latest=refreshZippickReconstruction(item);
 waiting[1]({reconstructionConditions:model({sourceRevision:'new'})});await latest;
 waiting[0]({reconstructionConditions:model({sourceRevision:'old'})});await old;
 assert.equal(item.reconstructionConditions.sourceRevision,'new');
 assert.equal(item.areaLabel,'84');
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_network_error_ends_loading_preserves_facts_and_can_retry():
    run_js(NAMES, HARNESS + """
item.reconstructionConditions=model();let failed=true;
const getJson=async()=>{if(failed)throw new Error('offline');return {reconstructionConditions:model()};};
(async()=>{
 await refreshZippickReconstruction(item);
 assert.equal(item.reconstructionConditions.status,'stale');
 assert.equal(item.reconstructionConditions.profile.floorAreaRatio,160);
 assert.match(zippickReconstructionHtml(item),/다시 불러오기/);
 failed=false;await refreshZippickReconstruction(item);
 assert.equal(item.reconstructionConditions.status,'basis_missing');
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_reconstruction_changes_explanation_but_never_scores_or_price():
    renewal_run("""
const item=base();item.apartmentId='example';item.legalDong='월계동';item.jibun='320-11';item.buildingAge=31;
const before=verdict(item);
item.reconstructionConditions={version:'reconstruction-conditions-v1',apartmentId:'example',
 identity:{legalDong:'월계동',jibun:'320-11'},status:'ready',grade:'potential',
 summary:'연식은 약점이지만, 낮은 용적률은 재건축 검토의 강점이에요.'};
const after=verdict(item);
for(const key of ['tone','stars','scores','priceTitle','price','reason']) assert.deepEqual(after[key],before[key]);
assert.match(after.summary,/재건축 검토의 강점/);
item.reconstructionConditions.status='basis_missing';assert.deepEqual(verdict(item),before);
item.reconstructionConditions.status='ready';item.reconstructionConditions.apartmentId='other';assert.deepEqual(verdict(item),before);
item.reconstructionConditions.apartmentId='example';item.reconstructionConditions.status='reference';
item.reconstructionConditions.grade='reference';item.reconstructionConditions.summary='대표 지번의 조례 기준보다 현재 용적률이 낮아요.';
assert.deepEqual(verdict(item),before);
""")


def test_building_facts_become_readable_insights_without_inventing_capacity():
    run_js(NAMES, HARNESS + r'''
item.reconstructionConditions=model({status:'reference_partial',grade:'not_assessed',
 heading:'현재 건축 규모와 대표 지번 기준을 확인했어요',
 profile:{scope:'whole_registered_site',floorAreaRatio:253.69,buildingCoverageRatio:25.76,
   landAreaSqm:11112,households:299,sourceUrl:'https://www.data.go.kr/data/15134735/openapi.do'},
 planningReference:{kind:'parcel_zoning',zoneName:'제3종일반주거지역(2020-12-31)',
   districtPlanName:'지구단위계획구역',sourceUrl:'https://www.eum.go.kr/'},
 projectPlan:{status:'not_found'},
 feasibility:{version:'reconstruction-feasibility-v2',status:'not_assessed',
   financialLimitation:'공사비와 분양 수입은 확인되지 않았어요.'}});
const before=JSON.stringify(item.reconstructionConditions);
const html=zippickReconstructionHtml(item);
assert.match(html,/<h6>재건축으로 더 지을 수 있는지는 아직 판단할 수 없어요<\/h6>/);
assert.match(html,/적용할 용적률 한도를 확인하지 못해/);
assert.match(html,/땅 넓이의 약 <b>2.54배<\/b>/);
assert.match(html,/땅 100㎡ 중 약 <b>25.8㎡<\/b>를 건물이 차지/);
assert.match(html,/지하층 등을 뺀/);
assert.match(html,/세부 건축 기준/);
assert.match(html,/다른 자료에는 있을 수 있어요/);
// Raw facts follow the requested evidence-table order; official sources remain available.
const facts=['253.69%','25.76%','299세대','11,112㎡','제3종일반주거지역(2020-12-31)','지구단위계획구역'];
let previous=-1;
for(const value of facts){const pos=html.indexOf(value);assert.ok(pos>previous,value);previous=pos;}
assert.match(html,/건축물대장 출처/);assert.match(html,/토지이음 용도지역/);
assert.doesNotMatch(html,/300%|늘릴 수 있어요|사업성에 유리|공원.*74|일반분양.*확정/);
assert.equal(JSON.stringify(item.reconstructionConditions),before,'copy must not change shared facts or scores');
// A parcel-only limit must not silently become a confirmed whole-site comparison.
item.reconstructionConditions.planningReference.floorAreaRatio=300;
const parcel=zippickReconstructionHtml(item);
assert.match(parcel,/단지 전체에 적용할 재건축 기준은 확인되지/);
assert.doesNotMatch(parcel,/46.31|단순 차이|사업성에 유리/);
''')


def test_insight_copy_keeps_connection_loading_and_missing_states_distinct():
    run_js(NAMES, HARNESS + r'''
for(const status of ['stale','connection_error','invalid_source','access_denied','loading']) {
 item.reconstructionConditions=model({status,heading:'원본 자료 연결 상태',reason:'원본 연결에 실패했어요'});
 const html=zippickReconstructionHtml(item);
 assert.match(html,/<h6>원본 자료 연결 상태<\/h6>/);
 assert.match(html,/원본 연결에 실패했어요/);
 assert.doesNotMatch(html,/적용할 용적률 한도를 확인하지 못해/);
 if(status==='loading') {assert.match(html,/role="status"/);assert.doesNotMatch(html,/data-reconstruction-retry/);}
 else {assert.match(html,/data-reconstruction-retry/);assert.doesNotMatch(html,/role="status"/);}
}
for(const value of [null,undefined,0,-1,'NaN','Infinity']) {
 item.reconstructionConditions=model({profile:{scope:'whole_registered_site',floorAreaRatio:value,buildingCoverageRatio:value}});
 const html=zippickReconstructionHtml(item);
 assert.doesNotMatch(html,/땅 넓이의 약|땅 100㎡ 중|NaN|Infinity/);
}
item.reconstructionConditions=model({profile:{scope:'single_building',floorAreaRatio:253.69,buildingCoverageRatio:25.76}});
assert.doesNotMatch(zippickReconstructionHtml(item),/땅 넓이의 약|땅 100㎡ 중/);
''')


COMPARISON = r'''
function comparisonModel({current=229.25, target=250, verified=true, direction='limited'}={}) {
 return model({status:verified?'ready':'reference_partial',grade:verified?'limited':'reference',
  profile:{scope:'whole_registered_site',floorAreaRatio:current,buildingCoverageRatio:20.49,
   households:1656,landAreaSqm:84419.1},
  planningReference:{kind:'parcel_zoning',zoneName:'제3종일반주거지역',floorAreaRatio:target},
  feasibility:{version:'reconstruction-feasibility-v2',assessmentScope:'verified_facts_only',status:verified?'assessed':'conditional',
   direction,basisKind:verified?'current_limit':'parcel_ordinance',headline:'기존 공통 판단',
   scopeNote:verified ? '' : '두 수치가 같은 땅 범위에 적용되는지는 확인되지 않았어요.',
   financialLimitation:'공사비와 분양 수입이 없어 실제 사업성은 판단할 수 없어요.',
   comparison:{currentFloorAreaRatio:current,referenceFloorAreaRatio:target,
    siteScopeVerified:verified,differencePp:verified?Math.round((target-current)*100)/100:null}}});
}
'''


def test_comparison_bar_and_evidence_table_use_the_same_facts_without_mutating_scores():
    run_js(NAMES, HARNESS + COMPARISON + r'''
item.reconstructionConditions=comparisonModel();
const saved=JSON.stringify(item.reconstructionConditions);
for(const area of ['59','84','59']) {
 item.areaLabel=area;
 const html=zippickReconstructionHtml(item);
 assert.match(html,/<h6>현재 용적률이 높아, 재건축으로 더 지을 여력은 크지 않아요<\/h6>/);
 assert.match(html,/--zpr-far-fill:91\.7%;/);
 assert.match(html,/role="img" aria-label="현재 용적률 229\.25%, 확인된 건축 기준 250%/);
 assert.match(html,/기준과의 차이 20\.75%p/);
 assert.doesNotMatch(html,/role="progressbar"|NaN|Infinity/);
 const rows=[...html.matchAll(/<tr><th scope="row">(.*?)<\/th><td>(.*?)<\/td>/g)].map(m=>[m[1],m[2]]);
 assert.deepEqual(rows.slice(0,7),[['현재 용적률','229.25%'],['확인된 건축 기준','250%'],
  ['용적률 차이','20.75%p'],['건폐율','20.49%'],['단지 규모','1,656세대'],
  ['대지면적','84,419.1㎡'],['대표 지번 용도지역','제3종일반주거지역']]);
 assert.ok(html.indexOf('현재 얼마나 지어져 있을까요?')<html.indexOf('어떤 근거로 판단했나요?'));
 assert.equal(JSON.stringify(item.reconstructionConditions),saved);
}
''')


def test_conditional_reference_shows_density_but_does_not_invent_additional_capacity():
    run_js(NAMES, HARNESS + COMPARISON + r'''
for(const kind of ['parcel_ordinance','project_plan']) {
 item.reconstructionConditions=comparisonModel({verified:false});
 item.reconstructionConditions.feasibility.basisKind=kind;
 const html=zippickReconstructionHtml(item);
 assert.match(html,/91\.7%/);
 assert.match(html,/단지 전체 적용 미확인/);
 assert.match(html,/같은 땅 범위에 적용되는지는 확인되지|땅 범위가 다를 수 있어요|단지 전체에 적용할 수 있는지는 아직 확인되지/);
 assert.doesNotMatch(html,/20\.75|용적률 차이<|%p/);
 assert.match(html,kind==='project_plan'?/계획 용적률/:/조례상 참고 기준/);
}
''')


def test_unassessed_complex_keeps_its_verdict_while_showing_available_density_facts():
    run_js(NAMES, HARNESS + COMPARISON + r'''
item.reconstructionConditions=comparisonModel({verified:false});
Object.assign(item.reconstructionConditions,{grade:'not_assessed',
 feasibility:{version:'reconstruction-feasibility-v2',status:'not_assessed',direction:'unknown',comparison:null,
  financialLimitation:'실제 수익성과 추가분담금은 아직 판단할 수 없어요.'}});
const saved=JSON.stringify(item.reconstructionConditions);
const html=zippickReconstructionHtml(item);
assert.match(html,/현재 용적률 229\.25%, 조례상 참고 기준 250%/);
assert.match(html,/기준의 약 91\.7%/);
assert.match(html,/재건축으로 더 지을 수 있는지는 아직 판단할 수 없어요/);
assert.doesNotMatch(html,/20\.75|용적률 차이<|여력은 크지|사업성에 유리/);
assert.equal(JSON.stringify(item.reconstructionConditions),saved);
for(const patch of [{planningReferenceStatus:'stale'},{planningSourceStatus:'connection_error'},
 {planningSourceStatus:'identity_unverified'}]) {
 Object.assign(item.reconstructionConditions,JSON.parse(saved),patch);
 assert.doesNotMatch(zippickReconstructionHtml(item),/role="img"|--zpr-far-fill/);
}
item.reconstructionConditions=JSON.parse(saved);
item.reconstructionConditions.planningReference.ordinanceStatus='changed';
assert.doesNotMatch(zippickReconstructionHtml(item),/role="img"|--zpr-far-fill/);
''')


def test_bar_handles_lower_equal_and_above_reference_without_clipping_the_meaning():
    run_js(NAMES, HARNESS + COMPARISON + r'''
for(const [current,direction,pattern] of [[160,'favorable',/더 지을 여력을 검토/],
 [250,'unfavorable',/같은 기준으로 더 짓기는 어려워요/],
 [275,'unfavorable',/같은 기준으로 더 짓기는 어려워요/]]) {
 item.reconstructionConditions=comparisonModel({current,direction});
 const html=zippickReconstructionHtml(item);
 assert.match(html,pattern);
 assert.match(html,new RegExp(`--zpr-far-fill:${Math.min(current/250*100,100)}%;`));
 if(current>250){
  assert.match(html,/기준보다 25%p 높음/);
  assert.match(html,/기준의 약 110%/);
  assert.match(html,/<span class="zpr-reconstruction-reference-mark">/);
 } else assert.doesNotMatch(html,/<span class="zpr-reconstruction-reference-mark">/);
}
''')


def test_missing_failed_and_mismatched_sources_never_show_a_comparison_bar():
    run_js(NAMES, HARNESS + COMPARISON + r'''
for(const status of ['loading','stale','connection_error','invalid_source','access_denied']) {
 item.reconstructionConditions=comparisonModel();item.reconstructionConditions.status=status;
 assert.doesNotMatch(zippickReconstructionHtml(item),/role="img"|--zpr-far-fill|더 지을 여력은 크지/);
}
for(const value of [null,undefined,0,-1,'NaN','Infinity']) {
 item.reconstructionConditions=comparisonModel();
 item.reconstructionConditions.feasibility.comparison.referenceFloorAreaRatio=value;
 assert.doesNotMatch(zippickReconstructionHtml(item),/role="img"|--zpr-far-fill|NaN|Infinity/);
}
item.reconstructionConditions=comparisonModel();
item.reconstructionConditions.feasibility.comparison.currentFloorAreaRatio=160;
assert.doesNotMatch(zippickReconstructionHtml(item),/role="img"|--zpr-far-fill/);
''')


def test_verified_facts_without_a_business_grade_do_not_become_an_unfavorable_verdict():
    renewal_run("""
const item=oldApartment();
const identity={legalDong:item.legalDong,jibun:item.jibun};
const facts={version:'reconstruction-feasibility-v2',assessmentScope:'verified_facts_only',
 status:'assessed',direction:'not_assessed',headline:'확인된 기준은 현재보다 30%p 높아요.',
 reason:'같은 땅 범위에서 비교했어요.',comparison:{currentFloorAreaRatio:220,referenceFloorAreaRatio:250,
 siteScopeVerified:true,differencePp:30}};
item.reconstructionConditions={version:'reconstruction-conditions-v1',apartmentId:item.apartmentId,
 identity,status:'ready',profile:{scope:'whole_registered_site',floorAreaRatio:220},feasibility:facts};
assert.equal(zippickReconstructionConclusion(item).headline,facts.headline);
assert.equal(verdict(item).reconstructionAdjustment,undefined);
delete facts.assessmentScope;
assert.equal(zippickReconstructionFeasibility(item),null);
""")


def test_section_subtitle_preserves_numbering_order_and_existing_ratings():
    run_js(['zippickNumberSteps','zippickOptionalSectionHtml'], r'''
const esc=String,calls=[];
const zippickSectionRatingHtml=(item,label)=>{calls.push(label);return `<span>${label} 별점</span>`;};
const source='<span class="zpr-kicker" data-zpr-step="생활권 변화"></span>'
 +'<span class="zpr-kicker" data-zpr-step="단지 변화" data-zpr-subtitle="재건축 사업성 검토"></span>'
 +'<span class="zpr-kicker" data-zpr-step="자금 조건"></span>';
const html=zippickNumberSteps(source,{},{});
assert.deepEqual(calls,['생활권 변화','단지 변화','자금 조건']);
assert.match(html,/1\. 생활권 변화/);assert.match(html,/2\. 단지 변화/);assert.match(html,/3\. 자금 조건/);
assert.match(html,/· 재건축 사업성 검토/);assert.match(html,/단지 변화 별점/);
assert.doesNotMatch(html,/data-zpr-step/);
assert.match(zippickOptionalSectionHtml(source),/· 재건축 사업성 검토/);

''')


def test_remodeling_keeps_current_building_facts_without_reconstruction_claims():
    run_js(NAMES, HARNESS + r'''
item.futureTransformation={ownDevelopment:{version:'apartment-development-v1',apartmentId:item.apartmentId,
 identity:{legalDong:item.legalDong,jibun:item.jibun},status:'confirmed',projects:[{projectTypeLabel:'리모델링'}],
 rating:{projectType:'remodeling',state:'ready',sourceStage:'도시계획심의'}}};
item.reconstructionConditions=model({status:'reference_partial',projectPlan:{status:'not_found'}});
const before=JSON.stringify(item),html=zippickReconstructionHtml(item);
assert.match(html,/현재 건물의 규모를 확인했어요/);
assert.match(html,/160%/);assert.match(html,/18%/);assert.match(html,/40,000㎡/);
assert.match(html,/리모델링 후 늘어날 면적이나 추가분담금을 뜻하지 않아요/);
assert.doesNotMatch(html,/재건축|사업성에 유리/);
assert.equal(JSON.stringify(item),before);
''')

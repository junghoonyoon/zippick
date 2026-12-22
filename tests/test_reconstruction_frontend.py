import os
from pathlib import Path
import re, shutil, subprocess
import pytest
HTML = Path(__file__).resolve().parents[1] / '앱화면/real-estate-search.html'
pytestmark = pytest.mark.skipif(not shutil.which('node'), reason='Node required')

def run_js(names, script):
    source = HTML.read_text()
    functions = [re.search(r'^    (?:async )?function '+name+r'\([^\n]*\) \{.*?^    \}', source, re.M | re.S).group() for name in names]
    result = subprocess.run(['node'], input="const assert=require('node:assert/strict');\n"+'\n'.join(functions)+'\n'+script, text=True, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr

"""Render the real report helpers and exercise async identity/area transitions."""
import json


NAMES = ["zippickOwnDevelopmentModel", "zippickReconstructionModel", "zippickReconstructionFeasibility", "zippickCurrentFarDisplay", "zippickReconstructionSourceIsOfficial", "zippickRenewalChoiceHeading", "zippickRenewalRatingHtml", "zippickReconstructionHtml", "refreshZippickReconstruction"]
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
item.reconstructionConditions=model({projectPlan:{status:'ready',apartmentId:item.apartmentId,
 identityMatch:'district_dong_parcel_and_name',projectName:'예시3단지',stageLabel:'구역지정',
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



def test_missing_register_displays_the_actual_query_result_instead_of_hiding_it_behind_feasibility():
    run_js(NAMES, HARNESS + r'''
item.reconstructionConditions=model({status:'no_records',profile:{},
 heading:'재건축 여건은 자료가 부족해 판단할 수 없어요',
 reason:'이 주소의 단지 전체 건축물대장 조회 결과가 없어요.',
 feasibility:{version:'reconstruction-feasibility-v2',assessmentScope:'verified_facts_only',status:'unknown',
 headline:'사업성은 자료가 부족해 판단할 수 없어요',reason:'현재 용적률을 확인하지 못했어요.',
 financialLimitation:'실제 수익성은 별도로 확인해야 해요.'}});
const html=zippickReconstructionHtml(item);
assert.match(html,/단지 전체 건축물대장 조회 결과가 없어요/);
assert.doesNotMatch(html,/현재 용적률을 확인하지 못했어요/);
assert.doesNotMatch(html,/0%|NaN|role="status"/);
''')



def test_visuals_use_real_density_and_coverage_without_creating_a_building_limit():
    run_js(NAMES, HARNESS + r"""
item.reconstructionConditions=model({status:'reference_partial',grade:'not_assessed',
 profile:{scope:'whole_registered_site',floorAreaRatio:253.69,buildingCoverageRatio:25.76,
 landAreaSqm:11112,households:299},planningReference:{zoneName:'제3종일반주거지역',districtPlanName:'지구단위계획구역'}});
const before=JSON.stringify(item);
const html=zippickReconstructionHtml(item,{summarized:true});
assert.match(html,/2\.54배/);assert.doesNotMatch(html,/--zpr-far-fill:/);
assert.match(html,/25\.8㎡/);
assert.match(zippickReconstructionHtml(item), /이 단지에 적용할 용적률 한도를 확인하지 못해/);
assert.match(html,/지하층 등을 뺀/);assert.match(html,/모두 녹지나 더 지을 수 있는 땅은 아니에요/);
let pos=-1;
for(const value of ['253.69%','25.76%','299세대','11,112㎡','제3종일반주거지역','지구단위계획구역']){
 const next=html.indexOf(value);assert.ok(next>pos,value);pos=next;
}
assert.doesNotMatch(html,/300%|늘릴 수 있어요|여지.*0%|일반분양.*확정/);
assert.equal(JSON.stringify(item),before);
for(const value of [null,undefined,0,-1,'NaN','Infinity']){
 item.reconstructionConditions=model({profile:{scope:'whole_registered_site',floorAreaRatio:value,buildingCoverageRatio:value}});
 const missing=zippickReconstructionHtml(item);
 assert.doesNotMatch(missing,/class="zpr-density-units"|class="zpr-coverage-track"|NaN|Infinity/);
}
""")


def test_remodeling_rating_displays_even_when_reconstruction_register_is_unverified():
    run_js(NAMES, HARNESS + """
const assessment = {version:'remodeling-site-v1',status:'rated',stars:3,title:'리모델링은 증축 여건이 보통이에요.',
 reason:'가장 높은 주거동은 14층이에요.',highestResidentialFloors:{value:14},
 buildingCoverage:{value:22.63,estimated:true,method:'GIS 건물 도형으로 계산'}};
item.reconstructionConditions=model({status:'identity_unverified',profile:{},remodelingAssessment:assessment,
 aiReview:{regulatoryComparison:{version:'renewal-regulatory-v1',
  identity:{legalDong:item.legalDong,jibun:item.jibun},headline:'재건축 판단 보류',
  remodelingAssessment:assessment}}});
let html=zippickReconstructionHtml(item);
assert.match(html,/리모델링 잠재력 별점 5점 만점에 3점/);
assert.match(html,/주거동 최고 층수[^]*14층/);
assert.match(html,/22.63%[^]*GIS 건물 도형으로 계산 · 추정/);
delete assessment.stars;
assert.doesNotMatch(zippickReconstructionHtml(item),/리모델링 잠재력 별점/);
item.reconstructionConditions.apartmentId='other';
assert.equal(zippickReconstructionHtml(item),'');
""")

def test_summary_shows_a_spinner_during_the_first_request_and_clears_it_on_error():
    run_js(["zippickDevelopmentSummaryRatingHtml"], """
const esc = String;
const zippickSectionRatingData = () => null;
const zippickSectionRatingHtml = () => '';
const zippickReconstructionModel = item => item.model;
const zippickOwnDevelopmentModel = () => null;
const spinnerHtml = () => '<span class="loading-spinner"></span>';
let html = zippickDevelopmentSummaryRatingHtml({reconstructionLoading:true});
assert.match(html, /role="status".*loading-spinner.*자료 확인 중/);
html = zippickDevelopmentSummaryRatingHtml({model:{status:'loading'}});
assert.match(html, /role="status".*loading-spinner/);
html = zippickDevelopmentSummaryRatingHtml({model:{status:'connection_error'}});
assert.match(html, /자료 확인 필요/);
assert.doesNotMatch(html, /loading-spinner/);
""")

def test_preview_loading_keeps_other_areas_ready_and_rechecks_corrected_address():
    run_js(["refreshZippickReconstruction", "startZippickDevelopmentPreview"], """
const subject = {apartmentId:"a", name:"단지", region:"동대문구", legalDong:"전농동", jibun:"6"};
const ready = {apartmentId:"a", identity:{jibun:"6"}, status:"partial"};
const otherArea = {...subject, reconstructionConditions:ready};
const candidateRowsForLookup = () => [otherArea];
const zippickReconstructionModel = item => {
  const model = item.reconstructionConditions;
  return model?.apartmentId === item.apartmentId && model.identity.jibun === item.jibun ? model : null;
};
const zippickDevelopmentSummaryRatingHtml = () => '';
const requests = [];
const getJson = url => new Promise(resolve => requests.push({url, resolve}));
const realSetTimeout = setTimeout;
global.setTimeout = (fn, ms) => realSetTimeout(fn, ms === 1500 ? 0 : ms);
const tick = () => new Promise(resolve => realSetTimeout(resolve, 20));
let preview;
const placeholder = {after(node){preview = node;}};
const container = {contains:() => true, querySelector:sel => sel.startsWith(".apt") ? placeholder : preview};
const document = {createElement:() => ({dataset:{}})};
(async () => {
  const handoff = startZippickDevelopmentPreview(subject, container, () => true);
  requests[0].resolve({reconstructionConditions:{...ready, status:"loading"}});
  await tick();
  assert.equal(otherArea.reconstructionConditions, ready);
  assert.equal(requests.length, 2);
  const corrected = {...subject, jibun:"6-1"};
  handoff(corrected, () => {});
  assert.equal(requests.length, 3);
  assert.match(requests[2].url, /jibun=6-1/);
  requests[1].resolve({reconstructionConditions:ready});
  requests[2].resolve({reconstructionConditions:{...ready, identity:{jibun:"6-1"}}});
  await tick();
  assert.equal(corrected.reconstructionConditions.identity.jibun, "6-1");
  assert.equal(otherArea.reconstructionConditions, ready);
  assert.equal(corrected.reconstructionLoading, undefined);
  assert.equal(requests.length, 3);
})().catch(error => { console.error(error); process.exitCode = 1; });
""")


def test_audited_range_still_draws_both_endpoints_after_zoning_refresh():
    run_js(
        ["zippickReconstructionSourceIsOfficial", "zippickCurrentFarDisplay",
         "zippickReconstructionPlanningData", "zippickFarBuildings",
         "zippickFarReferenceRange", "zippickFarHeadroomCard", "zippickPlanningHtml"],
        r"""
        const esc = value => String(value ?? '').replaceAll('<', '&lt;');
        const model = {
          status:'partial',
          currentFloorAreaRatio:{status:'unconfirmed',displayEvidence:{
            kind:'reference',value:245.55,sourceLabel:'건축물대장',
            sourceUrl:'https://www.data.go.kr/data/15134735/openapi.do',affectsScore:false}},
          statutoryAssessment:{status:'insufficient',preliminaryReview:{
            kind:'threshold',outcome:'reference_only',affectsOverallScore:false,
            target:{low:200,high:300,basis:'audited_reference_range',label:'검사 당시 비교 범위',
              note:'최근 자료의 참고 기준은 250%예요.'}}},
        };
        const html=zippickPlanningHtml(zippickReconstructionPlanningData(model),
          {statutoryAssessment:model.statutoryAssessment},'',null,false,zippickCurrentFarDisplay(model));
        assert.match(html, /data-zpr-far-reference-range/);
        assert.match(html, /245\.55%[^"]*200%~300%/);
        assert.match(html, /최근 자료의 참고 기준은 250%/);
        assert.match(html, /별점 보류/);
        assert.doesNotMatch(html, /data-zpr-far-points|data-zpr-business-rated|data-far-model/);
        """,
    )

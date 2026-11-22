"""Official plan fallback and safe construction facts in the current report."""

from test_report_renewal_titles import renewal_run

POLICY = json.loads((Path(__file__).resolve().parents[1] / 'data/apartment_development_policy.json').read_text())
STAGES = POLICY['stages']
FUNCTIONS = NAMES + ['zippickReconstructionConclusion','zippickReconstructionReportHtml',
                     'zippickDevelopmentHtml','zippickDevelopmentRatingView','zippickSectionRatingHtml','zippickVerdictTitle']
SETUP = HARNESS + 'const ZIPPICK_DEVELOPMENT_STAGE_RATINGS=' + json.dumps(STAGES, ensure_ascii=False) + ';const ZIPPICK_RECONSTRUCTION_STAGE_RATINGS=' + json.dumps(POLICY['reconstructionStages'], ensure_ascii=False) + ';' + r'''
const zippickSectionRatingData=(item,label)=>zippickDevelopmentRatingView(item);
const zippickReconstructionProgressHtml=()=>''; // The timeline is covered by the report integration test.
const condition=(direction='favorable',kind='project_plan')=>({version:'reconstruction-feasibility-v1',
 status:'conditional',direction,basisKind:kind,headline:'건축 조건 판단',reason:'주택을 더 지을 여지가 있어요.',
 scopeNote:'단지 전체에 적용할 수 있는지는 아직 확인되지 않았어요.',
 financialLimitation:'공사비와 분양 수입이 없어 실제 수익성과 분담금은 판단할 수 없어요.',
 comparison:{currentFloorAreaRatio:160,referenceFloorAreaRatio:250}});
const own=(patch={})=>({version:'apartment-development-v1',apartmentId:item.apartmentId,
 identity:{legalDong:item.legalDong,jibun:item.jibun},status:'confirmed',
 projects:[{projectTypeLabel:'재건축'}],rating:{state:'ready',sourceStage:'추진위원회승인',
 sourceUrl:'https://www.gg.go.kr/official',sourceDate:'2026-09-30'},...patch});
const plan={status:'ready',apartmentId:item.apartmentId,identityMatch:'district_dong_parcel_and_name',
 projectType:'재건축',projectName:item.name,stageLabel:'추진위원회승인',stageSourceDate:'2026-09-30',
 stageSourceUrl:'https://www.gg.go.kr/stage',plannedFloorAreaRatio:250,
 sourceDate:'2026-08-31',sourceLabel:'경기도 정비사업 추진현황',sourceUrl:'https://www.gg.go.kr/plan'};
const model=(patch={})=>({version:'reconstruction-conditions-v1',apartmentId:item.apartmentId,
 status:'basis_missing',identity,profile:{scope:'whole_registered_site',floorAreaRatio:160,
 buildingCoverageRatio:18},heading:'현재 용적률은 확인됐어요',reason:'건축 기준이 아직 미확인이에요.',
 limitation:'실제 수익성과 추가분담금은 판단할 수 없어요.',...patch});
'''


def render(script):
    renewal_run(SETUP + script)


def test_unconfirmed_young_complex_keeps_current_facts_without_a_stage_or_stars():
    render(r'''
item.buildingAge=10;
item.reconstructionConditions=model();
const html=zippickDevelopmentHtml(item);
assert.match(html,/160%/);
assert.doesNotMatch(html,/재건축 진행 현황|사업성에 유리|★★★★★/);
assert.equal(zippickDevelopmentRatingView(item).points,null);
''')


def test_confirmed_project_displays_the_official_stage_and_the_plan_as_separate_facts():
    render(r'''
attach(item);
item.reconstructionConditions=model({projectPlan:plan});
const html=zippickDevelopmentHtml(item);
assert.match(html,/재건축 진행 현황/);
assert.match(html,/추진위원회 승인/);
assert.match(html,/160%/);
assert.match(html,/계획 용적률<\/dt><dd>250%/);
assert.match(html,/경기도 정비사업 추진현황/);
assert.match(html,/차이를 계산하지 않았어요/);
assert.doesNotMatch(html,/사업성에 유리|사업성에 불리/);
''')


def test_reference_ordinance_does_not_invent_a_stage_or_a_site_wide_gap():
    render(r'''
item.reconstructionConditions=model({status:'reference_partial',
 planningReference:{kind:'parcel_zoning',floorAreaRatio:250,zoneName:'제3종일반주거지역'}});
const html=zippickDevelopmentHtml(item);
assert.match(html,/조례상 참고 기준 250%/);
assert.match(html,/단지 전체 적용 미확인/);
assert.doesNotMatch(html,/90%p|재건축 진행 현황|★★★★★/);
''')


def test_matching_plan_supplies_the_stage_after_collection_without_waiting_for_an_old_card_cache():
    render(r'''
attach(item);
item.futureTransformation.ownDevelopment.status='not_found';
item.reconstructionConditions=model({projectPlan:plan});
assert.equal(zippickDevelopmentRatingView(item).scoreText,'2.5/5');
assert.match(zippickDevelopmentHtml(item),/재건축 진행 현황/);
''')


def test_published_phase_does_not_claim_a_completed_permit_or_award_stars():
    render(r'''
item.reconstructionConditions=model({projectPlan:{...plan,stageLabel:'사업시행 신청'}});
assert.equal(zippickDevelopmentRatingView(item).points,null);
const html=zippickDevelopmentHtml(item);
assert.match(html,/사업시행 신청/);
assert.doesNotMatch(html,/<h5>[^<]*사업시행 인가를 받았어요|★★★★★/);
''')


def test_loading_and_failed_sources_do_not_keep_a_favorable_title():
    render(r'''
for(const [status,updated] of [['loading','loading'],['stale','마지막 정상 자료'],['connection_error','연결에 실패했어요']]) {
 item.reconstructionConditions=model({status,heading:updated,reason:updated});
 const html=zippickDevelopmentHtml(item);
 assert.ok(html.includes(updated));
 assert.doesNotMatch(html,/사업성에 유리|★★★★★/);
}
''')


def test_only_a_ready_plan_for_the_exact_site_can_supply_the_official_stage():
    render(r'''
for (const patch of [{apartmentId:'another'}, {identityMatch:'name_only'}, {status:'stale'},
 {stageSourceUrl:'https://unofficial.example/stage'}]) {
 item.reconstructionConditions=model({projectPlan:{...plan,...patch}});
 assert.equal(zippickDevelopmentRatingView(item).points,null);
 assert.doesNotMatch(zippickDevelopmentHtml(item),/재건축 진행 현황/);
}
item.reconstructionConditions=model({projectPlan:plan});
attach(item,'리모델링','도시계획심의');
assert.equal(zippickDevelopmentRatingView(item).projectType,'remodeling');
assert.doesNotMatch(zippickDevelopmentHtml(item),/재건축 진행 현황/);
''')


def test_report_has_current_building_facts_and_failed_sources_remain_retryable():
    render(r'''
item.reconstructionConditions=model();
const html=zippickReconstructionHtml(item);
assert.match(html,/어떤 근거로 판단했나요/);
assert.match(html,/현재 용적률<\/th><td>160%/);
assert.match(html,/건폐율<\/th><td>18%/);
for(const status of ['stale','connection_error']){
 item.reconstructionConditions.status=status;
 const failed=zippickReconstructionHtml(item);
 assert.match(failed,/data-reconstruction-retry/);
 assert.doesNotMatch(failed,/--zpr-far-fill|사업성에 유리/);
}
''')


def test_stage_date_and_link_never_come_from_another_stage_source():
    render(r'''
item.reconstructionConditions=model({projectPlan:plan});
let rating=zippickDevelopmentRatingView(item);
assert.equal(rating.sourceDate,plan.stageSourceDate);
assert.equal(rating.sourceUrl,plan.stageSourceUrl);
attach(item);
rating=zippickDevelopmentRatingView(item);
assert.equal(rating.sourceStage,'추진위원회승인');
assert.equal(rating.sourceDate,undefined);
assert.equal(rating.sourceUrl,undefined);
assert.equal(rating.checkedAt,'2026-10-20');
''')

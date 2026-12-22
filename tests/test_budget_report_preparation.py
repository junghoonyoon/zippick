"""Only prepared budget reports are served from result cards."""
from test_report_loading import CORE, HARNESS, run_js

BUTTONS = ['budgetCandidateReportReady', 'budgetCandidateReportButtonState',
           'budgetReportButtonContentHtml', 'candidateReportActionHtml',
           'budgetReportMessageHtml']


def test_candidate_buttons_wait_for_final_scores_and_the_selected_area_report():
    run_js([*BUTTONS, 'zippickReportAreaKey'], r"""
const esc=String,spinnerHtml=size=>`<i>${size} spinner</i>`,candidateIdentityKey=i=>i.name;
const zippickTradeAreaScope=i=>({minSqm:i.area,maxSqm:i.area,upperInclusive:true});
let currentBudgetData={candidateScoreDataReady:false,enrichmentPending:true};
const item={name:'남서울힐스테이트',area:59,budgetReportRequired:true};
for(const action of ['data-candidate-detail-open','data-candidate-map-detail-open']) {
 const html=candidateReportActionHtml(item,action);
 assert.match(html,/aria-busy="true" disabled><i>small spinner<\/i>분석 준비 중<\/button>/);
}
currentBudgetData.candidateScoreDataReady=true;
assert.equal(budgetCandidateReportButtonState(item).disabled,true);
item.reportPeerState='ready';item.reportPeerResolvedKey=zippickReportAreaKey(item);
assert.equal(budgetCandidateReportButtonState(item).disabled,false);
assert.equal(budgetCandidateReportButtonState(item).label,'집픽 분석 보기');
assert.match(candidateReportActionHtml(item,'data-candidate-detail-open'),/aria-busy="false">집픽 분석 보기<\/button>/);
item.area=84;
assert.equal(budgetCandidateReportButtonState(item).disabled,true);
item.reportPeerState='error';
assert.deepEqual(budgetCandidateReportButtonState(item),{disabled:false,busy:false,label:'분석 다시 불러오기',message:'분석 자료를 불러오지 못했어요.'});
assert.match(candidateReportActionHtml(item,'data-candidate-detail-open'),/aria-busy="false">분석 다시 불러오기<\/button>/);
assert.match(budgetReportMessageHtml(item),/분석 자료를 불러오지 못했어요/);
currentBudgetData={candidateScoreDataReady:false,enrichmentPending:false};
assert.equal(budgetCandidateReportButtonState(item).busy,false);
assert.equal(budgetCandidateReportButtonState(item).disabled,true);
// The ordinary apartment-search/map path keeps its existing action.
assert.equal(budgetCandidateReportButtonState({name:'검색 단지'}).label,'집픽 분석 보기');
""")


def test_prepared_report_opens_immediately_without_reloading_analysis():
    run_js([*CORE, 'loadCandidateReportSheet'], HARNESS + r"""
const slot={innerHTML:''};
const download={disabled:true};
const sheet={hidden:false,dataset:{},querySelector:selector=>selector==='[data-signal-report]'?slot:null,querySelectorAll:()=>[download]};
const handleZippickReportScoreClick=()=>false;
const fetchAptReport=()=>assert.fail('report must already be served');
const item={...candidate('거여5단지',60),budgetReportRequired:true,budgetReportPrepared:true,reportPeerState:'ready'};
item.reportPeerResolvedKey=zippickReportAreaKey(item);
const opening=loadCandidateReportSheet(sheet,item);
assert.match(slot.innerHTML,/^FINAL:거여5단지:60:/);
assert.equal(reportViews.length,1);
assert.equal(download.disabled,false);
assert.equal(typeof sheet.onclick,'function');
opening.catch(error=>{console.error(error);process.exitCode=1;});
""")


def test_completed_report_updates_visible_score_before_the_button_unlocks():
    run_js(['refreshMarketInsight'], r"""
const item={name:'단지',locationScore:{score:66}};
const badge={outerHTML:'old score 67'};
const card={dataset:{candidateKey:'단지'},querySelector:selector=>selector==='.candidate-score-badges'?badge:null};
const currentBudgetData={},candidateListMode='all',candidateViewMode='list';
const budgetResultEl={querySelectorAll:()=>[card]};
const candidateIdentityKey=i=>i.name;
const candidateTopScoreBadgesHtml=i=>`score ${i.locationScore.score}`;
refreshMarketInsight(item);
assert.equal(badge.outerHTML,'score 66');
""")


def test_score_refresh_name_spacing_keeps_the_report_button_bound_to_its_area():
    run_js(['parcelIdentityKey','candidateIdentityKey','candidateRowsForLookup',
            'refreshLocationScoreSheet','budgetCandidateReportReady',
            'canOpenBudgetCandidateReport','setCandidateDetailOpen'], r"""
const candidateDisplayName=i=>i.displayName||i.name;
const item={name:'휘경해모로프레스티지',displayName:'휘경해모로프레스티지',
 apartmentId:'11230120401250',region:'동대문구',legalDong:'휘경동',jibun:'375',
 areaLabel:'전용 59~60㎡',budgetReportRequired:true,reportPeerState:'ready',locationScore:{score:76}};
const zippickReportAreaKey=i=>`${i.apartmentId}:${i.areaLabel}`;
item.reportPeerResolvedKey=zippickReportAreaKey(item);
const currentBudgetData={candidates:[item],allCandidates:[item],candidateScoreDataReady:true};
const currentAptSearchItems=[],currentAptSearchRivalItems=[],aptCandidateResults=new Map();
const candidateMapEntries=[],candidateMapLocatedEntries=[{item}];
const originalKey=candidateIdentityKey(item),candidateMapSelectedKey=originalKey;
const selectedCandidateNames=new Set([originalKey]);
const trigger={setAttribute(){}};
const card={dataset:{candidateKey:originalKey},querySelector:()=>trigger};
const sheet={hidden:true,closest:()=>card,setAttribute(){},querySelector:()=>null};
const budgetResultEl={querySelectorAll:()=>[sheet]};
const sameCandidateScoreIdentity=(a,b)=>a.apartmentId===b.apartmentId&&a.areaLabel===b.areaLabel;
const locationScoreRefreshPayload=i=>i;
const locationScoreSheetRequest=0,locationScoreSheet={hidden:true};
const getJson=async()=>({candidate:{...item,name:'완전히 다른 공식 별칭',locationScore:{score:73}}});
const repaintCandidateScoreBadges=()=>{},syncCandidateReportScores=()=>{};
const ensureZippickDevelopmentInsight=()=>{},ensureCandidateCommuteProfile=()=>{};
const scheduleZippickReportMaps=()=>{},syncCandidateDetailScrollLock=()=>{};
let openedItem;
const loadCandidateReportSheet=(s,i)=>{openedItem=i;};
(async()=>{
 await refreshLocationScoreSheet(item,null,{force:true});
 assert.equal(item.name,'완전히 다른 공식 별칭');
 assert.equal(item.locationScore.score,73);
 // The button uses the same lookup as the actual delegated click handler.
 const clicked=candidateRowsForLookup().find(row=>candidateIdentityKey(row)===card.dataset.candidateKey);
 assert.equal(clicked,item,'score refresh detached the visible report button');
 assert.equal(canOpenBudgetCandidateReport(clicked),true);
 setCandidateDetailOpen(sheet,true);
 assert.equal(sheet.hidden,false);assert.equal(openedItem,item);
 assert.equal(candidateMapLocatedEntries.find(entry=>candidateIdentityKey(entry.item)===candidateMapSelectedKey).item,item);
 assert.ok(selectedCandidateNames.has(candidateIdentityKey(item)));
 for(const patch of [{apartmentId:'other'},{region:'중랑구'},{legalDong:'이문동'},{jibun:'376'},
  {kaptCode:'other'},{complexNo:'other'},{areaLabel:'전용 84~85㎡'}])
  assert.notEqual(candidateIdentityKey({...item,...patch}),originalKey);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_saved_comparison_keys_keep_all_identity_fields_when_name_spacing_changes():
    run_js(['parcelIdentityKey','candidateIdentityKey','restoredCandidateIdentityKey'], r"""
const candidateDisplayName=i=>i.name||'';
const item={apartmentId:'11230120401250',name:'휘경 해모로 프레스티지',region:'동대문구',
 legalDong:'휘경동',jibun:'375',areaLabel:'전용 59~60㎡'};
const previous=encodeURIComponent([item.apartmentId,'','',item.region,item.name,item.legalDong,item.jibun,item.areaLabel].join('\u001f'));
const restored=restoredCandidateIdentityKey(previous);
assert.equal(restored,candidateIdentityKey(item));
assert.equal(restoredCandidateIdentityKey(restored),restored);
const fields=decodeURIComponent(restored).split('\u001f');
assert.equal(fields[0],item.apartmentId);assert.equal(fields[3],item.region);
assert.equal(fields[5],item.legalDong);assert.equal(fields[6],item.jibun);assert.equal(fields[7],item.areaLabel);
for(const text of ['legacy apartment name','%invalid',''])assert.equal(restoredCandidateIdentityKey(text),text);
""")

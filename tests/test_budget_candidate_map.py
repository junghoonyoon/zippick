"""Budget maps open independently of paged reports and prioritize the chosen complex."""

import pytest

from test_report_loading import run_js


@pytest.mark.parametrize("entry", ["floating", "card", "missing"])
def test_map_opens_before_pending_reports_and_prioritizes_the_selected_complex(entry):
    run_js(
        [
            "parcelIdentityKey",
            "candidateIdentityKey",
            "handleBudgetResultClick",
            "setCandidateViewMode",
            "budgetCandidateMapRowsForOpen",
            "renderCandidateMap",
        ],
        f'const entry = "{entry}";' + r"""
const rows = Array.from({length: 12}, (_, index) => ({
  name:'같은 이름 단지', apartmentId:String(index), region:'성북구',
  legalDong:'석관동', jibun:String(100 + index), areaLabel:index === 0 ? '전용 84㎡' : '전용 59㎡',
  latitude:37.5 + index / 100, longitude:127.1,
  budgetReportPrepared:index < 10, reportPeerState:index < 10 ? 'ready' : 'pending',
}));
const selected = rows[9];
const mapView = {hidden:true, classList:{toggle(){}}, querySelector:()=>null};
const list = {hidden:false};
const analysis = {hidden:true};
const state = {hidden:false};
const caption = {hidden:true};
const canvas = {isConnected:true};
const budgetResultEl = {querySelector:selector => selector === '[data-candidate-list]' ? list : null};
const candidateMapViewElement = () => mapView;
const candidateMapQuery = selector => ({
  '[data-candidate-map]':canvas, '[data-candidate-map-state]':state,
  '[data-candidate-map-caption]':caption,
})[selector];
const document = {activeElement:null, querySelectorAll:()=>[], body:{classList:{toggle(){}}}};
const window = {scrollY:0};
const HTMLElement = class {};
const currentBudgetData = {pagedReports:true, visibleCandidates:rows.slice(0, 10), mapCandidates:rows};
const CANDIDATE_PAGE_SIZE = 10;
const CANDIDATE_MAP_FUNDING_FILTERS = [{key:'fit'},{key:'short'}];
const candidateMapFundingFilters = new Set(['fit']);
const candidateMapFundingKey = item => item === selected ? 'short' : 'fit';
const candidateMapVisibleLocatedEntries = entries => entries.filter(entry =>
  candidateMapFundingFilters.has(candidateMapFundingKey(entry.item)));
const trackDailyActiveUser = () => {}, trackEvent = () => {}, syncCandidateMapFundingFilterControls = () => {};
const setConditionStage = () => { analysis.hidden = false; };
const pendingBudgetRows = items => items.filter(item => !item.budgetReportPrepared);
const prepareBudgetPage = () => { setConditionStage('analysis'); };
let candidateMapOrigin = 'budget', candidateViewMode = 'list', candidateMapSelectedKey = '';
let candidateMap, candidateMapContainer, candidateMapKakao, candidateMapLastLevel, candidateMapLocatedEntries;
let candidateMapPresentationMode = 'clusters';
let candidateMapReturnScrollY, candidateMapTrigger, candidateMapRenderGeneration = 0;
const candidateMapRedevelopmentFocus = null, candidateMapReturnToReport = null;
const resetCandidateMap = () => { candidateMapRenderGeneration++; };
const requestAnimationFrame = callback => callback();
const scheduleCandidateMapRedevelopmentZones = () => {};
const setCandidateMapState = title => { state.hidden = false; state.title = title; };
const mapCalls = [];
const loadMapApi = async () => ({maps:{
  Map:class {
    setBounds() {}
    setCenter(point) { mapCalls.push(['center', point.latitude]); }
  },
  LatLng:class { constructor(latitude, longitude) { Object.assign(this, {latitude, longitude}); } },
  LatLngBounds:class { extend() {} },
  services:{Geocoder:class {}},
  event:{addListener(){}},
}});
const candidateMapBoundsForEntries = () => null;
const focusCandidateMapEntry = located => mapCalls.push(['focus', located.item]);
const renderCandidateMapClusters = (_kakao, located) => mapCalls.push(['clusters', located]);
const renderCandidateMapMarkers = (_kakao, located, options) => {
  candidateMapPresentationMode = 'markers';
  mapCalls.push(['markers', located, options]);
};
const appendCandidateMapEntry = (_kakao, item) => mapCalls.push(['append', item]);
const tick = (ms = 0) => new Promise(resolve => setTimeout(resolve, ms));
let release;
const waiting = new Promise(resolve => { release = resolve; });
const geocodeCalls = [];
const geocodeCandidate = async (_geocoder, _kakao, item) => {
  geocodeCalls.push(item);
  if (item === selected && entry === 'missing') return null;
  if (item !== selected) await waiting;
  return {item, latitude:item.latitude, longitude:item.longitude};
};
(async () => {
  const dataset = {candidateView:'map'};
  if (entry !== 'floating') dataset.candidateMapKey = candidateIdentityKey(selected);
  await handleBudgetResultClick({target:{closest:selector =>
    selector === '[data-candidate-view]' ? {dataset} : null}});
  assert.equal(mapView.hidden, false, 'map should open before any report or address finishes');
  assert.equal(list.hidden, true);
  assert.equal(analysis.hidden, true, 'map must not switch to the analysis screen');
  if (entry === 'card') {
    assert.equal(geocodeCalls[0], selected);
    await tick();
    assert.deepEqual(mapCalls.find(call => call[0] === 'focus'), ['focus', selected]);
    assert.equal(state.hidden, true);
  }
  if (entry === 'floating') assert.equal(geocodeCalls.length, 10);
  release();
  for (let delay = 0; delay < 10 && geocodeCalls.length < rows.length; delay++) await tick();
  await tick();
  assert.deepEqual(new Set(geocodeCalls), new Set(rows), 'map must request candidates beyond page one');
  assert.equal(candidateMapLocatedEntries.length, entry === 'missing' ? 11 : 12);
  if (entry === 'card') {
    assert.equal(mapCalls.filter(call => call[0] === 'markers').length, 1, 'later pins must preserve the open card');
    assert.equal(mapCalls.filter(call => call[0] === 'append').length, 11);
  }
  if (entry === 'missing') {
    assert.equal(mapCalls.some(call => call[0] === 'focus'), false);
    assert.equal(mapCalls.some(call => call[2]?.selectFirst), false);
    assert.match(caption.textContent, /선택한 단지의 위치를 찾지 못했어요/);
  }
  assert.equal(rows[11].reportPeerState, 'pending', 'opening the map must not start report requests');
})().catch(error => {console.error(error); process.exitCode = 1;});
""",
    )


def test_unprepared_budget_map_report_uses_the_full_report_for_the_selected_area():
    run_js(
        ["aptReportContextParams", "fetchAptReport"],
        r"""
const aptReportCache = new Map();
const zippickTradeAreaScope = item => item.tradeAreaScope;
const requests = [];
const scope = {label:'전용 59㎡', minSqm:59, maxSqm:60, upperInclusive:false};
const getJson = async url => {
  const parsed = new URL(url, 'http://localhost');
  requests.push(parsed);
  return {report:{tradeAreaScope:scope, priceDataCollection:{status:'ready'}}};
};
(async () => {
  const item = {name:'같은 이름 단지', region:'성북구', legalDong:'석관동', jibun:'109',
    apartmentId:'sample-9', tradeAreaScope:scope};
  await fetchAptReport(item.name, item.region, {...item, budgetListRank:11});
  await fetchAptReport(item.name, item.region, item);
  assert.equal(requests[0].pathname, '/api/apartment-report');
  assert.equal(requests[0].searchParams.get('budget_report'), '1');
  assert.equal(requests[0].searchParams.get('apartment_id'), 'sample-9');
  assert.equal(requests[0].searchParams.get('legal_dong'), '석관동');
  assert.equal(requests[0].searchParams.get('jibun'), '109');
  assert.equal(requests[0].searchParams.get('area_label'), '전용 59㎡');
  assert.equal(requests[1].searchParams.has('budget_report'), false);
})().catch(error => { console.error(error); process.exitCode = 1; });
""",
    )


def test_funding_toggle_keeps_map_and_restores_filtered_markers():
    run_js(
        ["renderBudgetCandidates", "updateBudgetMapFunding", "candidateMapVisibleLocatedEntries",
         "refreshCandidateMapFundingView", "showCandidateMapFilteredEmptyState"],
        r"""
const rows = [{id:1, policyImpact:{status:"short"}}, {id:2, policyImpact:{status:"short"}}];
const controls = [{checked:true},{checked:true}], preview = {hidden:false}, state = {};
const candidateMapViewElement = () => ({querySelectorAll:()=>controls});
const candidateMapQuery = sel => sel.includes("preview") ? preview : state;
const candidateMap = {getLevel:()=>4}, candidateMapKakao = {}, candidateMapOrigin = "budget";
const candidateMapSourceRows = rows, candidateMapLocatedEntries = rows.map(item=>({item}));
const candidateMapFundingFilters = new Set(["fit"]), candidateMapFundingKey = () => "fit";
const candidateIdentityKey = item=>item.id, candidateMapPresentationMode = "markers";
let candidateMapFilteredKeys = null, candidateMapSelectedKey = 1, candidateViewMode = "map";
let markers = rows, title, currentBudgetData, candidateVisibleCount = 10;
let includeAdditionalFundingCandidates = false;
const clearCandidateMapMarkers = ()=>{markers=[]}, clearCandidateMapClusters = ()=>{};
const setCandidateMapState = text=>{title=text;state.hidden=false};
const setCandidateMapDetailOpen = ()=>{}, renderCandidateMapMarkers = (_,entries)=>{markers=entries.map(e=>e.item)};
const budgetResultsReady = ()=>true, candidateHasVerifiedSelectedArea = ()=>true;
const candidateWithinBudgetRange = ()=>true, candidateMatchesActiveFilters = ()=>true;
const showPolicyExcludedCandidates = false, budgetSort = "recommended", sortCandidateRows = rows=>rows;
const CANDIDATE_PAGE_SIZE = 10, document = {body:{classList:{remove(){}}}};
const setConditionStage = ()=>{}, syncCompareSelection = ()=>{}, budgetResultEl = {classList:{add(){}}};
const replaceBudgetResultHtml = ()=>{}, candidateResultsToolbarHtml = ()=>"", budgetEmptyStateHtml = ()=>"";
renderBudgetCandidates({allMatches:true,candidates:rows,budgetEok:6.66},
  {preserveSelection:true,fundingToggle:true});
assert.equal(candidateViewMode,"map");
assert.deepEqual(currentBudgetData.mapCandidates,[]);
assert.ok(controls.every(c=>!c.checked) && preview.hidden && !state.hidden);
assert.match(title,/자기자금/);
assert.deepEqual(markers,[]);
includeAdditionalFundingCandidates = true;
updateBudgetMapFunding(rows);
assert.ok(controls.every(c=>c.checked) && state.hidden);
assert.deepEqual(markers,rows);
updateBudgetMapFunding([rows[1]]);
assert.deepEqual(markers,[rows[1]]);
candidateMapFundingFilters.clear();
updateBudgetMapFunding(rows);
assert.deepEqual(markers,[]);
assert.match(title,/자금 상태/);
""",
    )

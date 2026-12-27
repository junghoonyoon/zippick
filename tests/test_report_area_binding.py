"""Selected-area reports must keep one transaction and reject obsolete responses."""
import datetime as dt
import json
from pathlib import Path
import re
import shutil
import subprocess
from contextlib import ExitStack
from unittest.mock import patch

import pytest
import molit_transactions as molit
import price_valuation

HTML = Path(__file__).resolve().parents[1] / '앱화면/real-estate-search.html'
CORE = ['zpNum', 'zippickTradeAreaScope', 'zippickAreaContains', 'zippickLatestTradeDetails',
        'zippickBuyBandTradeMatchesArea', 'zippickValuationMatchesTrade', 'zippickReportAreaKey', 'zippickReconstructionModel', 'syncCandidateMarketFacts']


def run_js(script, extra=()):
    if not shutil.which('node'):
        pytest.skip('Node required')
    source = HTML.read_text()
    functions = [re.search(r'^    (?:async )?function '+name+r'\([^\n]*\) \{.*?^    \}', source, re.M | re.S).group()
                 for name in [*CORE, *extra]]
    result = subprocess.run(['node'], input="const assert=require('node:assert/strict');\n"+'\n'.join(functions)+'\n'+script,
                            text=True, capture_output=True)
    assert result.returncode == 0, result.stderr


def test_missing_selected_area_only_offers_verified_alternative_sizes():
    run_js(r'''
const esc=String;
const item={apartmentId:'11320100000422',name:'동아',region:'도봉구',jibun:'26',legalDong:'창동',areaLabel:'84㎡',
 latestTradeStatus:'no_selected_area_trade',reportAreaOptions:[{value:'84.97'},{value:'89.45'},{value:'109.5'}]};
const html=zippickReportAreaChoices(item);
assert.match(html,/data-apartment-id="11320100000422"/);
assert.match(html,/data-zpr-area="89.45"/);
assert.match(html,/data-zpr-area="109.5"/);
assert.doesNotMatch(html,/84.97/);
item.latestTradeStatus='lookup_failed';
assert.equal(zippickReportAreaChoices(item),'');
''', ['zippickReportAreaChoices'])


def test_client_uses_the_server_area_filter_and_keeps_decimal_areas():
    labels = ['전용 59㎡', '84.97', '전용 60~60㎡', '전용 50~59㎡']
    cases = [{'scope':molit.area_scope(label), 'area':area,
              'matches':molit._matches_area({'exclusiveArea':area}, label)}
             for label in labels for area in [49, 50, 58.99, 59.43, 59.98, 60, 64.5, 74.9, 84.97, 85.98]]
    run_js('const cases='+json.dumps(cases)+';'+r'''
for (const c of cases) {
  const item={tradeAreaScope:c.scope, latestDealPriceEok:10,latestDealExclusiveArea:c.area,latestDealDate:'2026-10-01'};
  assert.equal(zippickBuyBandTradeMatchesArea(item),c.matches,JSON.stringify(c));
}
assert(zippickBuyBandTradeMatchesArea({areaLabel:'50~59㎡',displayAreaLabel:'50㎡',
 latestDealPriceEok:10,latestDealExclusiveArea:59.98}));
''')


def test_latest_price_date_area_and_floor_are_never_combined_across_records():
    run_js(r'''
const item={displayAreaLabel:'59㎡',latestDealPriceEok:99,latestDealDate:'2026-10-20',
 latestTrade:{dealAmountEok:10,exclusiveArea:59.98,dealDate:'2026-10-01',floor:'7'}};
assert.deepEqual(zippickLatestTradeDetails(item),{price:10,area:59.98,date:'2026-10-01',floor:'7'});
item.latestDealExclusiveArea=59.98;
assert.deepEqual(zippickLatestTradeDetails(item),{price:99,area:59.98,date:'2026-10-20',floor:''});
item.latestDealExclusiveArea=84.97;
assert.equal(zippickLatestTradeDetails(item).price,10,'use the matching complete record');
''')


def test_switching_area_discards_the_old_band_and_request_label():
    run_js(r'''
const previous={name:'선택단지',areaLabel:'50~59㎡',displayAreaLabel:'59㎡',areaMin:50,areaMax:59,
 valuation:{status:'ready',areaLabel:'59㎡',fairPrice:{lowEok:8,centerEok:9,highEok:10}},
 latestDealPriceEok:10,latestDealDate:'2026-09-01',latestDealExclusiveArea:59.98,latestDealFloor:'1'};
const payload={resolvedArea:'84.97',tradeAreaScope:{label:'84.97',minSqm:83.97,maxSqm:85.97,upperInclusive:true},
 latestTrade:{dealAmountEok:20,exclusiveArea:84.97,dealDate:'2026-10-01',floor:'12'},estimate:{}};
const changed=aptMarketCandidate(previous,payload);
assert.equal(changed.valuation.status,'loading');
assert.equal(changed.areaLabel,'84.97');
assert.equal(aptReportContextParams(changed).get('area_label'),'84.97');
assert.deepEqual(zippickLatestTradeDetails(changed),{price:20,area:84.97,date:'2026-10-01',floor:'12'});
const empty=aptMarketCandidate(changed,{resolvedArea:'59.98',latestTrade:{},estimate:{}});
assert.equal(zippickLatestTradeDetails(empty).price,0,'an empty selected unit must not inherit the prior unit price');
''', ['aptMarketCandidate', 'aptReportContextParams'])


def test_a_band_from_another_area_or_another_evaluated_trade_is_rejected():
    run_js(r'''
const item={areaLabel:'84㎡',latestDealPriceEok:20,latestDealDate:'2026-10-01',latestDealExclusiveArea:84.97,latestDealFloor:'12',
 valuation:{areaLabel:'59㎡'}};
assert.equal(zippickValuationMatchesTrade(item),false);
item.valuation={areaLabel:'84㎡',evaluatedTrade:{dealAmountEok:20,dealDate:'2026-10-01',exclusiveArea:84.97,floor:'12'}};
assert(zippickValuationMatchesTrade(item));
item.valuation.evaluatedTrade.floor='7';
assert.equal(zippickValuationMatchesTrade(item),false);
''')


def test_reverse_responses_during_59_84_59_switch_cannot_overwrite_current_trade():
    run_js(r'''
const waiting=[];
const fetchAptReport=()=>new Promise(resolve=>waiting.push(resolve));
const zippickRefreshReportLocation=()=>{};
const scope=area=>({label:String(area),minSqm:area-1,maxSqm:area+1,upperInclusive:true});
const report=(area,price,floor)=>({report:{tradeAreaScope:scope(area),peers:[],
 latestDealPriceEok:price,latestDealExclusiveArea:area,latestDealDate:'2026-10-01',latestDealFloor:floor,
 valuation:{status:'ready',areaLabel:String(area)}}});
(async()=>{
 const item={name:'선택단지',apartmentId:'unit-test',tradeAreaScope:scope(59)};
 const first=ensureZippickReportPeers(item);
 item.tradeAreaScope=scope(84); const second=ensureZippickReportPeers(item);
 item.tradeAreaScope=scope(59); const third=ensureZippickReportPeers(item);
 assert.equal(waiting.length,3);
 waiting[2](report(59,11,'7'));await third;
 waiting[0](report(59,9,'1'));await first;
 waiting[1](report(84,20,'12'));await second;
 assert.equal(item.latestDealPriceEok,11);
 assert.equal(item.latestDealExclusiveArea,59);
 assert.equal(item.latestDealFloor,'7');
 assert.equal(item.valuation.areaLabel,'59');
 assert.equal(item.reportPeerState,'ready');
})().catch(e=>{console.error(e);process.exitCode=1;});
''', ['ensureZippickReportPeers'])


def test_newer_report_trade_replaces_area_and_floor_as_well_as_price_and_date():
    import search_server as server
    entity={'name':'단지검수', 'district':'검수구', 'legalDong':'가동','jibun':'1','apartmentId':'test-only'}
    older={'latestDealPriceEok':9, 'latestDealDate':'2026-09-01','latestDealExclusiveArea':84.2,'latestDealFloor':'1'}
    newer={'latestDealPriceEok':10,'latestDealDate':'2026-10-01','latestDealExclusiveArea':84.97,'latestDealFloor':'12'}
    with ExitStack() as stack:
        for module, name, value in [
            (server.molit_transactions,'configured',True), (server.molit_transactions,'source_rows_for_entity',[]),
            (server.molit_transactions,'prefetch_months',None), (server.molit_transactions,'price_band_for_apartment',older),
            (server.molit_transactions,'latest_transaction_for_apartment',newer),
            (server.momentum_signals,'attach_signals',None), (server.momentum_signals,'district_peer_reports',[]),
            (server.location_scores,'attach_scores',None), (server.market_indicators,'attach',None),
            (server.price_valuation,'attach_valuations',None), (server.liquidity_history,'for_apartment',{}),
            (server.future_transformation,'analyze',{}), (server.future_transformation,'public_facts',{}),
        ]:
            stack.enter_context(patch.object(module,name,return_value=value))
        result=server._apartment_report(entity['name'],'검수구',area_label='전용 84㎡',entity_override=entity)['report']
    assert {k:result[k] for k in newer} == newer
    assert result['latestTrade']=={'dealAmountEok':10,'dealDate':'2026-10-01','exclusiveArea':84.97,'floor':'12'}
    assert result['tradeAreaScope']==molit.area_scope('전용 84㎡')


def test_valuation_cannot_use_a_transaction_from_a_different_selected_area():
    result=price_valuation.valuation_for_candidate({'priceIdentityVerified':True,'areaLabel':'59㎡',
        'latestDealExclusiveArea':84.97,'latestDealDate':'2026-10-01'},today=dt.date(2026,11,4))
    assert result['status']=='unavailable'
    assert '면적이 맞지 않아' in result['reason']


def test_card_reports_and_rivals_use_the_same_selected_market_facts():
    run_js(r'''
const esc=String, compactDealDate=date=>date;
const facts={name:'표본',region:'예시구',apartmentId:'A',legalDong:'가동',jibun:'1',
 areaLabel:'59.96',displayAreaLabel:'전용 59.96㎡',buildingAge:8,buildYear:2018,
 latestDealExclusiveArea:59.96,latestDealPriceEok:24.53,latestDealDate:'2026-12-08',latestDealFloor:'3',
 recentAveragePriceEok:25.88,transactionCount:8,tradeLookbackMonths:24,
 locationScore:{score:72,scoreFormulaVersion:'common'},signals:{score:54}};
const old={...facts,areaLabel:'84.98',latestDealExclusiveArea:84.98,latestDealPriceEok:31,
 statsThrough:"2026-11-01",recent3TradeCount:8,currentEstimateMidPriceEok:32,locationScore:{score:94},lastObservedDealPriceEok:30,latestJeonseDepositEok:8};
const card=aptMarketCandidate(old,{resolvedArea:'59.96',candidate:facts,estimate:{midPriceEok:25.9,sampleCount:5}});
assert.equal(candidateTitleAreaText(card),'59㎡ (전용 18평)');
assert.equal(candidateDetailAreaText(card),'59.96㎡');
assert.equal(card.recentAveragePriceEok,25.88);
assert(!card.statsThrough && !card.recent3TradeCount && !card.currentEstimateMidPriceEok);
assert.equal(card.midPriceEok,25.9);
assert.equal(card.transactionCount,8);
assert.equal(card.locationScore.score,72);
assert.equal(card.latestJeonseDepositEok,undefined);
assert.equal(card.lastObservedDealPriceEok,undefined);
assert.equal(candidateBuildingAgeMeta(card),'2018년 (8년차)');
const peer=aptSearchRivalMapItem(facts);
assert.equal(peer.displayAreaLabel,card.displayAreaLabel);
assert.equal(candidateMapDisplayPrice(peer).value,'24.53억');
assert.equal(peer.locationScore.score,card.locationScore.score);
const sparse=aptSearchRivalMapItem({name:'거래부족',priceEok:24.5,displayAreaLabel:'전용 59㎡'});
assert.equal(candidateMapDisplayPrice(sparse).value,'자료 부족');
assert.equal(sparse.displayAreaLabel,'전용 59㎡');
const blank=aptMarketCandidate(card,{resolvedArea:'84.98',candidate:{areaLabel:'84.98'},latestTrade:card.latestTrade});
assert.equal(blank.locationScore,null);
assert(!blank.latestDealPriceEok);
assert(!blank.roneEstimate.latestTrade.dealAmountEok);
''',
        ['aptMarketCandidate', 'candidateSelectedAreaLabel', 'candidateTitleAreaText', 'candidateDetailAreaText', 'candidateBuildingAgeMeta',
         'aptSearchRivalMapItem','candidateMapDisplayPrice','policyMoney'])


def test_card_area_uses_exclusive_pyeong_without_changing_the_selected_area():
    run_js(r'''
const selected={displayAreaLabel:'전용 84.97㎡',areaLabel:'84.97',latestDealExclusiveArea:59.96};
assert.equal(candidateTitleAreaText(selected),'84㎡ (전용 25평)');
assert.equal(candidateDetailAreaText(selected),'84.97㎡');
assert.equal(selected.areaLabel,'84.97');
assert.equal(candidateTitleAreaText({latestDealExclusiveArea:74.62}),'74㎡ (전용 22평)');
assert.equal(candidateTitleAreaText({areaLabel:'114.92'}),'114㎡ (전용 34평)');
assert.equal(candidateTitleAreaText({areaLabel:'49.91'}),'49㎡ (전용 15평)');
assert.equal(candidateTitleAreaText({areaLabel:'84.04'}),'84㎡ (전용 25평)');
assert.equal(candidateTitleAreaText({areaLabel:'84.6'}),'84㎡ (전용 25평)');
assert.equal(candidateTitleAreaText({areaLabel:'84~85',displayAreaLabel:'전용 84㎡'}),'');
assert.equal(candidateTitleAreaText({areaLabel:'84~85',latestDealExclusiveArea:84.61}),'84㎡ (전용 25평)');
assert.equal(candidateTitleAreaText({areaLabel:'84~85',latestDealExclusiveArea:59.94}),'');
assert.equal(candidateTitleAreaText({displayAreaLabel:'상관없음'}),'');
''', ['candidateSelectedAreaLabel', 'candidateTitleAreaText', 'candidateDetailAreaText'])


def test_report_identity_conflict_cannot_change_a_trade_and_missing_results_clear_the_old_record():
    run_js(r'''
const row={apartmentId:'A',name:'같은이름',region:'예시구',legalDong:'가동',jibun:'1',areaLabel:'59.96',
 latestDealPriceEok:24.5,latestDealDate:'2026-12-08',latestDealExclusiveArea:59.96,latestDealFloor:'3'};
const zippickRefreshReportLocation=()=>{};
const incoming={...row,tradeAreaScope:zippickTradeAreaScope(row),apartmentId:'B',latestDealPriceEok:99};
const fetchAptReport=async()=>({report:incoming});
(async()=>{
 await ensureZippickReportPeers(row);
 assert.equal(row.reportPeerState,'error');
 assert.equal(row.latestDealPriceEok,24.5);
 Object.assign(incoming,{apartmentId:'A',latestDealPriceEok:null,latestTradeStatus:'no_selected_area_trade',locationScore:{score:80,parts:[{key:'demand'}]}});
 await ensureZippickReportPeers(row);
 assert.equal(row.reportPeerState,'ready');
 assert.equal(zippickLatestTradeDetails(row).price,0);
 assert.equal(row.latestDealFloor,'');
 assert.equal(row.locationScore.score,null);
 assert.equal(row.locationScore.parts[0].key,'demand');
})().catch(e=>{console.error(e);process.exitCode=1;});
''', ['ensureZippickReportPeers'])


def test_leader_and_direct_selection_share_the_same_area_option_and_cancel_stale_requests():
    run_js(r'''
const card = {isConnected:true, dataset:{aptAreaRequest:"0"}, querySelector:()=>({})};
const aptSearchResults = {querySelector:()=>card};
const budgetMinArea={value:"84"}, leaderAreaText=String, calls=[];
const selectAptArea=async (_, area)=>calls.push(area);
const enrichAptAreaOptions=async item=>{
  if(item.cancel) card.dataset.aptAreaRequest="2";
  return [{value:"59.96"},{value:"84.98"}];
};
(async()=>{
 await enrichAptAffordability([{preferredArea:"59"}]);
 await enrichAptAffordability([{preferredArea:"59.64"}]);
 await enrichAptAffordability([{preferredArea:"84",cancel:true}]);
 assert.deepEqual(calls,["59.96","59.64"]);
})().catch(e=>{console.error(e);process.exitCode=1;});
''', ['enrichAptAffordability'])


def test_cached_budget_and_report_resolve_the_same_trade_without_replacing_it_with_an_estimate():
    import budget_candidates as budget
    entity = {"name":"검증단지","district":"예시구","apartmentId":"example"}
    band = dict(areaLabel="59.96",latestDealPriceEok=24.5,latestDealDate="2026-12-08",
                latestDealExclusiveArea=59.96,latestDealFloor="3",minPriceEok=24.5,
                midPriceEok=25.9,maxPriceEok=26.4,averagePriceEok=25.88,transactionCount=8,
                recent3TradeCount=5,lookbackMonths=6)
    seed = dict(name=entity["name"],region="예시구",areaLabel="59.96")
    with patch.object(molit,"cached_price_band_for_apartment",return_value=band) as local, \
         patch.object(molit,"price_band_for_apartment",return_value=band) as live, \
         patch.object(budget,"_apply_jeonse_ratio"):
        candidate=budget._apply_live_price(seed.copy(),entity=entity,cached_only=True)
        live.assert_not_called()
        report=budget._apply_live_price(seed.copy(),entity=entity)
        assert local.call_args == live.call_args
    assert candidate == report
    assert budget._candidate_purchase_cap_price(candidate) == 24.5
    assert [candidate[field] for field in ("latestDealPriceEok","latestDealDate","latestDealFloor",
                                          "latestDealExclusiveArea","recentAveragePriceEok")] == [24.5,"2026-12-08","3",59.96,25.88]


def test_name_only_search_keeps_selected_scope_even_when_no_deal_was_found():
    import budget_candidates as budget
    entity = dict(name="단지표본", district="테스트구", legalDong="테스트동", jibun="2",
                  households=1500, approvedAt="1988-01-01", apartmentId="sample")
    def score(rows, **kwargs):
        budget.location_scores.attach_scores(rows, lambda row: entity)

    with patch.object(budget, "_find_entities", return_value=[entity]), \
         patch.object(budget, "_load_price_bands", return_value=[]), \
         patch.object(budget, "_apply_live_price"), patch.object(budget, "_apply_last_observed_deal"), \
         patch.object(budget, "_finalize_candidate_rows", side_effect=score), \
         patch.object(budget.location_scores, "_purchase_score_parts", return_value=[{"key":"demand","score":80, "details":[{"key":key,"score":80,"reason":"확인"} for key in ("station","education","supply_pressure")]}]), \
         patch.object(budget.location_scores, "_weighted_score_for_categories", return_value=(80, 1)) as total:
        row = budget.apartment_candidate_result("단지표본", region="테스트구", area="59.96")
    assert row["tradeAreaScope"] == molit.area_scope("59.96")
    assert row["locationScore"]["score"] is None
    assert row["locationScore"]["referenceParts"][0]["score"] == 80
    assert row["locationScore"]["status"] == "insufficient"
    assert not row["locationScore"]["firstLookEligible"]
    total.assert_not_called()

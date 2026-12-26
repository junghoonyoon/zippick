"""Regression checks for interrupted score loading and recovery.

Exercise the production JavaScript with controlled API responses. The tests do
not depend on live market data or arbitrary browser delays.
"""
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "앱화면" / "real-estate-search.html"


class BudgetScoreLifecycleTest(unittest.TestCase):
    def run_js(self, names, script):
        html = APP.read_text(encoding="utf-8")
        functions = []
        for name in names:
            match = re.search(
                r"^    (?:async )?function " + re.escape(name) + r"\([^\n]*\) \{.*?^    \}",
                html, re.M | re.S,
            )
            self.assertIsNotNone(match, name)
            functions.append(match.group())
        result = subprocess.run(
            ["node"], input="\n".join(functions) + "\n" + script,
            text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_reload_restarts_unfinished_scores_and_preserves_lists_without_reports(self):
        self.run_js(["budgetPayloadUsesCurrentCandidateSchema", "budgetResultsReady", "budgetStateNeedsRefresh"], """
          const assert=require('node:assert/strict');
          const CANDIDATE_RESULT_SCHEMA_VERSION=33;
          const budgetPayloadUsesCurrentLocationScoreFormula=data=>
            [...(data.candidates||[]),...(data.policyExcludedCandidates||[])].every(row=>!row.stale);
          const complete={candidateResultSchemaVersion:33,budgetEok:9.2,
            enrichmentPending:false,candidateScoreDataReady:true,candidates:[{reportPeerState:'error'}]};
          const saved={currentPurchasePower:{budgetEok:9.2},currentBudgetData:complete};
          assert.equal(budgetStateNeedsRefresh(saved),false);
          for (const flags of [{enrichmentPending:true},{initialStage:true},{resultLimited:true},
                              {candidateScoreDataReady:false,enrichmentStage:'score_error'},
                              {candidates:[{stale:true}]}]) {
            assert.equal(budgetStateNeedsRefresh({...saved,currentBudgetData:{...complete,...flags}}),true);
          }
          assert.equal(budgetStateNeedsRefresh({...saved,currentBudgetData:{...complete,budgetEok:8}}),true);
        """)
        html = APP.read_text(encoding="utf-8")
        restore = re.search(r"function restoreNaverReturnState\(\) \{.*?\n    \}", html, re.S).group()
        self.assertLess(restore.index("budgetStateNeedsRefresh(saved)"), restore.index("renderBudgetCandidates(saved.currentBudgetData"))
        self.assertIn("void loadBudgetCandidates();", restore)

    def test_only_complete_current_snapshots_can_skip_analysis(self):
        self.run_js(["budgetResultsReady", "compactBudgetResult", "readBudgetBrowserCache", "writeBudgetBrowserCache"], """
          const assert=require('node:assert/strict');
          let completedBudgetSnapshot=null, version='v1', source='s1';
          const getJson=async()=>({version,sharedData:{status:'ready',dataRevision:source}});
          const budgetBrowserCacheTtlMs=600000;
          const budgetPayloadSupportsNearbyRegions=()=>true, budgetPayloadUsesCurrentCandidateSchema=()=>true;
          const budgetPayloadUsesCurrentLocationScoreFormula=()=>true, budgetPayloadUsesCurrentSignalFormula=()=>true;
          const row={reportPeerState:'loading'};
          const data={budgetVersion:version,reportRevision:source,candidates:[row],mapCandidates:[row],allCandidates:[row]};
          const read=()=>readBudgetBrowserCache('k',new AbortController().signal);
          (async()=>{
            writeBudgetBrowserCache('k',data);
            assert.equal(await read(), null);
            data.candidateScoreDataReady=true;
            Object.assign(row,{marketInsightState:'loading',leaderContextState:'loading',
              leaderComparisonPending:true,budgetTrendExpanded:true});
            writeBudgetBrowserCache('k',data);
            assert.equal(row.marketInsightState,'loading','persisting must not interrupt the active request');
            assert.equal(row.reportPeerState,'loading');
            const copy=await read();
            assert.equal(copy.mapCandidates, undefined);
            assert.equal(copy.allCandidates[0].reportPeerState,'pending');
            assert.equal(copy.allCandidates[0].marketInsightState,'idle');
            assert.equal(copy.allCandidates[0].leaderContextState,'idle');
            assert.equal(copy.allCandidates[0].leaderComparisonPending,false);
            assert.equal(copy.allCandidates[0].budgetTrendExpanded,false);
            assert.equal(await readBudgetBrowserCache('other',new AbortController().signal),null);
            source='s2'; assert.equal(await read(),null);
            source='s1'; version='v2'; assert.equal(await read(),null);
            version='v1'; completedBudgetSnapshot.at=0; assert.equal(await read(),null);
          })().catch(e=>{console.error(e);process.exitCode=1});
        """)

    def test_chart_request_keeps_identity_and_never_substitutes_all_areas(self):
        self.run_js(["roneEstimateKey", "requestRoneEstimate"], """
          const assert=require('node:assert/strict');
          const roneEstimateCache=new Map(), roneEstimateInFlight=new Map(), calls=[];
          const MARKET_INSIGHT_TIMEOUT_MS=2000;
          const getJson=async url=>{
            const p=new URL(url,'http://localhost').searchParams;
            calls.push([p.get('apartment_id'),p.get('area')]);
            if (p.get('apartment_id')==='b') throw {httpStatus:409};
            return {ok:true};
          };
          const row={name:'현대', region:'서울', legalDong:'동', jibun:'1', apartmentId:'a', latestDealExclusiveArea:59.74};
          (async()=>{
            await requestRoneEstimate(row);
            await assert.rejects(requestRoneEstimate({...row,apartmentId:'b'}),e=>e.httpStatus===409);
            await requestRoneEstimate({...row,latestDealExclusiveArea:84});
            await requestRoneEstimate(row);
            assert.deepEqual(calls,[['a','59.74'],['b','59.74'],['a','84']]);
          })().catch(e=>{console.error(e);process.exitCode=1});
        """)

    def test_recommendation_order_uses_complete_scores_and_ignores_report_loading(self):
        self.run_js(["budgetRowsForAnalysis", "markBudgetReportRows", "budgetResultsReady", "candidateLocationScoreNumber", "sortCandidateRows"], """
          const assert=require('node:assert/strict');
          const candidateHasVerifiedSelectedArea=row=>!row.wrongArea;
          const candidateWithinBudgetRange=row=>!row.outside;
          const rows=Array.from({length:24},(_,score)=>({score,locationScore:{score},budgetListRank:score}));
          const outside={score:99,outside:true};
          const excluded={score:18.5};
          const data={candidateScoreDataReady:true, allCandidates:[...rows,outside], candidates:rows,
            policyExcludedCandidates:[excluded]};
          assert.equal(budgetResultsReady(data),true);
          markBudgetReportRows(data);
          const original=sortCandidateRows(rows,'recommended',24);
          assert.deepEqual(original.slice(0,10).map(row=>row.score),[23,22,21,20,19,18,17,16,15,14]);
          assert.equal(sortCandidateRows(rows,'recommended',24).slice(0,20).length,20);
          assert.equal(excluded.budgetReportRequired,true);
          assert.equal(outside.budgetReportRequired,undefined);
          assert.ok(rows.every(row=>row.budgetReportRequired && row.reportPeerState===undefined));
          rows[0].reportPeerState='error';
          rows[0].score=99;
          assert.equal(budgetResultsReady(data),true);
          assert.deepEqual(sortCandidateRows(rows,'recommended',24),original);
          rows[0].locationScore.score=99;
          assert.equal(sortCandidateRows(rows,'recommended',24)[0],rows[0]);
        """)

    def test_on_demand_chart_load_can_fail_retry_then_reopen_without_request(self):
        self.run_js(["candidateTrendControlHtml", "loadCandidateTrendInsight"], """
          const assert=require('node:assert/strict');
          const spinnerHtml=()=>'<i>loading</i>';
          const row={budgetReportPrepared:true,reportPeerState:'ready',locationScore:{score:83},signals:{score:77}};
          const sparklineSeries=item=>item.roneEstimate || null;
          const leaderComparisonCoverage=()=>({ready:true});
          const scheduleLeaderComparisonRetry=()=>assert.fail('complete chart must not retry');
          let calls=0, contextCalls=0, resolveChart;
          const ensureLeaderComparisonContext=async()=>{contextCalls++};
          const loadMarketInsight=async item=>{
            calls++; item.marketInsightState='loading';
            const ok=await new Promise(resolve=>{resolveChart=resolve});
            item.marketInsightState=ok?'ready':'error'; item.roneEstimate=ok?{series:[1,2,3]}:null;
            return ok;
          };
          const refreshMarketInsight=()=>{};
          (async()=>{
            assert.match(candidateTrendControlHtml(row),/data-trend-action="load".*차트보기/);
            assert.equal(calls,0); assert.equal(contextCalls,0);
            row.budgetTrendExpanded=true;
            const first=loadCandidateTrendInsight(row);
            assert.match(candidateTrendControlHtml(row),/disabled.*불러오는 중/);
            resolveChart(false);
            assert.equal(await first,false);
            assert.equal(row.budgetTrendExpanded,false);
            assert.match(candidateTrendControlHtml(row),/data-trend-action="load".*다시 불러오기/);
            row.budgetTrendExpanded=true;
            const retry=loadCandidateTrendInsight(row);
            resolveChart(true);
            assert.equal(await retry,true);
            assert.match(candidateTrendControlHtml(row,{expanded:true}),/data-trend-action="toggle".*차트 접기/);
            assert.match(candidateTrendControlHtml(row,{expanded:false}),/data-trend-action="toggle".*차트보기/);
            assert.equal(calls,2); assert.equal(contextCalls,2);
            assert.deepEqual(row.locationScore,{score:83});
            assert.deepEqual(row.signals,{score:77});
          })().catch(e=>{console.error(e);process.exitCode=1});
        """)

    def test_trend_reading_is_only_inside_expandable_chart_panel(self):
        self.run_js(["candidateTrendExpandedContentHtml", "candidateTrendInsightHtml"], r"""
          const assert=require('node:assert/strict');
          const esc=String;
          const sparklineSeries=item=>item.series || null;
          const candidateTrendPanelHtml=(item,series)=>series?'<svg>chart</svg>':'';
          const candidateTrendControlHtml=(item,opts)=>'<button>'+ (opts.expanded?'차트 접기':'차트보기')+'</button>';
          const candidateMarketTemperature=()=>({label:'최근 6개월 상승 흐름이에요',
            comparison:'지역보다 상승',note:'거래 근거'});
          const waiting=candidateTrendInsightHtml({});
          assert.match(waiting,/<button>차트보기<\/button>/);
          assert.match(waiting,/data-sparkline hidden><\/div>/);
          assert.doesNotMatch(waiting,/상승 흐름|지역보다 상승|거래 근거/);
          const row={series:[1,2,3]};
          const collapsed=candidateTrendInsightHtml(row);
          const split=collapsed.indexOf('data-sparkline hidden>');
          assert.ok(split>0);
          assert.doesNotMatch(collapsed.slice(0,split),/상승 흐름|지역보다 상승|거래 근거|candidate-compact-icon/);
          const expanded=candidateTrendInsightHtml(row,{trendExpanded:true});
          assert.match(expanded,/<button>차트 접기<\/button>/);
          assert.doesNotMatch(expanded,/data-sparkline hidden/);
          assert.match(expanded,/data-sparkline>[\s\S]*최근 6개월 상승 흐름이에요[\s\S]*지역보다 상승[\s\S]*거래 근거[\s\S]*<svg>chart<\/svg>/);
        """)

    def test_results_renderer_rejects_unfinished_and_failed_payloads(self):
        self.run_js(["budgetRowsForAnalysis", "budgetResultsReady", "renderBudgetCandidates"], """
          const assert=require('node:assert/strict');
          const candidateHasVerifiedSelectedArea=()=>true, candidateWithinBudgetRange=()=>true;
          const budgetCandidateReportReady=row=>row.reportPeerState==='ready';
          const document={get body(){assert.fail('cannot render incomplete results');}};
          for (const data of [
            {enrichmentPending:true,verifiedResultReady:true,candidates:[{}]},
            {candidateScoreDataReady:false,enrichmentStage:'score_error'},
            {candidateScoreDataReady:true,resultLimited:true,candidates:[{}]},
            {candidateScoreDataReady:true,error:'failed',candidates:[{}]},
          ]) renderBudgetCandidates(data);
        """)

    def test_progress_request_timeout_and_user_cancellation_are_distinct(self):
        self.run_js(["getBudgetProgress"], """
          const assert=require('node:assert/strict');const parent=new AbortController();
          let triggerTimeout;let cleared=0;
          const setTimeout=(callback,ms)=>{assert.equal(ms,15000);triggerTimeout=callback;return 1};
          const clearTimeout=()=>cleared++;
          const getJson=(_,options)=>new Promise((_,reject)=>{
            const abort=()=>reject(new DOMException('aborted','AbortError'));
            if(options.signal.aborted) abort();else options.signal.addEventListener('abort',abort,{once:true});
          });
          (async()=>{
            const timed=getBudgetProgress('job',parent.signal);triggerTimeout();
            await assert.rejects(timed,e=>e.error.includes('상태를 확인하지 못했어요'));
            const cancelled=getBudgetProgress('job',parent.signal);parent.abort();
            await assert.rejects(cancelled,e=>e.name==='AbortError');assert.equal(cleared,2);
          })().catch(e=>{console.error(e);process.exitCode=1});
        """)

    def test_refresh_storage_quota_falls_back_to_search_conditions(self):
        self.run_js(["saveRefreshPageState"], """
          const assert=require('node:assert/strict');
          const refreshPageName=()=> 'budget-result';
          const budgetReturnStatePayload=()=>({currentBudgetData:{large:'trade data'}});
          const window={scrollY:123};const currentPurchasePower={budgetEok:14};
          const activeRegion='seoul',activeRegionQuery='서울',activeLeaderCategory='price',activeLeaderAreaBucket='84';
          const leaderSido={value:'서울'},leaderSigungu={value:'중랑구'},aptSearchInput={value:''};
          const refreshPageStateKey='refresh';let saved;let calls=0;
          const sessionStorage={setItem(key,value){
            calls++;if(calls===1) throw new Error('QuotaExceededError');saved=JSON.parse(value);
          }};
          saveRefreshPageState();
          assert.equal(calls,2);assert.equal(saved.page,'condition-results');
          assert.equal(saved.budgetState,null);assert.equal(saved.currentPurchasePower.budgetEok,14);
          assert.equal(saved.scrollY,123);
        """)

    def test_reload_before_verified_cards_reconnects_the_search(self):
        self.run_js(["restoreRefreshPageState"], """
          const assert=require('node:assert/strict');
          const refreshPageStateKey='refresh',refreshPageStateTtlMs=1800000;
          const SHOW_FLOW_MAP_TAB=true;
          const state={savedAt:Date.now(),page:'condition-analysis',currentPurchasePower:{budgetEok:14},scrollY:0};
          const sessionStorage={getItem:()=>JSON.stringify(state),removeItem(){}};
          let currentPurchasePower=null,searches=0,view='';
          const renderPurchasePower=()=>{},closePurchasePowerSheet=()=>{},setActiveView=v=>view=v;
          const purchasePowerMatchesRegion=()=>true;
          const loadBudgetCandidates=async()=>{searches++};
          const requestAnimationFrame=f=>f();const window={scrollTo(){}};
          (async()=>{
            assert.equal(await restoreRefreshPageState(),true);
            assert.equal(searches,1);assert.equal(view,'condition');assert.equal(currentPurchasePower.budgetEok,14);
            state.page='flow';assert.equal(await restoreRefreshPageState(),true);
            assert.equal(searches,1);assert.equal(view,'flow');
          })().catch(e=>{console.error(e);process.exitCode=1});
        """)

    def test_heatmap_tab_stays_to_right_of_leader_and_report_badges_stay_readonly(self):
        html = APP.read_text(encoding="utf-8")
        self.assertLess(html.index('id="leaderEntry"'), html.index('id="flowEntry"'))
        self.assertIn('aria-controls="flowView"', html)
        for name in ("candidateTopScoreBadgesHtml", "zippickOverallRatingHtml"):
            body = re.search(r"function " + name + r"\([^\n]*\) \{.*?\n    \}", html, re.S).group()
            self.assertIn("<span", body)
            self.assertNotIn("<button", body)
            self.assertNotIn("-open", body)

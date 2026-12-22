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

    def test_reload_restarts_unfinished_analysis_but_preserves_complete_results(self):
        self.run_js(["budgetPayloadUsesCurrentCandidateSchema", "budgetRowsForAnalysis",
                     "budgetResultsReady", "budgetStateNeedsRefresh"], """
          const assert=require('node:assert/strict');
          const CANDIDATE_RESULT_SCHEMA_VERSION=33;
          const locationScoreNeedsRefresh=row=>!!row.stale;
          const candidateHasVerifiedSelectedArea=()=>true, candidateWithinBudgetRange=()=>true;
          const budgetCandidateReportReady=row=>row.reportPeerState==='ready';
          const ready={budgetReportPrepared:true, reportPeerState:'ready'};
          const complete={candidateResultSchemaVersion:33,budgetEok:9.2,
            enrichmentPending:false,candidateScoreDataReady:true,budgetReportsPrepared:true,candidates:[ready]};
          const saved={currentPurchasePower:{budgetEok:9.2},currentBudgetData:complete};
          assert.equal(budgetStateNeedsRefresh(saved),false);
          const failed={futureTransformation:{status:'error'}};
          for (const field of ['candidates','allCandidates']) {
            assert.equal(budgetStateNeedsRefresh({...saved,currentBudgetData:{...complete,[field]:[failed]}}),true);
          }
          for (const flags of [{budgetReportsPrepared:false},{policyExcludedCandidates:[{}]},{enrichmentPending:true},{initialStage:true},{resultLimited:true},
                              {candidateScoreDataReady:false,enrichmentStage:'score_error'},
                              {candidateScoreDataReady:false,enrichmentStage:'timeout'}]) {
            assert.equal(budgetStateNeedsRefresh({...saved,currentBudgetData:{...complete,...flags}}),true);
          }
          assert.equal(budgetStateNeedsRefresh({...saved,currentBudgetData:{...complete,budgetEok:8}}),true);
          assert.equal(budgetStateNeedsRefresh({...saved,currentBudgetData:{...complete,candidates:[{...ready,stale:true}]}}),true);
        """)
        html = APP.read_text(encoding="utf-8")
        restore = re.search(r"function restoreNaverReturnState\(\) \{.*?\n    \}", html, re.S).group()
        self.assertLess(restore.index("budgetStateNeedsRefresh(saved)"), restore.index("renderBudgetCandidates(saved.currentBudgetData"))
        self.assertIn("void loadBudgetCandidates();", restore)

    def test_only_complete_current_snapshots_can_skip_analysis(self):
        self.run_js(["budgetRowsForAnalysis", "budgetResultsReady", "compactBudgetResult",
                     "readBudgetBrowserCache", "writeBudgetBrowserCache"], """
          const assert=require('node:assert/strict');
          let completedBudgetSnapshot=null, version='v1', source='s1';
          const getJson=async()=>({version,sharedData:{status:'ready',dataRevision:source}});
          const budgetBrowserCacheTtlMs=600000;
          const budgetPayloadSupportsNearbyRegions=()=>true, budgetPayloadUsesCurrentCandidateSchema=()=>true;
          const budgetPayloadUsesCurrentLocationScoreFormula=()=>true, budgetPayloadUsesCurrentSignalFormula=()=>true;
          const candidateHasVerifiedSelectedArea=()=>true, candidateWithinBudgetRange=()=>true;
          const budgetCandidateReportReady=r=>r.reportPeerState==='ready';
          const row={reportPeerState:'ready',budgetReportPrepared:true,priceDataCollection:{sourceRevision:source}};
          const data={budgetVersion:version,reportRevision:source,candidates:[row],mapCandidates:[row],allCandidates:[row]};
          const read=()=>readBudgetBrowserCache('k',new AbortController().signal);
          (async()=>{
            writeBudgetBrowserCache('k',data);
            assert.equal(await read(), null);
            data.budgetReportsPrepared=true;
            Object.assign(row,{marketInsightState:'loading',leaderContextState:'loading',
              leaderComparisonPending:true,budgetTrendExpanded:true});
            writeBudgetBrowserCache('k',data);
            assert.equal(row.marketInsightState,'loading','persisting must not interrupt the active request');
            data.allCandidates[0].reportPeerState='error';
            const copy=await read();
            assert.equal(copy.mapCandidates, undefined);
            assert.equal(copy.allCandidates[0].reportPeerState,'ready');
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

    def test_only_visible_reports_are_required_and_subsequent_pages_dont_repeat(self):
        self.run_js(["budgetRowsForAnalysis","initializeBudgetPages","budgetResultsReady",
                     "prepareBudgetCardsForReveal","pendingBudgetRows","revealBudgetCandidatesTogether"], """
          const assert=require('node:assert/strict');
          const CANDIDATE_PAGE_SIZE=10, candidateViewMode='list', budgetLoadingTimer=null;
          const candidateHasVerifiedSelectedArea=()=>true, candidateWithinBudgetRange=()=>true;
          const shortlistCandidateRows=rows=>rows.slice().reverse();
          const budgetCandidateReportReady=r=>r.reportPeerState==='ready';
          const data={allMatches:true,candidates:Array.from({length:24},(_,i)=>({i}))};
          const calls=[], budgetSearchController=new AbortController();
          const ensureZippickReportPeers=async row=>{calls.push(row.i);row.reportPeerState='ready'};
          const ensureZippickDevelopmentInsight=async()=>{},refreshZippickReconstruction=async()=>{};
          const refreshCollectedPriceScore=async()=>{},enrichOptionalBudgetLinks=async()=>{},enrichNewsCatalysts=async()=>{};
          const updateBudgetEnrichmentProgress=()=>{},renderBudgetCandidates=()=>{};
          (async()=>{
            initializeBudgetPages(data);
            const ordered=shortlistCandidateRows(data.candidates);
            await revealBudgetCandidatesTogether(data,budgetSearchController);
            assert.deepEqual(calls.slice().sort((a,b)=>b-a),[23,22,21,20,19,18,17,16,15,14]);
            assert.equal(budgetResultsReady(data),true);
            for(const end of [20,24]){
              const pending=pendingBudgetRows(ordered.slice(0,end));
              assert.equal(pending.length,end-calls.length);
              await prepareBudgetCardsForReveal(data,budgetSearchController,pending);
              assert.equal(calls.length,end);
              assert.equal(new Set(calls).size,end);
            }
            ordered[0].reportPeerState='error';
            assert.equal(budgetResultsReady(data),false);
          })().catch(e=>{console.error(e);process.exitCode=1});
        """)

    def test_cards_open_after_reports_without_requesting_charts(self):
        self.run_js(["budgetRowsForAnalysis", "budgetResultsReady", "prepareBudgetCardsForReveal", "revealBudgetCandidatesTogether"], """
          const assert=require('node:assert/strict');
          let budgetSearchController=new AbortController();
          const budgetLoadingTimer=null;
          const updates=[], rendered=[], requests=[], scores=[];
          const updateBudgetEnrichmentProgress=(...args)=>updates.push(args);
          const renderBudgetCandidates=data=>rendered.push(data);
          const candidateHasVerifiedSelectedArea=row=>!row.wrongArea;
          const candidateWithinBudgetRange=row=>!row.outside;
          const budgetCandidateReportReady=row=>row.reportPeerState==='ready';
          const ensureZippickReportPeers=row=>new Promise(resolve=>{
            requests.push(()=>{row.reportPeerState=row.failed?'error':'ready';row.priceDataCollection={sourceRevision:'source'};resolve();});
          });
          const refreshCollectedPriceScore=async row=>{scores.push(row);row.collectedPriceScoreKey='verified';};
          const loadCandidateTrendInsight=()=>assert.fail('list must not request chart data');
          const leaderContextCache=new Map(), leaderContextKey=row=>row.name;
          const candidateTitleText=()=>'후보';
          const zippickReconstructionModel=row=>row.reconstructionConditions;
          const ensureZippickDevelopmentInsight=async()=>{}, refreshZippickReconstruction=async row=>{
            if (row.reconstructionConditions) throw new Error('repeated terminal building check');
          };
          const enrichOptionalBudgetLinks=async()=>{}, enrichNewsCatalysts=async()=>{};
          (async()=>{
            const a={}, b={}, c={}, outside={outside:true};
            const data={allCandidates:[a,b,outside],candidates:[a],policyExcludedCandidates:[a,c]};
            const revealing=revealBudgetCandidatesTogether(data,budgetSearchController);
            assert.equal(requests.length,2);
            requests[0](); await new Promise(setImmediate);
            assert.equal(requests.length,3);
            assert.equal(rendered.length,0);
            requests[1](); requests[2](); await new Promise(setImmediate);
            assert.equal(await revealing,true, 'list opens without any chart request');
            assert.deepEqual(rendered,[data]);
            assert.deepEqual([a,b,c].map(row=>row.reportPeerState),['ready','ready','ready']);
            assert.equal([a,b,c].every(row=>row.marketInsightState===undefined),true);
            assert.equal(outside.marketInsightState,undefined);
            assert.deepEqual(scores,[a,b,c]);
            assert.equal(updates.at(-2)[2].processedCount,3);
            assert.deepEqual(updates.at(-1),['final_rank',true]);

            const known={reconstructionConditions:{status:'identity_unverified'}};
            const done=revealBudgetCandidatesTogether({candidates:[known]},budgetSearchController);
            requests.at(-1)();
            known.priceDataCollection.sourceStatus='primary';
            assert.equal(await done,true);
            rendered.pop();

            for (const state of ['loading','error','idle','missing','ready']) {
              a.marketInsightState=state;
              assert.equal(budgetResultsReady(data),true,'chart state must not block a verified list');
            }
            assert.equal(rendered.length,1);

            for (const bad of [{failed:true}, {reportScope:'renewal_only'}, {futureTransformation:{status:'error'}}]) {
              const controller=budgetSearchController=new AbortController();
              const failure=revealBudgetCandidatesTogether({candidates:[bad]},controller);
              requests.at(-1)();
              await assert.rejects(failure,error=>error.error.includes('리포트를 불러오지 못했어요'));
              assert.equal(rendered.length,1);
            }

            const controller=budgetSearchController=new AbortController();
            const cancelled=revealBudgetCandidatesTogether({candidates:[{}]},controller);
            controller.abort();
            await assert.rejects(cancelled,{name:'AbortError'});
            requests.at(-1)(); await new Promise(setImmediate);
            assert.equal(rendered.length,1);
          })().catch(e=>{console.error(e);process.exitCode=1});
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

    def test_results_renderer_rejects_unfinished_and_failed_payloads(self):
        self.run_js(["budgetRowsForAnalysis", "budgetResultsReady", "renderBudgetCandidates"], """
          const assert=require('node:assert/strict');
          const candidateHasVerifiedSelectedArea=()=>true, candidateWithinBudgetRange=()=>true;
          const budgetCandidateReportReady=row=>row.reportPeerState==='ready';
          const document={get body(){assert.fail('cannot render incomplete results');}};
          for (const data of [
            {enrichmentPending:true,verifiedResultReady:true,candidates:[{}]},
            {candidateScoreDataReady:false,enrichmentStage:'score_error'},
            {candidateScoreDataReady:true,candidates:[{}]},
            {budgetReportsPrepared:true,candidates:[{budgetReportPrepared:true,reportPeerState:'error'}]},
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
        for name in ("candidateReadonlyScoreBadgeHtml", "candidateReadonlyFlowScoreBadgeHtml"):
            body = re.search(r"function " + name + r"\(item\) \{.*?\n    \}", html, re.S).group()
            self.assertIn("<span", body)
            self.assertNotIn("<button", body)
            self.assertNotIn("-open", body)

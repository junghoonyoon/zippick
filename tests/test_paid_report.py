"""Report price, finance and comparison contracts, independent of copy styling."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pipeline'))
import policy_evaluator
import momentum_signals


class PaidReportTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node required')
    def test_report_distinguishes_a_measured_zero_from_a_missing_signal(self):
        html = (ROOT / '앱화면/real-estate-search.html').read_text()
        matrix = re.search(r'    const ZIPPICK_MATRIX = \[.*?\n    \];', html, re.S).group()
        names = ['zpNum', 'zippickMatrixVerdict', 'zippickPartialVerdict', 'zippickReconstructionModel',
                 'zippickReportFloorAreaRatioText', 'zippickCurrentFarDisplay', 'zippickDevelopmentVerdictCopy', 'zippickOwnDevelopmentCopy', 'zippickSynthesisSummary', 'zippickMonthlyDeals', 'zippickLiquidityStat', 'zippickLifestylePlanRating', 'zippickLifestyleChangeRatingData', 'zippickFutureSourceIsOfficial', 'zippickCommonProperty', 'zippickCommonPurchaseVerdict', 'zippickPriceGapWording',
                 'zippickBandPriceEvidence', 'zippickPriceComparisonStars', 'zippickLatestTradeDetails', 'zippickTradeAreaScope',
                 'zippickAreaContains', 'zippickBuyBandTradeMatchesArea', 'zippickBuyBandTier',
                 'zippickValuationMatchesTrade', 'candidateSignalDataUnavailable', 'candidateSignalNumber',
                 'candidateFlowScoreBadgeHtml',
                 'candidateLocationScoreNumber', 'candidateLocationScoreBadgeHtml',
                 'candidateMapMarkerScoreText',
                 'signalBadgesHtml', 'candidateZippickReportHtml', 'zippickMarketDetailNote', 'zippickPurchaseGrade', 'zippickWeightedPurchaseVerdict', 'zippickTradeDeclineContinued',
                 'zippickPurchaseInsightHeadline', 'zippickActiveRenewalStage', 'zippickOlderHomeHeadline', 'zippickRenewalDirectionRatings',
                 'zippickLifestyleChangeRatingView', 'zippickSectionRatingData']
        functions = '\n'.join(re.search(
            r'    function ' + name + r'\([^\n]*\) \{.*?\n    \}', html, re.S,
        ).group() for name in names)
        stubs = ['zippickCommonPropertyHtml', 'zippickLocationBarsHtml', 'zippickSignalBarsHtml', 'zippickReportMapHtml',
                 'zippickPriceDetailHtml', 'zippickCommuteHtml', 'zippickLiquidityHtml',
                 'zippickLifestyleChangeHtml', 'zippickFundingHtml', 'zippickDevelopmentHtml',
                 'zippickAlternativesHtml', 'zippickBreakevenHtml', 'zippickSignalLabel',
                 'zippickEvidenceHtml', 'zippickDevelopmentWithPlanningHtml', 'zippickReportAreaChoices',
                 'zippickViewingChecklistHtml']
        functions += '\n' + '\n'.join(re.findall(r'^    const ZP_LIQ_\w+ = .*?;', html, re.M))
        script = matrix + functions + '\n' + '\n'.join(
            f'function {name}() {{ return ""; }}' for name in stubs
        ) + r'''
const assert = require('node:assert/strict');
const esc = String;
const candidateDisplayName = item => item.name;
const candidateShouldWaitForScores = () => false;
const zippickGuardVerdict = (_item, verdict) => verdict;
const zippickNumberSteps = html => html;
const zippickReconstructionPurchaseEvidence = () => null;
const zippickReportFinance = () => ({});
const zippickDecisionHtml = (_item, verdict) => {
  const trade = verdict.purchaseAssessment.breakdown.find(row => row.label === '거래 여건');
  return `verdict:${verdict.tone} trade:${trade.points}`;
};
const signalTierLabel = () => '신호 적음';
const base = {name:'테스트',locationScore:{score:78}};
const zero = {...base,signals:{status:'ok',score:0}};
// Market evidence changes the section rating only. Both reports have a total of 78.
assert.match(candidateZippickReportHtml(zero),/verdict:yes trade:0/);
assert.match(signalBadgesHtml(zero),/최근 시장 신호 0점/);
assert.match(signalBadgesHtml({...base,signals:{status:'insufficient',score:''}}),/표본 부족/);
assert.match(candidateFlowScoreBadgeHtml(zero),/최근 시장 신호 0점/);
for (const score of [null,undefined,'',0,90]) {
  assert.match(candidateFlowScoreBadgeHtml({...base,signals:{status:'insufficient',score}}),/측정 불가/);
}
for (const badge of [candidateLocationScoreBadgeHtml, candidateMapMarkerScoreText]) {
  for (const score of [null,undefined,'']) assert.equal(badge({...base,locationScore:{score}}),'');
  assert.match(badge({...base,locationScore:{score:0}}),/0점/);
}
assert.match(candidateZippickReportHtml({...base,signals:{status:'insufficient',score:null}}),/verdict:yes trade:null/);
const detail = signals => candidateZippickReportHtml({...base,signals}).split('data-zpr-target="거래 여건"')[1].split('</section>')[0];
assert.match(detail({status:'insufficient',recentDealCount:2,priorDealCount:2}),/최근 6개월 거래는 2건, 그전 6개월은 2건/);
assert.doesNotMatch(detail({status:'insufficient',recentDealCount:0,priorDealCount:0}),/0건|하락기 거래만|상세 자료를 아직/);
assert.match(detail({status:'error'}),/불러오지 못했어요.*다시 열어/);
assert.match(detail({status:'pending'}),/loading-spinner.*집계하고/);
assert.match(detail({status:'stale'}),/마지막 거래가 오래/);
assert.match(detail(zero.signals),/세부 점수를 불러오지 못했어요/);
assert.match(zippickMarketDetailNote({signals:{status:'insufficient'}},{market:null,liquidity:5}),/하락기 거래만 반영/);
'''
        result = subprocess.run(['node'], input=script, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which('node'), 'Node required')
    def test_report_keeps_a_cautious_verdict_when_only_market_score_is_missing(self):
        html = (ROOT / '앱화면/real-estate-search.html').read_text()
        matrix = re.search(r'    function zippickMatrixVerdict\([^\n]*\) \{.*?\n    \}', html, re.S)
        partial = re.search(r'    function zippickPartialVerdict\([^\n]*\) \{.*?\n    \}', html, re.S)
        self.assertIsNotNone(matrix)
        self.assertIsNotNone(partial)
        script = matrix.group() + partial.group() + r'''
const assert = require('node:assert/strict');
const latest = new Date().toISOString().slice(0, 10);
const incompleteMarket = zippickPartialVerdict({
  locationScore:{score:78}, signals:{score:null}, priceIdentityVerified:true,
  latestDealPriceEok:20.6, latestDealDate:latest, transactionCount:2,
}, zippickMatrixVerdict(78, null));
assert.equal(incompleteMarket.tone, 'conditional');
assert.equal(incompleteMarket.partial, true);
const noVerifiedTrade = zippickPartialVerdict({
  locationScore:{score:78}, signals:{score:null}, priceIdentityVerified:false,
  latestDealPriceEok:20.6, latestDealDate:latest,
}, zippickMatrixVerdict(78, null));
assert.equal(noVerifiedTrade.tone, 'missing');
'''
        result = subprocess.run(['node'], input=script, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which('node'), 'Node required')
    def test_report_peer_lookup_finishes_loading(self):
        html = (ROOT / '앱화면/real-estate-search.html').read_text()
        lookup = re.search(
            r'    async function ensureZippickReportPeers\([^\n]*\) \{.*?\n    \}',
            html, re.S,
        )
        self.assertIsNotNone(lookup)
        self.assertIn('await ensureZippickReportPeers(report)', html)
        self.assertNotIn('현재 검색 결과 밖의 단지도 확인하고 있어요.', html)
        helper = re.search(r'    function zippickRefreshReportLocation\([^\n]*\) \{.*?\n    \}', html, re.S)
        area_helpers = '\n'.join(re.search(r'    function '+name+r'\([^\n]*\) \{.*?\n    \}', html, re.S).group()
                                 for name in ['zpNum', 'zippickTradeAreaScope', 'zippickAreaContains', 'zippickLatestTradeDetails',
                                              'zippickValuationMatchesTrade', 'zippickReportAreaKey', 'zippickReconstructionModel', 'syncCandidateMarketFacts'])
        script = area_helpers + helper.group() + lookup.group() + r'''
const assert = require('node:assert/strict');
let fetchAptReport = async () => ({report:{peers:[{apartmentId:'peer-1'}]}});
(async () => {
  const item = {name:'테스트 단지', region:'성남수정구', peers:[], reportPeerState:'pending'};
  const states = [];
  await ensureZippickReportPeers(item, () => states.push(item.reportPeerState));
  assert.deepEqual(states, ['loading', 'ready']);
  assert.equal(item.peers[0].apartmentId, 'peer-1');
  fetchAptReport = async () => { throw new Error('network error'); };
  const failed = {name:'다른 단지', region:'성남수정구', peers:[], reportPeerState:'pending'};
  await ensureZippickReportPeers(failed);
  assert.equal(failed.reportPeerState, 'error');
})().catch(error => { console.error(error); process.exit(1); });
'''
        result = subprocess.run(['node'], input=script, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_repayment_separates_interest_from_principal(self):
        result = policy_evaluator.report_loan_repayment(1, 12, 1)
        self.assertAlmostEqual(result['monthlyPaymentManwon'], 888.49, places=2)
        self.assertAlmostEqual(result['first3YearsInterestEok'], 0.0662, places=4)
        zero = policy_evaluator.report_loan_repayment(1, 0, 1)
        self.assertEqual(zero['first3YearsInterestEok'], 0)
        self.assertEqual(zero['monthlyPaymentManwon'], 833.33)
        self.assertIsNone(policy_evaluator.report_loan_repayment(1, None, 30))

    def test_each_price_scenario_keeps_its_own_cash_and_repayment(self):
        profile = policy_evaluator.user_profile(home_ownership='no_home', cash_eok=21,
            annual_income=13000, mortgage_rate=4.3, loan_term_years=30, purchase_cost_rate=4)
        result = policy_evaluator.evaluate_candidate({'region':'서울특별시 성동구',
            'latestDealPriceEok':24, 'recent3AdjustedAveragePriceEok':24.21,
            'recent3AdjustedTradeCount':4}, profile=profile)
        latest, average = result['cashScenarios']
        self.assertEqual(latest['priceEok'], 24)
        self.assertEqual(average['priceEok'], 24.21)
        self.assertGreater(latest['cashGapEok'], average['cashGapEok'])
        self.assertLess(average['cashGapEok'], 0)
        self.assertEqual(average['repayment']['ratePercent'], 4.3)
        self.assertEqual(result['reportProfile']['cashEok'], 21)

    def test_signal_basis_excludes_current_month_even_when_data_is_missing(self):
        result = momentum_signals.raw_signals('표본없음', transactions=[])
        basis = result['comparisonBasis']
        self.assertEqual(basis['recent3End'], momentum_signals._months_ago(1))
        self.assertEqual(basis['recent3Start'], momentum_signals._months_ago(3))
        self.assertEqual(basis['prior3End'], momentum_signals._months_ago(4))
        self.assertEqual(basis['prior6Start'], momentum_signals._months_ago(12))

    @unittest.skipUnless(shutil.which('node'), 'Node required')
    def test_report_uses_matching_price_scenario_and_handles_missing_data(self):
        html = (ROOT / '앱화면/real-estate-search.html').read_text()
        names = ['marketPeriod', 'shiftMarketPeriod', 'tradeWindowLabel', 'zpNum', 'zippickPriceCheckBasis', 'zippickReportFinance', 'zippickReconstructionModel',
                 'zippickReportFloorAreaRatioText', 'zippickCurrentFarDisplay', 'zippickDevelopmentVerdictCopy', 'zippickOwnDevelopmentCopy', 'zippickSynthesisSummary', 'zippickMonthlyDeals', 'zippickLiquidityStat', 'zippickLifestylePlanRating', 'zippickLifestyleChangeRatingData', 'zippickFutureSourceIsOfficial', 'zippickCommonProperty', 'zippickCommonPurchaseVerdict', 'zippickPriceGapWording', 'zippickBandPriceEvidence',
                 'zippickTradeAreaScope', 'zippickAreaContains', 'zippickLatestTradeDetails',
                 'zippickBuyBandTradeMatchesArea', 'zippickBuyBandTier', 'zippickValuationMatchesTrade',
                 'candidateLocationScoreNumber', 'zippickPurchaseDataNote', 'zippickDecisionHtml', 'zippickDecisionEvidence', 'zippickCommonDecisionHtml', 'zippickReportPeers',
                 'candidateSignalDataUnavailable', 'candidateSignalNumber',
                 'zippickPriceComparisonStars', 'zippickSectionRatingData', 'zippickSectionRatingHtml', 'zippickDevelopmentSummaryRatingHtml', 'zippickOverallRatingHtml',
                 'zippickPurchaseInsightHeadline', 'zippickActiveRenewalStage', 'zippickPurchaseGrade', 'zippickWeightedPurchaseVerdict', 'zippickTradeDeclineContinued',
                 'zippickReconstructionVerdictCopy', 'zippickReconstructionFeasibility', 'zippickRenewalDirectionHeadline',
                 'zippickOlderHomeHeadline', 'zippickRenewalDirectionRatings', 'currentPriceLabel', 'purchaseComponents',
                 'zippickLifestyleChangeRatingView', 'zippickDecisionScoresHtml']
        functions = '\n'.join(re.search(r'    function '+name+r'\([^\n]*\) \{.*?\n    \}', html, re.S).group() for name in names)
        functions += '\n' + '\n'.join(re.findall(r'^    const ZP_LIQ_\w+ = .*?;', html, re.M))
        script = functions + r'''
const assert = require('node:assert/strict');
const esc=String, zippickHasVerifiedMixedCorridor=()=>false, zippickBuyBandHtml=()=>'';
const zippickReconstructionPurchaseEvidence=()=>null;
const zippickReconstructionConclusion=()=>null;
const zippickDevelopmentRatingView=value=>value.stageRating || {state:'missing',points:null};
const zippickOwnDevelopmentModel=()=>null;
const transactionMoney=value=>`${value}억`;
const metric=(key,reason='확인됨')=>({key,score:80,status:'ok',reason});
const item={apartmentId:'a',name:'A',region:'성동구',areaLabel:'84㎡',households:2231,
 locationScore:{score:78,parts:[{key:'demand',details:[metric('station','가까운역 2호선 · 직선 350m'),metric('education','초등학교 · 325m 거리')]},
  {key:'product',details:[metric('households'),metric('age')]}]},
 signals:{recentDealCount:10,priorDealCount:12},
 priceComparison:{status:'ready',method:'usual_gap',shiftPp:5,averagePriceEok:24.21,
  periodMonths:6,throughMonth:'2026-10',transactionCount:10,peers:[{tier:0},{tier:0}]},
 statsThrough:new Date().toISOString().slice(0,10),recent3AdjustedTradeCount:4,
 recent3AdjustedAveragePriceEok:24.21,latestDealPriceEok:24,
 policyImpact:{cashGapEok:0.04,requiredCashEok:20.96,reportProfile:{cashEok:21},
  cashScenarios:[{priceEok:24,requiredCashEok:20.96,cashGapEok:0.04},
   {priceEok:24.21,requiredCashEok:21.18,cashGapEok:-0.18}]}};
const finance=zippickReportFinance(item);
assert.equal(finance.scenario.priceEok,24.21);
assert.equal(finance.required,21.18);assert.equal(finance.gap,-0.18);
const stale={...item,statsThrough:'2000-01-01'};
assert.equal(zippickPriceCheckBasis(stale).price,24);
assert.equal(zippickReportFinance(stale).required,20.96);
assert.equal(zippickReportFinance(stale).gap,0.04);
const missing=zippickReportFinance({...item,policyImpact:{}});
assert.equal(missing.scenarios.length,0);assert.equal(missing.scenario,undefined);
assert(Number.isNaN(missing.required));assert(Number.isNaN(missing.gap));
const evaluate=value=>zippickWeightedPurchaseVerdict(value,zippickCommonPurchaseVerdict(value,new Date(2026,10,9)));
const render=value=>zippickDecisionHtml(value,evaluate(value));
const decision=render(item);
assert.match(decision,/zpr-verdict-tag-score">\d+점<\/span>/);
assert.doesNotMatch(decision,/class="zpr-head-reasons"/);
assert.equal((decision.match(/class="zpr-rating-comment"/g)||[]).length,5);
const renewalSummary='재건축과 리모델링 모두 지금보다 넓게 짓기는 어려운 편이에요.';
const falling={...item,signals:{recentDealCount:4,priorDealCount:9}};
const fallingVerdict=evaluate(falling);
assert.doesNotMatch(fallingVerdict.insightHeadline,/9건|4건|거래가.*줄어/);
const fallingHtml=render(falling);
assert.match(fallingHtml,/최근 6개월 거래가 직전 6개월 9건에서 4건으로 줄었어요/);
assert.equal((fallingHtml.match(/9건에서 4건으로/g)||[]).length,1);
const withProject=zippickDecisionHtml(falling,{...fallingVerdict,purchaseAssessment:{
  ...fallingVerdict.purchaseAssessment,projectReason:{label:'재건축 진행',copy:'정비구역이 지정됐어요.'}}});
assert.match(withProject,/정비구역이 지정됐어요/);
assert.equal((withProject.match(/9건에서 4건으로/g)||[]).length,1);
const withRenewal=zippickDecisionHtml(item,{...evaluate(item),propertyRenewalSummary:renewalSummary});
assert.ok(withRenewal.includes(renewalSummary));
assert.ok(decision.indexOf('zpr-verdict-tag') < decision.indexOf('zpr-head-ratings'));
const singleTrade = zippickDecisionHtml(item,{...evaluate(item),priceSource:'single_trade'});
assert.match(singleTrade,/최근 거래 1건만으로 가격을 비교했어요/);
const strongVerdict={...evaluate(item), price:'low', priceRatingCapped:true, priceDisagreement:false,
  tradeDrop:false, scores:{...evaluate(item).scores,price:4,property:5}};
const singleInput={...strongVerdict,priceSource:'single_trade',scores:{...strongVerdict.scores,priceReference:true},
  referencePriceSummary:'가격은 주변 비슷한 단지 평균보다 많이 낮아요. 최근 거래가 적어 참고로만 봐 주세요'};
const weightedSingle=zippickWeightedPurchaseVerdict(item,singleInput);
assert.match(weightedSingle.insightHeadline,/^거주 여건은 좋아요[.] 가격은 주변 비슷한 단지 평균보다 많이 낮아요[.]$/);
assert.match(zippickPurchaseDataNote(item,weightedSingle).detail,/최근 거래 1건/);
assert.equal(weightedSingle.stars,4);
assert.ok(weightedSingle.purchaseAssessment.score >= 75);
const singleReport=zippickDecisionHtml(item,weightedSingle);
assert.equal(singleReport.match(/<h3 class="zpr-overall-opinion">([^<]+)<\/h3>/)[1],weightedSingle.insightHeadline);
const pairedPriceReport=zippickDecisionHtml(item,{...weightedSingle,
  insightHeadline:'입지가 좋은 오래된 단지이고, 재건축과 리모델링 여건은 둘 다 보통이에요. 구로구 내 비슷한 단지와 비교한 평균 거래 가격은 평소보다 싼 편이고, 최근 거래는 같은 단지의 비슷한 집과 비교해 적정한 가격이었어요.'});
assert.equal(pairedPriceReport.match(/<h3 class="zpr-overall-opinion">([^<]+)<\/h3>/)[1],
  '입지가 좋은 오래된 단지이고, 재건축과 리모델링 여건은 둘 다 보통이에요. 구로구 내 비슷한 단지 대비 평균가는 평소보다 싼 편이고, 최근 거래는 단지 시세에 비춰 적정한 가격이었어요.');
const scoreGroup=singleReport.match(/<div class="zpr-verdict-score-group"[^>]*>([\s\S]*?)<\/div>/)[1];
assert.match(scoreGroup,/class="zpr-verdict-tag [^"]*"[^>]*>[\s\S]*?zpr-verdict-tag-score[\s\S]*?data-location-score-open[^>]*>종합점수 계산 근거<\/button>/);
assert.match(singleReport,/<\/h3>\s*<\/div>\s*<p class="zpr-sub zpr-head-score-components"[^>]*>[\s\S]*?<p class="zpr-head-price-evidence">/);
assert.doesNotMatch(singleReport,/class="zp-current-price"|입력한 자기자금이 예상 필요 금액보다 적어요/);
assert.match(singleReport,/data-location-score-open[^>]*>종합점수 계산 근거<\/button>/);
assert.match(singleReport,/<ul class="zpr-head-ratings" aria-label="매수판정 항목별 별점">/);
assert.doesNotMatch(singleReport,/각각 5점 만점/);
assert.equal((singleReport.match(/class="zpr-verdict-tag-score"/g)||[]).length,1);
assert.equal((singleReport.match(/최근 거래 1건만으로/g)||[]).length,1);
const capped=zippickWeightedPurchaseVerdict(item,{...strongVerdict,priceSource:'usual_gap'});
assert.match(capped.insightHeadline,/^거주 여건은 좋아요[.]/);
assert.doesNotMatch(capped.insightHeadline,/자료가 제한적/);
assert.match(capped.purchaseAssessment.reason,/78점.*좋음/);
assert.match(zippickDecisionHtml(item,capped),/<p class="zpr-head-price-evidence">가격을 비교할 자료가 적어요/);
assert.match(zippickDecisionHtml(item,{...capped,limitedPrice:true,priceRatingCapped:false}),/가격을 비교할 자료가 적어요/);
assert.doesNotMatch(zippickDecisionHtml(item,{...capped,limitedPrice:false,priceRatingCapped:false}),/가격을 비교할 자료가 적어요/);
const sameComplex=zippickWeightedPurchaseVerdict(item,{...strongVerdict,priceSource:'same_complex',
  bandEvidence:{ready:true,position:'low'},scores:{...strongVerdict.scores,price:null}});
assert.match(sameComplex.insightHeadline,/거주 여건은 좋아요.*최근 거래는.*저렴했어요/);
assert.doesNotMatch(sameComplex.insightHeadline,/거래가 부족/);
assert.match(zippickDecisionHtml(item,sameComplex),/<p class="zpr-head-price-evidence">주변 거래가 부족해 같은 단지 안에서만 가격을 비교했어요/);

const ratings=decision.match(/<ul class="zpr-head-ratings"[^>]*>([\s\S]*?)<\/ul>/)[1];
const panels=[...ratings.matchAll(/<li(?: class="zpr-development-rating-row")?><div class="zpr-rating-heading"><span>([^<]+)<\/span><span class="zpr-rating-meta">([\s\S]*?)<\/span><\/div><button [^>]*data-zpr-jump="[^"]+"[^>]*>자세히 보기<\/button><p class="zpr-rating-comment">[^<]+<\/p><\/li>/g)];
assert.deepEqual(panels.map(match=>match[1]),['가격 매력도','실거주 여건','거래 여건','주변 생활권 변화','단지 변화']);
const scoreRows=evaluate(item).purchaseAssessment.breakdown;
const commentCopies=html=>[...html.matchAll(/<p class="zpr-rating-comment">([^<]*)<\/p>/g)].map(m=>m[1]);
const evidence=commentCopies(decision);
assert.equal(evidence.length,5);
assert.equal(new Set(evidence).size,5);
const common=evaluate(item);
const conclusion=(metrics,liquidity,grade,market=null,signals={},living='좋음')=>{
  const breakdown=common.purchaseAssessment.breakdown.map(row=>row.label==='거래 여건'?{...row,grade}:
    row.label==='거주 여건'?{...row,grade:living}:row);
  return zippickDecisionEvidence({...item,signals},{...common,property:{metrics},
    purchaseAssessment:{...common.purchaseAssessment,market,liquidity,breakdown}}, {state:'missing'});
};
const near=[metric('station','아현역 2호선 · 직선 298m'),metric('education','서울아현초등학교 · 211m 거리')];
const strong=conclusion(near,5,'좋음');
assert.match(strong['거주 여건'],/지하철역과 초등학교가 모두 가까워 출퇴근과 통학에 유리해요/);
assert.match(strong['거래 여건'],/하락기에도 거래가 이어져 거래 여건은 좋아요/);
assert.match(conclusion(near,3.5,'보통')['거래 여건'],/하락기.*줄어 거래 여건은 보통이에요/);
assert.match(conclusion(near,1.5,'아쉬움')['거래 여건'],/하락기.*줄어 거래 여건은 아쉬워요/);
assert.match(conclusion(near,null,'')['거래 여건'],/판단하기 어려워요/);
assert.match(conclusion(near,null,'',null,{status:'error'})['거래 여건'],/불러오지 못했어요/);
assert.match(conclusion(near,1.5,'보통',4,{priorDealCount:7,recentDealCount:12})['거래 여건'],/늘었어요.*거래 여건은 보통이에요/);
const farSchool=[near[0],metric('education','초등학교 · 1,230m 거리')];
assert.match(conclusion(farSchool,5,'좋음',null,{},'보통')['거주 여건'],/지하철역은 가깝지만 초등학교가 멀어/);
assert.match(conclusion(farSchool,5,'좋음')['거주 여건'],/초등학교가 멀지만.*실거주 여건은 좋아요/);
assert.match(conclusion([{...near[0],score:30,reason:'지하철역 · 직선 1,290m'},near[1]],5,'좋음',null,{},'아쉬움')['거주 여건'],/초등학교는 가깝지만 지하철역이 멀어/);
const older={...common,property:{metrics:[...near,{...metric('age'),score:25}]},purchaseAssessment:{...common.purchaseAssessment,
  breakdown:common.purchaseAssessment.breakdown.map(row=>row.label==='거주 여건'?{...row,grade:'아쉬움'}:row)}};
assert.match(zippickDecisionEvidence({...item,buildingAge:33},older,{})['거주 여건'],/가깝지만 건물이 오래돼 실거주 여건은 아쉬워요/);
assert.doesNotMatch(zippickDecisionEvidence(item,older,{})['거주 여건'],/건물이 오래/);
assert.doesNotMatch(conclusion([near[0],metric('education','초등학교 · 배정권역')],5,'좋음')['거주 여건'],/초등학교가.*가까/);
for (const [position,word] of [['low','저렴한'],['similar','적정한'],['high','비싼']]) {
  const copy=zippickDecisionEvidence(item,{...common,price:position,priceSource:'usual_gap',scores:{price:3}}, {state:'missing'});
  assert.ok(copy['가격'].includes(word),copy['가격']);
}
for (const [grade,expectation] of [['좋음',/나아질 가능성/],['보통',/보통 수준/],['아쉬움',/달라지기 어려워요/]]) {
  const breakdown=common.purchaseAssessment.breakdown.map(row=>row.label==='주변 생활권 변화'?{...row,grade}:row);
  const copy=zippickDecisionEvidence(item,{...common,purchaseAssessment:{...common.purchaseAssessment,breakdown}}, {state:'scored'});
  assert.match(copy['주변 생활권 변화'],expectation);
}
for(const text of evidence) assert.ok(!evaluate(item).insightHeadline.includes(text),text);
for (const [state, headline, expected] of [
  ['confirmed','재건축 추진위원회 승인을 받았어요',/초기 단계라 사업 계획/],
  ['unknown','재건축의 현재 공식 추진 단계는 확인되지 않았어요',/전체 절차 중 어디까지/],
  ['stale','재건축 단계 점수를 다시 불러와야 해요',/리포트를 닫고 다시 열어/],
]) {
  const input={...evaluate(item),ownDevelopmentCopy:{state,tier:'early',headline,sectionHeading:headline},
    propertyRenewalSummary:headline};
  const before=JSON.stringify(input);
  const lines=commentCopies(zippickCommonDecisionHtml(item,input));
  assert.equal(lines.length,5);
  assert.match(lines[4],expected);
  assert.ok(!lines[4].includes(headline));
  assert.equal(JSON.stringify(input),before);
}
const saved=JSON.stringify(evaluate(item));
for(const [overrides,price] of [
  [{reportPeerState:'error'},/불러오지 못했어요/],
  [{latestTradeStatus:'no_selected_area_trade'},/다른 평형/],
]) {
  const input={...item,...overrides};
  const copy=zippickDecisionEvidence(input,evaluate(item),{});
  assert.match(copy['가격'],price);
}
assert.equal(JSON.stringify(evaluate(item)),saved);
for (const [index, panel] of panels.slice(0, scoreRows.length).entries()) {
  const row=scoreRows[index];
  if (row.points === null) assert.match(panel[2],row.label === '주변 생활권 변화' ? /평가 자료 부족/ : /별점 보류/);
  else {
    assert.ok(panel[2].includes(`${panel[1]} 별점 ${(row.points / row.max * 5).toFixed(1)}/5`));
    assert.ok(panel[2].includes('zpr-section-stars'));
    assert.ok(panel[2].includes(`<span class="zpr-head-rating-grade" data-grade="${row.grade}">${row.grade}</span>`));
  }
}
assert.match(panels[4][2],/평가 자료 부족/);
assert.doesNotMatch(panels[4][2],/data-grade=|is-stage/);
for (const [projectType, points] of [['reconstruction', 3.5], ['remodeling', 2.5]]) {
  const stageLabel=projectType==='reconstruction'?'정비구역 지정':'조합설립인가';
  const stageRating={projectType,points,stageLabel,state:'ready',title:'단지 변화 · 추진 단계',ratio:points/5,stars:points.toFixed(1)};
  const staged={...item,stageRating};
  const detail=zippickSectionRatingHtml(staged,'단지 변화');
  assert.ok(render(staged).includes(`<li class="zpr-development-rating-row"><div class="zpr-rating-heading"><span>단지 변화</span><span class="zpr-rating-meta">${detail}<small class="zpr-head-rating-grade is-stage">${projectType==='reconstruction'?'재건축':'리모델링'} · ${stageLabel}</small></span></div><button type="button" class="zpr-detail-jump" data-zpr-jump="단지 변화"`));
  assert.match(detail,new RegExp(`${points}/5`));
  assert.equal(evaluate(staged).purchaseAssessment.score,evaluate(item).purchaseAssessment.score);
}
const statutoryAssessment={status:'under_review',preliminaryReview:{kind:'comparison',target:{basis:'legal_maximum'},
  verdict:{currentFar:230,targetFar:300,referencePoints:3}}};
const identity={apartmentId:'a',legalDong:'석관동',jibun:'407'};
const regulatoryComparison={version:'renewal-regulatory-v1',identity,statutoryAssessment,remodelingAssessment:{stars:2}};
const referenceItem={...item,reconstructionConditions:{version:'reconstruction-conditions-v1',identity,apartmentId:'a',status:'ready',
  aiReview:{regulatoryComparison}}};
const approved={...referenceItem,stageRating:{projectType:'reconstruction',points:2.5,stageLabel:'추진위원회 승인',
  state:'ready',title:'단지 변화 · 추진 단계',ratio:.5,stars:'2.5'}};
const combined=render(approved);
assert.match(combined,/2.5\/5<\/span>\s*<\/span><small[^>]*>재건축 · 추진위원회 승인<\/small>/);
assert.match(combined,/3.0\/5<\/span>\s*<\/span><small[^>]*>재건축 여력 참고 · 보통<\/small>/);
assert.match(combined,/현재 용적률이 비교 기준보다 낮고, 재건축으로 면적을 늘릴 여력은 보통이에요/);
const activeRemodel={...referenceItem,stageRating:{...approved.stageRating,projectType:'remodeling',stageLabel:'건축 심의',
  points:3.5,ratio:.7,stars:'3.5'}};
const remodelSummary=render(activeRemodel);
const remodelRow=zippickDevelopmentSummaryRatingHtml(activeRemodel);
assert.match(remodelRow,/aria-label="리모델링 여력 참고 2.0\/5"[\s\S]*?2.0\/5<\/span>\s*<\/span><small class="zpr-head-rating-grade" data-grade="낮음">리모델링 여력 · 낮음<span class="zpr-development-stage-note">건축심의 진행 중<\/span><\/small>/);
assert.doesNotMatch(remodelRow,/<strong>리모델링|3.5\/5|is-stage|리모델링 여력 참고 ·/);
assert.match(remodelRow,/<\/small><\/span><span class="zpr-development-rating-metric"><span[^>]*aria-label="재건축 여력 참고 3.0\/5"/);
for (const [sourceStage,stageLabel,expected] of [
  ['사업계획승인 접수','건축 심의','건축심의 완료'],
  ['건축심의 접수','도시계획 심의','건축심의 접수'],
  ['건축심의 예정','도시계획 심의','건축심의 예정']]) {
  const summary=zippickDevelopmentSummaryRatingHtml({...activeRemodel,stageRating:{
    ...activeRemodel.stageRating,stageLabel,sourceStage,usesCompletedHistory:true}});
  assert.ok(summary.includes(`class="zpr-development-stage-note">${expected}</span>`));
  assert.doesNotMatch(summary,/건축심의 진행 중/);
}
const otherStage=zippickDevelopmentSummaryRatingHtml({...activeRemodel,stageRating:{...activeRemodel.stageRating,stageLabel:'조합설립인가'}});
assert.match(otherStage,/리모델링 여력 · 낮음<span class="zpr-development-stage-note">조합설립인가<\/span><\/small>/);
assert.match(remodelSummary,/현재 용적률이 비교 기준보다 낮고, 재건축으로 면적을 늘릴 여력은 보통이에요[.]<\/p><p class="zpr-rating-comment">리모델링으로 집을 넓힐 여력은 작은 편이에요. 사업 승인 여부는 별개예요/);
assert.match(combined,/리모델링으로 집을 넓힐 여력은 작은 편이에요. 사업 승인 여부는 별개예요/);
assert.equal(evaluate(activeRemodel).purchaseAssessment.score,evaluate(referenceItem).purchaseAssessment.score);
const referenceRating=zippickDevelopmentSummaryRatingHtml(referenceItem);
assert.match(referenceRating,/재건축 여력 참고 3.0\/5/);
assert.match(referenceRating,/리모델링 여력 참고 2.0\/5/);
assert.doesNotMatch(referenceRating,/zpr-development-stage-note/);
assert.match(referenceRating,/재건축 여력 참고 · 보통<\/small>/);
assert.match(referenceRating,/리모델링 여력 · 낮음<\/small>/);
const referenceHtml=render(referenceItem);
const note="준공 10년 미만인 신축 아파트라 단지 변화 평가는 참고로만 봐 주세요.";
const year=new Date().getFullYear();
for (const [buildingAge, buildYear, status, show] of [
  [0,year,'',true],[1,year-1,'',true],[9,year-9,'',true],[10,year-10,'',false],
  [11,year-11,'',false],[0,0,'',false],[null,year,'',false],[0,year+1,'',false],
  [0,year,'입주예정',false],[1,year-1,'분양권',false],[1,year-1,'입주권',false],
]) {
  for (const sample of [item,referenceItem]) {
    const value={...sample,buildingAge,buildYear,status};
    const verdict=evaluate(value);
    const before=JSON.stringify(verdict);
    const html=zippickCommonDecisionHtml(value,verdict);
    assert.equal(html.split(note).length-1,show?1:0);
    assert.equal(JSON.stringify(verdict),before);
    if (show) {
      assert.ok(commentCopies(html)[4].startsWith(note));
      assert.equal(html.replace(note+' ',''),zippickCommonDecisionHtml({...value,buildingAge:10,buildYear:year-10},verdict));
    }
  }
}
assert.doesNotMatch(referenceHtml,/리모델링 여력은 낮아요|재건축으로 연면적을 늘릴 여력은 보통이에요/);
assert.ok(referenceHtml.includes(referenceRating));
assert.match(referenceHtml,/현재 용적률이 비교 기준보다 낮고, 재건축으로 면적을 늘릴 여력은 보통이에요/);
assert.doesNotMatch(referenceHtml,/확인된 정비사업 자료가 부족해요/);
assert.match(referenceHtml,/현재 용적률이 비교 기준보다 낮고, 재건축으로 면적을 늘릴 여력은 보통이에요[.]<\/p><p class="zpr-rating-comment">리모델링으로 집을 넓힐 여력은 작은 편이에요. 사업 승인 여부는 별개예요/);
assert.equal(evaluate(referenceItem).purchaseAssessment.score,evaluate(item).purchaseAssessment.score);
const withRegulatory=changes=>({...referenceItem,reconstructionConditions:{...referenceItem.reconstructionConditions,
  aiReview:{regulatoryComparison:{...regulatoryComparison,...changes}}}});
for (const changes of [{sourceState:'connection_error'}, {identity:{...identity,jibun:'408'}},
  {remodelingAssessment:{status:'under_age',stars:5}}, {remodelingAssessment:{stars:6}}]) {
  const html=zippickDevelopmentSummaryRatingHtml({...withRegulatory(changes),stageRating:activeRemodel.stageRating});
  assert.match(html,/리모델링 · 건축심의 진행 중/);
  assert.doesNotMatch(html,/zpr-development-stage-note/);
  assert.doesNotMatch(html,/리모델링 여력 참고/);
  if (changes.sourceState || changes.identity) assert.doesNotMatch(html,/재건축 여력/);
  else assert.match(html,/재건축 여력 참고/);
}
assert.match(zippickDevelopmentSummaryRatingHtml(withRegulatory({sourceState:'connection_error'})),/자료 확인 필요/);
assert.match(zippickDevelopmentSummaryRatingHtml(withRegulatory({identity:{...identity,jibun:'408'}})),/자료 확인 필요/);
const registerMissing=withRegulatory({statutoryAssessment:{status:'under_review'}});
registerMissing.reconstructionConditions.status='identity_unverified';
assert.match(zippickDevelopmentSummaryRatingHtml(registerMissing),/리모델링 여력 참고 2.0\/5/);
assert.doesNotMatch(zippickDevelopmentSummaryRatingHtml(registerMissing),/재건축 여력/);
assert.match(render(registerMissing),/리모델링으로 집을 넓힐 여력은 작은 편이에요. 사업 승인 여부는 별개예요/);
const preliminaryOnly=withRegulatory({remodelingAssessment:null,statutoryAssessment:{
  status:'insufficient',preliminaryReview:{kind:'comparison',preliminary:true,target:{basis:'legal_maximum'},
    verdict:{currentFar:261.7,targetFar:250,referencePoints:1}}}});
const preliminaryHtml=render(preliminaryOnly);
assert.match(preliminaryHtml,/1.0\/5<\/span>\s*<\/span><small[^>]*>재건축 여력 예비평가 · 낮음<\/small>[\s\S]*현재 용적률이 비교 기준보다 높아 재건축으로 면적을 늘리기 어려워요/);
assert.doesNotMatch(preliminaryHtml,/확인된 정비사업 자료가 부족해요/);
for (const [horizontalScore,verticalScore,stars,expected] of [
  [5,3,5,/추정 건폐율을 보면 층을 더하는 쪽보다 옆으로 넓히는 쪽이 유리해요/],
  [2,4,4,/건물 층수를 보면 옆으로 넓히는 쪽보다 층을 더하는 쪽이 유리해요/],
  [4,4,4,/추정 건폐율과 층수를 보면 옆으로 넓히거나 층을 더할 여력은 모두 큰 편이에요/],
]) {
  const assessment={scoreVersion:'potential-v1',stars,horizontalScore,verticalScore,
    buildingCoverage:{value:12.34,estimated:true},verticalEfficiency:18.5};
  const dual=render(withRegulatory({statutoryAssessment:preliminaryOnly.reconstructionConditions.aiReview.regulatoryComparison.statutoryAssessment,
    remodelingAssessment:assessment}));
  assert.match(dual,/1.0\/5<\/span>\s*<\/span><small[^>]*data-grade="낮음">재건축 여력 예비평가 · 낮음<\/small>/);
  const grade=stars>=4?'높음':stars===3?'보통':'낮음';
  assert.ok(dual.includes(`data-grade="${grade}">리모델링 여력 · ${grade}</small>`));
  assert.match(dual,/현재 용적률이 비교 기준보다 높아 재건축으로 면적을 늘리기 어려워요[.]<\/p>/);
  assert.match(dual,expected);
  const comments=[...dual.matchAll(/<p class="zpr-rating-comment">([^<]*)<\/p>/g)].slice(-2);
  assert.equal(comments.length,2);
  for (const [,copy] of comments) assert.doesNotMatch(copy,/[0-9%]/);
  assert.doesNotMatch(dual,/확인된 정비사업 자료가 부족해요/);
}
assert.doesNotMatch(zippickDevelopmentSummaryRatingHtml(withRegulatory({methods:[{method:'remodeling',ageStatus:'not_yet'}]})),/리모델링 여력/);
assert.match(zippickDevelopmentSummaryRatingHtml(withRegulatory({statutoryAssessment:{status:'ready',stars:4}})),/재건축 여력 4.0\/5/);
assert.doesNotMatch(decision,/매수판정 점수 기준 보기|zpr-purchase-breakdown|zpr-summary is-verdict|단지 비교 \d|최근 시장 신호/);
assert.doesNotMatch(decision,/자금 확인 필요|zpr-funding-alert/);
assert.equal(evaluate(item).purchaseAssessment.cashShortfall,0.18);
assert.equal(evaluate(item).purchaseAssessment.score,evaluate({...item,policyImpact:{}}).purchaseAssessment.score);
assert.doesNotMatch(render({...item,policyImpact:{}}),/자금 확인 필요/);
assert.doesNotMatch(render({...item,policyImpact:{cashGapEok:-100,missingInputs:['income']}}),/자금 확인 필요/);
assert.match(render({...item,locationScore:{}}),/평가 보류.*<h3[^>]*>종합점수를 계산할 자료가 부족해요[.].*평소보다 조금 비싼 편이에요/s);
const candidateHeadlinePrice=()=>({priceEok:24});
const make=(id,region,price,area=84)=>({...item,apartmentId:id,name:id,region,areaLabel:`${area}㎡`,
 latestDealDate:'2026-10-01',latestDealExclusiveArea:area,latestDealPriceEok:price});
const rows=[item,make('same','성동구',24.4),make('far','강동구',24.22),make('expensive','성동구',40),make('big','성동구',24,110)];
rows.push(rows[1]);
function candidateRowsForLookup(){return rows;}
assert.deepEqual(zippickReportPeers(item).map(row=>row.apartmentId),['same']);
'''
        result = subprocess.run(['node'], input=script, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)

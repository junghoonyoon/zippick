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
                 'candidateFlowScoreBadgeHtml', 'candidateReadonlyFlowScoreBadgeHtml',
                 'candidateLocationScoreNumber', 'candidateLocationScoreBadgeHtml', 'candidateReadonlyScoreBadgeHtml',
                 'candidateMapMarkerScoreText',
                 'signalBadgesHtml', 'candidateZippickReportHtml', 'zippickWeightedPurchaseVerdict', 'zippickTradeDeclineContinued',
                 'zippickPurchaseInsightHeadline', 'zippickActiveRenewalStage',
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
// A measured zero is still displayed; no price/property evidence means unknown, not hold.
assert.match(candidateZippickReportHtml(zero),/verdict:missing trade:0/);
assert.match(signalBadgesHtml(zero),/최근 시장 신호 0점/);
assert.match(signalBadgesHtml({...base,signals:{status:'insufficient',score:''}}),/표본 부족/);
for (const badge of [candidateFlowScoreBadgeHtml, candidateReadonlyFlowScoreBadgeHtml]) {
  assert.match(badge(zero),/최근 시장 신호 0점/);
  for (const score of [null,undefined,'',0,90]) {
    assert.match(badge({...base,signals:{status:'insufficient',score}}),/측정 불가/);
  }
}
for (const badge of [candidateLocationScoreBadgeHtml, candidateReadonlyScoreBadgeHtml, candidateMapMarkerScoreText]) {
  for (const score of [null,undefined,'']) assert.equal(badge({...base,locationScore:{score}}),'');
  assert.match(badge({...base,locationScore:{score:0}}),/0점/);
}
assert.match(candidateZippickReportHtml({...base,signals:{status:'insufficient',score:null}}),/verdict:missing trade:null/);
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
                 'zippickDecisionHtml', 'zippickCommonDecisionHtml', 'zippickReportPeers',
                 'candidateSignalDataUnavailable', 'candidateSignalNumber',
                 'zippickPriceComparisonStars', 'zippickSectionRatingData', 'zippickSectionRatingHtml', 'zippickDevelopmentSummaryRatingHtml', 'zippickOverallRatingHtml',
                 'zippickPurchaseInsightHeadline', 'zippickActiveRenewalStage', 'zippickWeightedPurchaseVerdict', 'zippickTradeDeclineContinued',
                 'zippickReconstructionVerdictCopy', 'zippickReconstructionFeasibility', 'zippickRenewalDirectionHeadline',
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
assert.match(singleTrade,/<p class="zpr-head-price-evidence"><span class="zpr-price-evidence-badge">최근 거래 1건 기준<\/span><\/p>/);
const strongVerdict={...evaluate(item), price:'low', priceRatingCapped:true, priceDisagreement:false,
  tradeDrop:false, scores:{...evaluate(item).scores,price:4,property:5}};
const singleInput={...strongVerdict,priceSource:'single_trade',scores:{...strongVerdict.scores,priceReference:true},
  referencePriceSummary:'가격은 주변 비슷한 단지 평균보다 많이 낮아요. 최근 거래가 적어 참고로만 봐 주세요'};
const weightedSingle=zippickWeightedPurchaseVerdict(item,singleInput);
assert.match(weightedSingle.insightHeadline,/^거주 여건은 좋아요[.] 가격은 주변 비슷한 단지 평균보다 많이 낮아요[.]$/);
assert.match(weightedSingle.purchaseAssessment.reason,/최근 거래가 1건/);
assert.equal(weightedSingle.stars,3);
assert.ok(weightedSingle.purchaseAssessment.score >= 75);
const singleReport=zippickDecisionHtml(item,weightedSingle);
assert.match(singleReport,/<h3 class="zpr-overall-opinion">[^<]+많이 낮아요[.]<\/h3>\s*<\/div>\s*<p class="zpr-head-price-evidence">/);
assert.equal((singleReport.match(/최근 거래 1건 기준/g)||[]).length,1);
const capped=zippickWeightedPurchaseVerdict(item,{...strongVerdict,priceSource:'usual_gap'});
assert.match(capped.insightHeadline,/^거주 여건은 좋아요[.]/);
assert.doesNotMatch(capped.insightHeadline,/자료가 제한적/);
assert.match(capped.purchaseAssessment.reason,/자료가 제한적/);
assert.match(zippickDecisionHtml(item,capped),/<span class="zpr-price-evidence-badge">가격을 비교할 자료가 적어요<\/span>/);
assert.match(zippickDecisionHtml(item,{...capped,limitedPrice:true,priceRatingCapped:false}),/가격을 비교할 자료가 적어요/);
assert.doesNotMatch(zippickDecisionHtml(item,{...capped,limitedPrice:false,priceRatingCapped:false}),/zpr-price-evidence-badge/);
const sameComplex=zippickWeightedPurchaseVerdict(item,{...strongVerdict,priceSource:'same_complex',
  bandEvidence:{ready:true,position:'low'},scores:{...strongVerdict.scores,price:null}});
assert.match(sameComplex.insightHeadline,/거주 여건은 좋아요.*최근 거래는.*저렴했어요/);
assert.doesNotMatch(sameComplex.insightHeadline,/거래가 부족/);
assert.match(zippickDecisionHtml(item,sameComplex),/<span class="zpr-price-evidence-badge">같은 단지 거래만 비교<\/span>/);

const ratings=decision.match(/<ul class="zpr-head-ratings"[^>]*>([\s\S]*?)<\/ul>/)[1];
const panels=[...ratings.matchAll(/<li><div class="zpr-rating-heading"><span>([^<]+)<\/span><span class="zpr-rating-meta">([\s\S]*?)<\/span><\/div><button [^>]*data-zpr-jump="[^"]+"[^>]*>자세히 보기<\/button><p class="zpr-rating-comment">[^<]+<\/p><\/li>/g)];
assert.deepEqual(panels.map(match=>match[1]),['가격 매력도','실거주 여건','거래 여건','주변 생활권 변화','단지 변화']);
const scoreRows=evaluate(item).purchaseAssessment.breakdown;
for (const [index, panel] of panels.slice(0, scoreRows.length).entries()) {
  const row=scoreRows[index];
  if (row.points === null) assert.match(panel[2],row.label === '주변 생활권 변화' ? /평가 자료 부족/ : /별점 보류/);
  else {
    assert.ok(panel[2].includes(`${panel[1]} 별점 ${(row.points / row.max * 5).toFixed(1)}/5`));
    assert.ok(panel[2].includes('zpr-section-stars'));
    assert.ok(panel[2].includes(`<span class="zpr-head-rating-grade">${row.grade}</span>`));
  }
}
assert.match(panels[4][2],/평가 자료 부족/);
for (const [projectType, points] of [['reconstruction', 3.5], ['remodeling', 2.5]]) {
  const stageLabel=projectType==='reconstruction'?'정비구역 지정':'조합설립인가';
  const stageRating={projectType,points,stageLabel,state:'ready',title:'단지 변화 · 추진 단계',ratio:points/5,stars:points.toFixed(1)};
  const staged={...item,stageRating};
  const detail=zippickSectionRatingHtml(staged,'단지 변화');
  assert.ok(render(staged).includes(`<li><div class="zpr-rating-heading"><span>단지 변화</span><span class="zpr-rating-meta"><small class="zpr-head-rating-grade">${projectType==='reconstruction'?'재건축':'리모델링'} · ${stageLabel}</small>${detail}</span></div><button type="button" class="zpr-detail-jump" data-zpr-jump="단지 변화"`));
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
assert.match(combined,/추진위원회 승인[\s\S]*2.5\/5[\s\S]*재건축 여력 참고 · 보통[\s\S]*3.0\/5/);
assert.match(combined,/현재 용적률을 기준과 비교하면 재건축으로 연면적을 늘릴 여력은 보통이에요/);
const activeRemodel={...referenceItem,stageRating:{...approved.stageRating,projectType:'remodeling',stageLabel:'조합설립인가'}};
const remodelSummary=render(activeRemodel);
assert.match(remodelSummary,/리모델링 · 조합설립인가[\s\S]*2.5\/5[\s\S]*리모델링 여력 참고 · 낮음[\s\S]*2.0\/5/);
assert.match(zippickDevelopmentSummaryRatingHtml(activeRemodel),/재건축 여력 참고/);
assert.match(remodelSummary,/비교하면 재건축으로 연면적을 늘릴 여력은 보통이에요[.]<\/p><p class="zpr-rating-comment">리모델링 여력은 낮아요/);
assert.match(combined,/리모델링 여력은 낮아요/);
assert.equal(evaluate(activeRemodel).purchaseAssessment.score,evaluate(referenceItem).purchaseAssessment.score);
const referenceRating=zippickDevelopmentSummaryRatingHtml(referenceItem);
assert.match(referenceRating,/재건축 여력 참고 3.0\/5/);
assert.match(referenceRating,/리모델링 여력 참고 2.0\/5/);
assert.match(referenceRating,/재건축 여력 참고 · 보통<\/small>/);
assert.match(referenceRating,/리모델링 여력 참고 · 낮음<\/small>/);
const referenceHtml=render(referenceItem);
assert.ok(referenceHtml.includes(referenceRating));
assert.match(referenceHtml,/현재 용적률을 기준과 비교하면 재건축으로 연면적을 늘릴 여력은 보통이에요/);
assert.doesNotMatch(referenceHtml,/확인된 정비사업 자료가 부족해요/);
assert.match(referenceHtml,/비교하면 재건축으로 연면적을 늘릴 여력은 보통이에요[.]<\/p><p class="zpr-rating-comment">리모델링 여력은 낮아요/);
assert.equal(evaluate(referenceItem).purchaseAssessment.score,evaluate(item).purchaseAssessment.score);
const withRegulatory=changes=>({...referenceItem,reconstructionConditions:{...referenceItem.reconstructionConditions,
  aiReview:{regulatoryComparison:{...regulatoryComparison,...changes}}}});
for (const changes of [{sourceState:'connection_error'}, {identity:{...identity,jibun:'408'}},
  {remodelingAssessment:{status:'under_age',stars:5}}, {remodelingAssessment:{stars:6}}]) {
  const html=zippickDevelopmentSummaryRatingHtml({...withRegulatory(changes),stageRating:activeRemodel.stageRating});
  assert.match(html,/조합설립인가/);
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
assert.match(render(registerMissing),/리모델링 여력은 낮아요/);
const preliminaryOnly=withRegulatory({remodelingAssessment:null,statutoryAssessment:{
  status:'insufficient',preliminaryReview:{kind:'comparison',preliminary:true,target:{basis:'legal_maximum'},
    verdict:{currentFar:261.7,targetFar:250,referencePoints:1}}}});
const preliminaryHtml=render(preliminaryOnly);
assert.match(preliminaryHtml,/재건축 여력 예비평가 · 낮음[\s\S]*1.0\/5[\s\S]*현재 용적률을 기준과 비교하면 재건축으로 연면적을 늘릴 여력은 낮아요/);
assert.doesNotMatch(preliminaryHtml,/확인된 정비사업 자료가 부족해요/);
for (const [horizontalScore,verticalScore,stars,expected] of [
  [5,3,5,/추정 건폐율을 보면 옆으로 넓힐 여력이 매우 높아요/],
  [2,4,4,/건물 층수를 보면 층을 더할 여력이 높아요/],
  [4,4,4,/추정 건폐율과 건물 층수를 보면 옆으로 넓힐 여력과 층을 더할 여력이 모두 높아요/],
]) {
  const assessment={scoreVersion:'potential-v1',stars,horizontalScore,verticalScore,
    buildingCoverage:{value:12.34,estimated:true},verticalEfficiency:18.5};
  const dual=render(withRegulatory({statutoryAssessment:preliminaryOnly.reconstructionConditions.aiReview.regulatoryComparison.statutoryAssessment,
    remodelingAssessment:assessment}));
  assert.match(dual,/재건축 여력 예비평가 · 낮음[\s\S]*1.0\/5/);
  assert.match(dual,/비교하면 재건축으로 연면적을 늘릴 여력은 낮아요[.]<\/p>/);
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
assert.match(render({...item,locationScore:{}}),/평가 보류.*<h3[^>]*>거주 여건을 평가할 자료가 부족해요[.].*평소보다 조금 비싼 편이에요/s);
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

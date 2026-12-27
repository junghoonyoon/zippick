"""Shared purchase conclusions must not turn momentum or personal cash into value."""
from pathlib import Path
import json
import re
import shutil
import subprocess
import pytest

HTML = Path(__file__).resolve().parents[1] / '앱화면/real-estate-search.html'
pytestmark = pytest.mark.skipif(not shutil.which('node'), reason='Node required')


def test_property_detail_bars_explain_facts_without_changing_scores_or_missing_data():
    run(r'''
const esc=value=>String(value).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;');
const item={buildingAge:28,households:2134};
const property={metrics:[
 {key:'station',label:'역 접근성',score:75,reason:'성신여대입구역 우이신설선 · 직선 584m'},
 {key:'education',label:'교육 접근성',score:96,reason:'우촌초등학교 · 187m 거리'},
 {key:'households',label:'단지 규모',score:90,reason:'2,134세대 · 2,000~2,999세대 구간'},
 {key:'age',label:'연식',score:25,reason:'1998년 사용승인'}]};
const original=JSON.stringify({item,property});
const rendered=zippickCommonPropertyHtml(property,item);
assert.match(rendered,/성신여대입구역 우이신설선까지 직선 584m예요/);
assert.match(rendered,/우촌초등학교까지 확인된 거리는 187m/);
assert.match(rendered,/배정 학교를 확정하지 않아요/);
assert.match(rendered,/2,134세대의 대단지/);
assert.match(rendered,/1998년 사용승인을 받았고, 준공 후 28년/);
assert.match(rendered,/연식 조건은 아쉬워요/);
assert.match(rendered,/width:25%/);
assert.match(rendered,/>25 \/ 100</);
assert.equal(JSON.stringify({item,property}),original);
assert.match(zippickPropertyMetricReason({...property.metrics[0],score:55},item),/보통이에요/);
const missing=zippickCommonPropertyHtml({metrics:[{...property.metrics[0],score:null,reason:'<script>미수집</script>'}]},item);
assert.match(missing,/자료가 부족해 판단할 수 없어요/);
assert.doesNotMatch(missing,/zpr-bar-tr|0 \/ 100|<script>/);
assert.match(missing,/&lt;script&gt;/);
const zero=zippickCommonPropertyHtml({metrics:[{...property.metrics[3],score:0}]},item);
assert.match(zero,/width:0%/);
assert.doesNotMatch(zero,/자료 부족/);
''', ['zippickPropertyMetricReason','zippickCommonPropertyHtml','zippickBarTone','zippickBarHtml'])


def run(script, extra=()):
    source = HTML.read_text()
    names = ['zippickReportFloorAreaRatioText', 'zippickCurrentFarDisplay', 'zippickReconstructionModel', 'zippickDevelopmentVerdictCopy', 'zippickOwnDevelopmentCopy', 'zippickSynthesisSummary', 'zippickMonthlyDeals', 'zippickLiquidityStat', 'zippickLifestylePlanRating', 'zippickLifestyleChangeRatingData', 'zippickFutureSourceIsOfficial', 'zpNum', 'zippickPriceGapWording', 'zpPct', 'zippickCommonProperty', 'zippickCommonPurchaseVerdict', 'zippickPurchaseInsightHeadline', 'zippickActiveRenewalStage', 'zippickRenewalPurchaseHeadline', 'zippickReconstructionPurchaseEvidence', 'zippickOfficialReconstructionProgress', 'zippickReconstructionStageHeadline', 'zippickReconstructionSourceIsOfficial',
             'zippickLatestTradeDetails', 'zippickBuyBandTradeMatchesArea',
             'zippickTradeAreaScope', 'zippickAreaContains',
             'zippickBuyBandTier', 'zippickValuationMatchesTrade', 'candidateSignalNumber',
             'candidateSignalDataUnavailable', 'candidateLocationScoreNumber', 'zippickBandPriceEvidence', 'currentPriceLabel', 'purchaseComponents', 'zippickPriceComparisonStars', *extra]
    names.extend(['zippickOlderHomeHeadline', 'zippickRenewalDirectionRatings'])
    functions = re.findall(r'^    const ZP_LIQ_\w+ = .*?;', source, re.M)
    if 'zippickDevelopmentHtml' in extra:
        names.extend(['zippickReconstructionMilestone', 'zippickReconstructionProgressHtml'])
        functions.append(re.search(r'    const ZIPPICK_RECONSTRUCTION_MILESTONES = \[.*?\n    \];', source, re.S).group())
    for name in dict.fromkeys(names):
        match = re.search(r'^    (?:async )?function ' + name + r'\(.*?^    \}', source, re.M | re.S)
        assert match, name
        functions.append(match.group())
    fixture = """
const assert=require('node:assert/strict');
const now=new Date(2026,9,31);
const metric=(key,score)=>({key,score,status:'ok',reason:`${key} 확인`});
function base(){return {
  locationScore:{score:50,parts:[
    {key:'demand',details:[metric('station',80),metric('education',80),metric('commute',0)]},
    {key:'product',details:[metric('households',80),metric('age',80)]},
    {key:'jeonse',details:[metric('jeonse_ratio',0)]}]},
  priceComparison:{status:'ready',method:'usual_gap',shiftPp:-4,averagePriceEok:10,
    transactionCount:12,recentTransactionCount:12,periodMonths:6,throughMonth:'2026-10',scope:'nearby',lowData:false,
    peers:[{tier:0,lowData:false},{tier:0,lowData:false}]},
  signals:{score:0,momentumPct:-5,recent3Pct:-2,recentDealCount:12,priorDealCount:12}
};}
const verdict=item=>zippickCommonPurchaseVerdict(item,now);
"""
    result = subprocess.run(['node'], input='\n'.join(functions)+fixture+script, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr


def test_quiet_or_falling_market_can_be_a_purchase_candidate():
    run("""
const item=base();
for(const score of [0,10,44,45,69,70,100,null,undefined]) {
  item.signals.score=score;
  const result=verdict(item);
  assert.equal(result.tone,'yes');
  assert.equal(result.stars,4);
  assert.doesNotMatch(result.reason,/저점|상승.*기대|예산|현금/);
}
const before=verdict(item);item.signals={score:100,momentumPct:20,recent3Pct:10,isAtPeak:true};
assert.equal(verdict(item).reason,before.reason);
""")


def test_private_finance_and_personal_commute_never_change_common_decision():
    run("""
const item=base(), original=verdict(item);
item.policyImpact={cashGapEok:-100,missingInputs:['income']};item.budgetGapEok=-100;
item.jeonseRatioPct=10;item.commuteAccessScore=0;
item.locationScore.score=99;item.locationScore.parts[0].details[2].score=100;
item.locationScore.parts[2].details[0].score=100;
assert.deepEqual(verdict(item),original);
item.policyImpact={cashGapEok:100};assert.deepEqual(verdict(item),original);
""")


def test_price_and_property_are_the_actual_reasons():
    run("""
const item=base();item.signals.score=100;
item.priceComparison.shiftPp=4;
assert.equal(verdict(item).tone,'conditional');assert.match(verdict(item).reason,/단지 조건은 좋지만.*평소 가격 차이.*비싸요/);
item.locationScore.parts[1].details[1].score=20;
assert.equal(verdict(item).tone,'hold');assert.match(verdict(item).reason,/연식/);
item.priceComparison.shiftPp=0;
assert.equal(verdict(item).tone,'conditional');
for(const part of item.locationScore.parts.slice(0,2)) for(const metric of part.details) metric.score=30;
assert.equal(verdict(item).tone,'hold');assert.doesNotMatch(verdict(item).reason,/흐름.*약|신호.*약/);
""")


@pytest.mark.parametrize('patch', [
    "item.priceComparison.method='simple'", "item.priceComparison.status='error'",
    "item.priceComparison.shiftPp=null", "item.priceComparison.peers=[]",
    "item.priceComparison.throughMonth='2025-12'",
    "item.priceComparison.throughMonth='2027-01'", "item.priceComparison.throughMonth='2026-99'",
])
def test_missing_price_is_distinct_from_a_bad_price(patch):
    run("const item=base();" + patch + """;
const result=verdict(item);
assert.equal(result.tone,'missing');assert.equal(result.stars,null);
assert.match(result.reason,/가격이 적절한지는 판단할 수 없어요/);assert.doesNotMatch(result.reason,/조건.*약|매수가.*불리/);
""")


def test_current_peer_price_uses_one_comparable_without_grading_usual_gap():
    run(r"""
const item=base();
Object.assign(item.priceComparison,{scope:'district',region:'관악구',method:'usual_gap',
 peers:[{name:'비교아파트',tier:1}],peerAveragePriceEok:12.5,differencePct:-20,shiftPp:10});
const result=verdict(item);
assert.match(result.title,/^이 단지의 최근 평균 거래 가격은 관악구 내 비슷한 단지인 비교아파트보다 많이 낮아요\. 평소보다 싼지 비싼지는 자료가 부족해/);
assert.equal(result.stars,null);
Object.assign(item.priceComparison,{method:'simple',shiftPp:null,peerAveragePriceEok:8,differencePct:25});
assert.match(verdict(item).title,/비교아파트보다 많이 높아요/);
Object.assign(item.priceComparison,{peerAveragePriceEok:10,differencePct:0});
assert.match(verdict(item).title,/비교아파트의 평균 거래 가격과 비슷해요/);
item.priceComparison.throughMonth='2026-04';
assert.match(verdict(item).title,/비교아파트의 평균 거래 가격과 비슷했어요/);
assert.doesNotMatch(verdict(item).title,/2026-04/);
assert.equal(verdict(item).scores.price,null);
item.priceComparison.throughMonth='2026-10';item.priceIdentityVerified=false;
assert.match(verdict(item).title,/단지 일치가 확인되지 않아/);
assert.doesNotMatch(verdict(item).title,/비교아파트의 평균 거래 가격과 비슷해요/);
""")

def test_trade_drop_is_observed_and_does_not_mean_price_is_at_the_bottom():
    run("""
const item=base();item.signals={score:99,recentDealCount:9,priorDealCount:20};
assert.equal(verdict(item).tone,'conditional');assert.match(verdict(item).reason,/최근 6개월 거래가 절반 넘게 줄/);
item.signals.recentDealCount=10;assert.equal(verdict(item).tone,'yes');
item.signals={score:0,recentDealCount:1,priorDealCount:4};assert.equal(verdict(item).tone,'yes');
item.signals={score:0,recentDealCount:null,priorDealCount:20};assert.equal(verdict(item).tradeDrop,false);
""")


def test_price_boundary_matches_comparison_policy():
    run("""
const item=base();
for(const [shift,price,stars] of [[-6,'low',5],[-3.1,'low',4],[-3,'similar',3],[0,'similar',3],[3,'similar',3],[3.1,'high',2],[6,'high',2],[6.1,'high',1]]) {
 item.priceComparison.shiftPp=shift;
 const result=verdict(item);
 assert.equal(result.price,price);assert.equal(result.scores.price,stars);
}
""")


def test_rendered_header_labels_verdict_score_and_keeps_component_stars():
    run(r"""
const esc=s=>String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;');
const zippickMarketVerdict=()=>({summary:'가격은 내렸고 거래는 비슷해요'});
const zippickBuyBandHtml=()=>'';
const zippickDecisionScoresHtml=()=>'';
const item=base();let result=verdict(item);
const html=zippickDecisionHtml(item,result);
assert.deepEqual(result.scores,{price:4,property:4});
assert.match(html,/zpr-verdict-tag is-yes/);
assert.doesNotMatch(html,/zpr-overall-score|매수 판단 <b>/);
assert.ok(html.indexOf('zpr-verdict-tag')<html.indexOf('zpr-overall-opinion'));
const panels=[...html.matchAll(/<section class="zpr-title zpr-head-panel" aria-label="(.*?) 요약">(.*?)<\/section>/gs)];
assert.deepEqual(panels.map(match=>match[1]),['가격','단지 조건']);
assert.match(panels[0][2],/가격 비교 점수 4\.0\/5/);
assert.match(panels[1][2],/단지 조건 점수 4\.0\/5/);
assert.ok(panels[1][2].includes(result.property.summary));
const renewalCopy={...result,property:{...result.property,summary:'입지는 좋지만 26년차로 연식은 약점이에요'},
  propertyRenewalSummary:'건축 여건만 보면 리모델링이 더 유리해요.',floorAreaRatioText:'용적률은 348.44%예요'};
const renewalPanel=zippickDecisionHtml(item,renewalCopy).match(/aria-label="단지 조건 요약">(.*?)<\/section>/s)[1];
assert.match(renewalPanel,/단지 조건 점수 4\.0\/5/);
assert.match(renewalPanel,/입지는 좋고, 건물은 26년차예요\. 건축 여건만 보면 리모델링이 더 유리해요\. 용적률은 348\.44%예요/);
assert.doesNotMatch(renewalPanel,/연식은 약점|\.\./);
assert.doesNotMatch(html,/<dl|<details/);
const body=zippickNumberSteps('<span class="zpr-kicker" data-zpr-step="가격 비교"></span><span class="zpr-kicker" data-zpr-step="단지 조건"></span>',item,result.scores);
assert.match(body,/가격 비교 점수 4\.0\/5/);assert.match(body,/단지 조건 점수 4\.0\/5/);
assert.doesNotMatch(html,/예산 안|현금.*부족|조건부로 매수 검토할 만해요/);
item.policyImpact={cashGapEok:-100};assert.equal(zippickDecisionHtml(item,verdict(item)),html);
item.signals={status:'ok',recentDealCount:4,priorDealCount:12};
const sharpDrop=verdict(item);
assert.deepEqual(sharpDrop.scores,result.scores);
assert.match(sharpDrop.reviewHeadline,/거래가 크게 줄어 매수는 신중히 검토하세요/);
assert.match(zippickDecisionHtml(item,sharpDrop),/zpr-verdict-tag is-conditional/);
assert.match(zippickDecisionHtml(item,sharpDrop),/zpr-review-caution.*직전 6개월 12건에서 4건으로 줄었어요/);
assert.doesNotMatch(sharpDrop.summary,/12건에서 4건/);
item.signals.status='error';assert.equal(verdict(item).tradeEvidence,'');
item.priceComparison.method='simple';result=verdict(item);
const incomplete=zippickDecisionHtml(item,result);
assert.deepEqual(result.scores,{price:null,property:4});
assert.match(incomplete,/<h3 class="zpr-overall-opinion">살기 좋은 단지지만, 가격을 비교할 자료가 더 있어야 매수 여부를 정할 수 있어요\.<\/h3>/);
assert.doesNotMatch(incomplete.split('<section class="zpr-title zpr-head-panel"')[0],/zpr-overall-score|zpr-section-stars|점수 보류/);
assert.match(incomplete,/별점 보류/);assert.match(incomplete,/단지 조건 점수 4\.0\/5/);
assert.match(incomplete,/비슷한 주변 단지와 평균 거래 가격을 비교할 자료가 부족해요/);
item.priceComparison.method='usual_gap';item.locationScore.parts[0].details=[];
assert.deepEqual(verdict(item).scores,{price:4,property:null});
""", ['zippickDecisionEvidence', 'zippickCommonDecisionHtml','zippickOverallRatingHtml','zippickDecisionHtml',
       'zippickSectionRatingData','zippickSectionRatingHtml','zippickNumberSteps'])


def test_report_uses_the_same_property_assessment_beside_the_composite_score():
    run(r"""
const esc=String;
const ZP_FUNDING_PART_KEYS=new Set(['jeonse']);
const zippickSignalHeading=()=> '최근 시장 흐름은 보통이에요';
const zippickMarketEvidenceText=()=> '';
const zippickHasVerifiedMixedCorridor=()=>false;
const item=base();
Object.assign(item,{buildingAge:26,households:964});
item.priceComparison.shiftPp=0;
item.locationScore.score=74;
const [demand, product]=item.locationScore.parts;
Object.assign(demand,{points:27.3,maxPoints:30});
Object.assign(product,{points:4.2,maxPoints:10,label:'상품성·희소성'});
const [station, school]=demand.details;
const [size, age]=product.details;
Object.assign(station,{score:100,points:5,maxPoints:5,reason:'독립문역 3호선 · 직선 306m'});
Object.assign(school,{score:88,points:3.52,maxPoints:4,reason:'서울독립문초등학교 · 162m 거리'});
size.score=62;
Object.assign(age,{score:22,points:1.32,maxPoints:6,reason:'2000년 사용승인'});
const mixed=verdict(item);
assert.equal(mixed.scores.property,3.4);
const summary=zippickDecisionScoresHtml(item,mixed);
assert.match(summary,/종합점수 74점.*입지는 좋지만 건물이 오래된 점은 아쉬워요/s);
assert.match(summary,/입지와 거래, 규모와 연식, 주변 입주 물량을 합산해요/);
assert.doesNotMatch(summary,/단지 조건은 좋아요|단지·입지 74점/);
assert.match(mixed.reviewHeadline,/가격과 입지는 괜찮지만, 단지 조건은 아쉬워요/);
const detailHeading=zippickLocationHeading(item,mixed);
assert.match(detailHeading,/입지는 좋지만 건물이 오래된 점은 아쉬워요/);
for (const score of [35,90]) {
  item.locationScore.score=score;
  const result=verdict(item);
  assert.equal(result.reviewHeadline,mixed.reviewHeadline);
  assert.equal(zippickLocationHeading(item,result),detailHeading);
}
item.priceComparison.shiftPp=4;
const hold=verdict(item);
assert.equal(hold.tone,'hold');
assert.match(hold.reviewHeadline,/입지는 좋지만, 단지 조건에 아쉬움이 있고 가격도 비싼 편이에요/);
assert.equal(zippickLocationHeading(item,hold),detailHeading);
item.priceComparison.shiftPp=0;
item.locationScore.score=35;
size.score=80;age.score=80;
assert.match(zippickLocationHeading(item,verdict(item)),/입지와 단지 조건이 전반적으로 좋아요/);
item.locationScore.score=90;
station.score=30;school.score=30;size.score=30;age.score=30;
assert.match(zippickLocationHeading(item,verdict(item)),/입지와 규모·연식 조건이 모두 아쉬워요/);
school.status='missing';age.status='missing';
assert.match(zippickLocationHeading(item,verdict(item)),/단지 조건을 판단하기 어려워요.*교육 접근성·연식 자료가 부족해요/);
""", ['zippickDecisionScoresHtml','zippickLocationHeading','zippickLocationHeadingFact','zippickLocationEvidenceText',
       'candidateLocationScoreBadgeHtml','candidateFlowScoreBadgeHtml','zpPartRatio','zpIsFundingPart',
       'zpAllScoredParts','zpScoredParts','locationScorePartHasNoData','zippickReportPartLabel'])


def test_size_limitation_uses_household_count_instead_of_internal_score():
    run("""
const item=base();
item.priceComparison.shiftPp=0;
const [size,age]=item.locationScore.parts[1].details;
age.score=70;
for(const [homes,score,description] of [
 [180,25,'단지 규모가 작아요'],
 [499,42,'단지 규모가 작아요'],
 [500,58,'중간 규모 단지예요'],
 [919,58,'중간 규모 단지예요']]) {
 item.households=homes;size.score=score;size.reason=`${homes}세대 · 규모 구간`;
 const before=JSON.stringify(item), result=verdict(item);
 assert.equal(result.property.summary,`입지는 좋지만 ${description}`);
 assert.match(result.reviewHeadline,/가격과 입지는 괜찮지만, 단지 조건은 (아쉬워요|보통이에요)/);
 assert.doesNotMatch(result.reviewHeadline,/세대|규모|연식|점수/);
 assert.doesNotMatch(result.reviewHeadline+result.property.summary,/단지 규모 점수|팔기|거래가 어렵|관리비/);
 assert.equal(result.stars,3);assert.equal(result.tone,'conditional');
 assert.equal(result.scores.property,Number(((80+(score+70)/2)/2/20).toFixed(1)));
 assert.equal(JSON.stringify(item),before);
 delete item.households;
 assert.equal(verdict(item).property.summary,result.property.summary);
}
item.households=2000;size.score=90;
assert.equal(verdict(item).property.grade,'good');
assert.doesNotMatch(verdict(item).property.summary,/규모가 작|규모는 아쉬/);
delete item.households;size.status='missing';size.reason='세대수 데이터 없음';
const missing=verdict(item).property;
assert.equal(missing.metrics.find(row=>row.key==='households').score,null);
assert.doesNotMatch(missing.summary,/규모가 작|규모는 아쉬|0세대/);
""")


def test_report_headline_summarizes_price_and_both_property_axes():
    run(r"""
const esc=String;
for(const [access,building,expected] of [
 [80,40,'가격과 입지는 괜찮지만, 단지 조건은 아쉬워요.'],
 [80,60,'가격과 입지는 괜찮지만, 단지 조건은 보통이에요.'],
 [40,80,'가격과 단지 조건은 괜찮지만, 입지는 아쉬워요.'],
 [60,80,'가격과 단지 조건은 괜찮지만, 입지는 보통이에요.'],
 [60,60,'가격은 괜찮지만, 입지와 단지 조건에는 아쉬움이 있어요.']]) {
 const item=base();item.priceComparison.shiftPp=0;
 for(const metric of item.locationScore.parts[0].details) metric.score=access;
 for(const metric of item.locationScore.parts[1].details) metric.score=building;
 const result=verdict(item),rendered=zippickOverallRatingHtml(result,result.label);
 assert.ok(result.reviewHeadline.startsWith(expected),result.reviewHeadline);
 assert.match(rendered,/zpr-verdict-tag is-conditional is-graded">[\s\S]*?zpr-verdict-tag-grade">보통<\/span>/);
 assert.match(result.insightHeadline,/가격은 괜찮지만 주거 여건도 함께 따져보고, 매수는 신중히 검토하세요/);
 assert.ok(rendered.includes(result.insightHeadline));
 assert.doesNotMatch(rendered,/연식|세대|규모|점수|입지은|조건는/);
 assert.equal(result.stars,3);assert.equal(result.scores.property,Number(((access+building)/40).toFixed(1)));
 item.priceComparison.shiftPp=4;
 assert.match(verdict(item).reviewHeadline,/아쉬움이 있고 가격도 비싼 편이에요/);
 assert.equal(verdict(item).stars,2);
 item.priceComparison.shiftPp=0;item.signals={status:'ok',recentDealCount:2,priorDealCount:10};
 assert.match(verdict(item).reviewHeadline,/최근 거래도 크게 줄었어요/);
 item.priceComparison.status='loading';
 assert.doesNotMatch(verdict(item).reviewHeadline,/가격.*괜찮/);
 assert.match(verdict(item).reviewHeadline,/불러오고 있어요/);
}
""", ['zippickOverallRatingHtml'])


def test_live_shared_report_calls_common_policy_not_signal_matrix():
    source=HTML.read_text()
    report=source.split('    function candidateZippickReportHtml(item) {',1)[1].split('    function candidateDisplayName',1)[0]
    assert 'zippickCommonPurchaseVerdict(item)' in report
    assert 'zippickMatrixVerdict(' not in report
    assert 'zippickGuardVerdict(' not in report
    assert 'zippickCommonPropertyHtml(verdict.property, item)' in report
    assert 'zippickPriceDetailHtml(item, verdict)' in report
    price_detail=source.split('    function zippickPriceDetailHtml(item, verdict) {',1)[1].split('    function zippickPersonalFundingHtml',1)[0]
    assert 'zippickPriceEvidenceHtml(item, comparison,' in price_detail
    assert 'zippickBuyBandHtml(item, verdict,' in price_detail
    assert 'zippickDecisionHtml(item, verdict)' in report
    for entry in ['openAptReport', 'loadCandidateReportSheet']:
        body=re.search(r'^    async function '+entry+r'\(.*?^    \}', source, re.M|re.S).group()
        assert 'candidateZippickReportHtml(report)' in body or 'candidateZippickReportHtml(item)' in body


def test_pending_price_enrichment_does_not_claim_completed_evaluation():
    run("""
const item=base();delete item.priceComparison;item.reportPeerState='loading';
const result=verdict(item);
assert.equal(result.label,'판단 준비 중');assert.equal(result.stars,null);
assert.match(result.reason,/불러오고 있어요/);
assert.equal(result.reviewHeadline,'가격 비교 자료를 불러오고 있어요.');
item.locationScore.parts=[];
assert.equal(verdict(item).label,'판단 준비 중');assert.equal(verdict(item).stars,null);
assert.match(verdict(item).reason,/불러오고 있어요/);
item.reportPeerState='error';assert.equal(verdict(item).label,'판단 보류');
""")


@pytest.mark.parametrize(('patch', 'title', 'basis'), [
    ("item.priceComparison.transactionCount=3", '가격 비교에 쓴 최근 거래가 적어요', '거래 3건'),
    ("item.priceComparison.scope='district'", '비교 단지와의 과거 가격 차이 자료가 적어요', '같은 지역 내 다른 단지'),
    ("item.priceComparison.peers[0].tier=1", '비교 단지와의 과거 가격 차이 자료가 적어요', '같은 지역 내 다른 단지'),
    ("item.priceComparison.periodMonths=12", '최근 거래가 적어 오래된 거래까지 비교했어요', '12개월까지'),
    ("item.priceComparison.conditionsRelaxed=true", '규모·연식이 비슷한 비교 단지가 부족해요', '규모·연식 조건을 넓혀'),
    ("item.priceComparison.areaAdjusted=true", '같은 면적의 거래가 부족해 다른 크기의 집과 비교했어요', '같은 면적 기준으로 환산'),
    ("item.priceComparison.peers[0].lowData=true", '비교 단지의 거래가 적어요', '다른 단지의 거래가 적어요'),
    ("item.priceComparison.lowData=true", '가격 비교에 쓸 자료가 적어요', '가격 차이를 비교할 자료가 적어요'),
])
def test_limited_price_names_the_actual_reason(patch, title, basis):
    run("const item=base();item.priceComparison.shiftPp=0;" + patch + f""";
const result=verdict(item);
assert.equal(result.tone,'conditional');assert.equal(result.stars,3);
assert.equal(result.reason,'단지 조건은 좋고 비교 가격은 평소 수준이지만, {title}');
assert.equal(result.reviewHeadline, result.reason+'. 매수는 신중히 검토하세요.');
assert.ok(result.basis.includes('{basis}'));
assert.match(result.basis,/다른 단지와의 평소 가격 차이를 감안하면 적정해요/);
assert.doesNotMatch(result.reason,/비교 근거|제한돼요|조건부로|확인하세요|적정 가격/);
""")


def test_known_price_and_property_weaknesses_survive_multiple_limitations():
    run("""
const item=base();item.priceComparison.shiftPp=4;
Object.assign(item.priceComparison,{transactionCount:3,periodMonths:12,scope:'district',areaAdjusted:true});
let result=verdict(item);
assert.match(result.reason,/평소 가격 차이를 감안하면 비싸요/);
for(const text of ['거래 3건','12개월까지','같은 지역 내 다른 단지','같은 면적 기준으로 환산'])
  assert.ok(result.basis.includes(text),text);
item.buildingAge=28;item.locationScore.parts[1].details[1].score=20;
result=verdict(item);
assert.match(result.reason,/건물이 오래된 점은 아쉬워요/);
assert.match(result.reason,/평소 가격 차이를 감안하면 비싸요/);
assert.equal(result.tone,'hold');assert.equal(result.stars,2);
item.signals={recentDealCount:3,priorDealCount:12};
assert.match(verdict(item).basis,/최근 6개월 3건.*그 전 6개월 12건/);
""")


def test_same_complex_price_position_and_missing_peer_comparison_are_both_explained():
    run("""
const item=base();item.priceComparison={status:'unavailable'};
item.valuation={status:'ready',latestTradeExcluded:true,
 fairPrice:{lowEok:9,centerEok:10,highEok:11},dataQuality:{sampleCount:3,periodMonths:6}};
for(const [price,meaning] of [[8,'저렴해요'],[10,'적정해요'],[12,'비싸요']]) {
 item.latestDealPriceEok=price;
 const result=verdict(item);
 assert.equal(result.tone,'conditional');assert.equal(result.stars,3);
 assert.ok(result.reason.includes(meaning),result.reason);
 assert.match(result.basis,/같은 단지 최근 6개월 다른 실거래 3건/);
 assert.match(result.basis,/다른 단지와의 평소 가격 차이를 판단하지 못해/);
 assert.doesNotMatch(result.reason,/비교 근거|제한돼요/);
}
item.latestDealPriceEok=10;
assert.match(verdict(item).reason,/다른 단지와의 평소 가격 차이는 판단할 수 없어요/);
""")


@pytest.mark.parametrize('patch', [
    "item.priceIdentityVerified=false",
    "item.locationScore.parts=[]",
    "item.locationScore.parts[0].details[0].status='missing';item.locationScore.parts[1].details[0].status='missing'",
])
def test_unverified_identity_or_missing_property_never_becomes_a_bad_rating(patch):
    run("const item=base();" + patch + """;
const result=verdict(item);
assert.equal(result.tone,'missing');assert.equal(result.stars,null);
assert.doesNotMatch(result.reason,/아쉬워요|약점|나빠요/);
""")


@pytest.mark.parametrize('limitation', [
    "item.priceComparison.transactionCount=3",
    "item.priceComparison.scope='district'",
    "item.priceComparison.peers[0].tier=1",
    "item.priceComparison.periodMonths=12",
    "item.priceComparison.conditionsRelaxed=true",
    "item.priceComparison.areaAdjusted=true",
    "item.priceComparison.peers[0].lowData=true",
    "item.priceComparison.lowData=true",
])
def test_evidence_limit_is_a_ceiling_and_never_upgrades_a_hold(limitation):
    run("""
for(const [access,building,shift,expected] of [
 [80,80,-4,'conditional'], [80,80,0,'conditional'], [80,80,4,'conditional'],
 [80,40,-4,'conditional'], [80,40,0,'conditional'], [80,40,4,'hold'],
 [30,30,-4,'hold'], [30,30,0,'hold'], [30,30,4,'hold']
]) {
 const item=base();
 for(const metric of item.locationScore.parts[0].details)metric.score=access;
 for(const metric of item.locationScore.parts[1].details)metric.score=building;
 item.priceComparison.shiftPp=shift;
 const before=verdict(item);
 """ + limitation + """;
 const after=verdict(item);
 assert.equal(after.limitedPrice,true);
 assert.equal(after.tone,expected,JSON.stringify({access,building,shift,after}));
 assert.ok(after.stars<=before.stars,'adding a limitation must not increase the rating');
 assert.equal(after.stars,expected==='hold'?2:3);
}
""")


def test_same_complex_evidence_does_not_upgrade_expensive_mixed_property():
    run("""
const item=base();item.priceComparison={status:'unavailable'};
item.valuation={status:'ready',latestTradeExcluded:true,
 fairPrice:{lowEok:9,centerEok:10,highEok:11},dataQuality:{sampleCount:8,periodMonths:6}};
item.locationScore.parts[1].details[1].score=20;
for(const [price,expected,stars] of [[8,'conditional',3],[10,'conditional',3],[12,'hold',2]]){
 item.latestDealPriceEok=price;
 const result=verdict(item);
 assert.equal(result.priceSource,'same_complex');
 assert.equal(result.tone,expected);assert.equal(result.stars,stars);
 assert.match(result.basis,/다른 단지와의 평소 가격 차이를 판단하지 못해/);
 if(expected==='hold') assert.match(result.reason,/같은 단지 거래 기준으로 비싸요/);
}
""")


@pytest.mark.parametrize('source', ['reportPeerState', 'priceComparison.status'])
def test_price_loading_failure_absence_and_recovery_are_distinct(source):
    run("""
const item=base(), original=structuredClone(item.priceComparison);
item.priceComparison={status:'unavailable'};
""" + f"""
for(const status of ['pending','loading','error','unavailable']){{
 item.{source}=status;
 const result=verdict(item);
 assert.equal(result.stars,null);
 assert.equal(result.label,['pending','loading'].includes(status)?'판단 준비 중':'판단 보류');
 if(status==='error') assert.match(result.reason,/불러오지 못해/);
}}
""" + """
item.reportPeerState='ready';item.priceComparison=original;
assert.equal(verdict(item).tone,'yes');assert.equal(verdict(item).stars,4);
""")


def test_top_headline_excludes_same_complex_price_in_all_property_grades():
    run("""
for(const grade of ['good','mixed','weak']) for(const months of [6,12]) for(const price of [8,10,12]) {
 const item=base();item.priceComparison={status:'unavailable'};
 if(grade==='mixed')item.locationScore.parts[1].details[1].score=20;
 if(grade==='weak')for(const p of item.locationScore.parts.slice(0,2))for(const m of p.details)m.score=30;
 item.latestDealPriceEok=price;
 item.valuation={status:'ready',latestTradeExcluded:true,
  fairPrice:{lowEok:9,centerEok:10,highEok:11},dataQuality:{sampleCount:8,periodMonths:months,periodWidened:months>6}};
 const result=verdict(item);
 assert.equal(result.priceSource,'same_complex');
 assert.doesNotMatch(result.reviewHeadline,/같은 단지|단지 내|과거 거래|거래로만|비쌌|저렴|가격.*비교/);
 assert.match(result.reviewHeadline,/입지/);
 assert.equal(result.stars,grade==='weak'||grade==='mixed'&&price===12?2:3);
 assert.equal(result.bandEvidence.position,price===8?'low':price===10?'similar':'high');
 assert.match(result.basis,/같은 단지 최근/);
 assert.match(result.priceTitle,/최근 한 건/);
}
const item=base();item.priceComparison={status:'unavailable'};item.latestDealPriceEok=10;
item.valuation={status:'ready',latestTradeExcluded:true,fairPrice:{lowEok:9,centerEok:10,highEok:11},dataQuality:{sampleCount:8,periodMonths:6}};
item.signals={status:'ok',recentDealCount:2,priorDealCount:10};
assert.match(verdict(item).reviewHeadline,/최근 거래는 크게 줄었어요/);
""")


def test_conflicting_price_bases_keep_their_existing_caution():
    run("""
const item=base();item.valuation={status:'ready',latestTradeExcluded:true,
 fairPrice:{lowEok:9,centerEok:10,highEok:11},dataQuality:{sampleCount:8,periodMonths:6}};
item.latestDealPriceEok=12;
assert.equal(verdict(item).tone,'conditional');
assert.equal(verdict(item).priceDisagreement,true);
assert.equal(verdict(item).reason,"최근 한 건은 단지 내에서 비싸게 거래됐지만, 이 단지의 평균 거래 가격은 비슷한 주변 단지와 비교하면 평소보다 낮아요");
item.latestDealPriceEok=8;item.priceComparison.shiftPp=4;
assert.equal(verdict(item).tone,'conditional');
assert.equal(verdict(item).priceDisagreement,true);
assert.equal(verdict(item).reason,"최근 한 건은 단지 내에서 저렴하게 거래됐지만, 이 단지의 평균 거래 가격은 비슷한 주변 단지와 비교하면 평소보다 높아요");
""")


def test_conflicting_price_headline_omits_same_complex_comparison_without_changing_scores():
    run(r"""
const esc=String, zippickMarketVerdict=()=>({summary:''});
const zippickBuyBandHtml=()=>'', zippickDecisionScoresHtml=()=>'';
const cases=[
 [12,-4,4,'입지와 단지 조건은 좋고, 비슷한 주변 단지와 비교한 평균 거래 가격은 평소보다 낮아요. 매수는 신중히 검토하세요.'],
 [12,0,3,'입지와 단지 조건은 좋고, 비슷한 주변 단지와 비교한 평균 거래 가격은 평소 수준이에요. 매수는 신중히 검토하세요.'],
 [8,4,2,'입지와 단지 조건은 좋지만, 비슷한 주변 단지와 비교한 평균 거래 가격은 평소보다 높아요. 매수는 신중히 검토하세요.'],
];
for(const [latest,shift,priceStars,headline] of cases){
 const item=base();item.latestDealPriceEok=latest;item.priceComparison.shiftPp=shift;
 item.valuation={status:'ready',latestTradeExcluded:true,
  fairPrice:{lowEok:9,centerEok:10,highEok:11},dataQuality:{sampleCount:8,periodMonths:6}};
 const result=verdict(item),html=zippickDecisionHtml(item,result);
 assert.equal(result.priceDisagreement,true);
 assert.equal(result.tone,'conditional');assert.equal(result.stars,3);
 assert.deepEqual(result.scores,{price:priceStars,property:4});
 assert.equal(result.reviewHeadline,headline);
 const renderedHeadline=html.match(/<h3 class="zpr-overall-opinion">(.*?)<\/h3>/s)[1];
 assert.equal(renderedHeadline.replace(/<[^>]+>/g,''),result.insightHeadline.replace(/(?<=\.) 매수는 신중히 검토하세요\.$/,''));
 assert.match(html,/zpr-verdict-tag is-conditional is-graded">[\s\S]*?zpr-verdict-tag-grade">보통<\/span>/);
 assert.doesNotMatch(html,/zpr-overall-score|매수 판단 <b>|<dl|<details/);
 assert.match(html,/zpr-head-inline/);
 assert.ok(html.includes('이 단지의 평균 거래 가격은 비슷한 주변 단지와 비교하면 '+{4:'평소보다 낮아요',3:'평소 수준이에요',2:'평소보다 높아요'}[priceStars]));
 const pricePanel=html.match(/aria-label="가격 요약">(.*?)<\/section>/s)[1];
 assert.doesNotMatch(pricePanel,/최근 거래|최근 한 건|적정했어요/);
 assert.ok(pricePanel.includes(result.peerPriceAssessment.heading));
 assert.doesNotMatch(html,/비교하는 거래가 달라 결과가 다를 수 있어요/);
 assert.doesNotMatch(html,/두 가격 비교 결과가 엇갈려/);
 assert.ok(html.indexOf('zpr-overall-verdict')<html.indexOf('가격 비교 점수'));
 assert.ok(html.indexOf('가격 비교 점수')<html.indexOf('단지 조건 점수'));
}
const old=base();old.latestDealPriceEok=12;
old.valuation={status:'ready',latestTradeExcluded:true,fairPrice:{lowEok:9,centerEok:10,highEok:11},
 dataQuality:{sampleCount:8,periodMonths:12,periodWidened:true}};
Object.assign(old.priceComparison,{scope:'district',region:'남양주시'});
const historical=verdict(old);
assert.equal(historical.stars,3);
assert.doesNotMatch(historical.reviewHeadline,/같은 단지|과거 거래|최근 거래/);
assert.match(historical.reviewHeadline,/남양주시 내 비슷한 단지와 비교한 평균 거래 가격/);
assert.equal(historical.peerPriceAssessment.comparisonLabel,'남양주시 내 비슷한 단지');
assert.match(historical.reason,/단지 내에서 비싸게 거래됐지만/);
assert.equal(historical.bandEvidence.historicalOnly,true);
""", ['zippickDecisionEvidence', 'zippickCommonDecisionHtml','zippickOverallRatingHtml','zippickDecisionHtml',
       'zippickSectionRatingData','zippickSectionRatingHtml'])


def test_sufficient_district_history_can_reach_four_stars_without_hiding_scope():
    run("""
const item=base();Object.assign(item.priceComparison,{scope:'district',region:'남양주시'});
item.priceComparison.peers=[0,1].map(tier=>({tier,lowData:false,transactionCount:12,
 yearlyRatios:{'2023':85,'2024':88,'2025':87}}));
for(const shift of [-4,0,3]){
 item.priceComparison.shiftPp=shift;
 const result=verdict(item);
 assert.equal(result.tone,'yes');assert.equal(result.stars,4);
 assert.equal(result.limitedPrice,true,'the expanded comparison scope remains visible');
 assert.equal(result.priceRatingCapped,false);
 assert.match(result.basis,/자료 적음/);assert.match(result.basis,/남양주시 내 다른 단지/);
 assert.match(result.title,/남양주시 내 비슷한 단지와 비교하면/);
 assert.doesNotMatch(result.reason,/비교할 단지가 부족/);
}
item.priceComparison.shiftPp=3.1;
assert.equal(verdict(item).tone,'conditional');
item.priceComparison.shiftPp=0;item.signals={recentDealCount:4,priorDealCount:10};
assert.equal(verdict(item).tone,'conditional');
""")


@pytest.mark.parametrize('patch', [
    "item.priceComparison.transactionCount=4",
    "item.priceComparison.periodMonths=12",
    "item.priceComparison.conditionsRelaxed=true",
    "item.priceComparison.areaAdjusted=true",
    "item.priceComparison.lowData=true",
    "item.priceComparison.peers[0].tier=2",
    "item.priceComparison.peers[0].lowData=true",
    "item.priceComparison.peers[0].transactionCount=4",
    "delete item.priceComparison.peers[0].yearlyRatios",
    "item.priceComparison.peers[0].yearlyRatios={'2025':90}",
    "item.priceComparison.peers[0].yearlyRatios={'2024':null,'2025':90}",
    "item.priceComparison.peers[0].yearlyRatios={'2024':Infinity,'2025':90}",
    "item.priceComparison.peers[0].yearlyRatios={'2024':0,'2025':90}",
    "item.priceComparison.peers[0].yearlyRatios={'2026':90,'2027':90}",
    "item.priceComparison.peers[0].yearlyRatios={'2019':90,'2020':90}",
])
def test_wider_scope_still_requires_sufficient_unrelaxed_comparison(patch):
    run("""
const item=base();item.priceComparison.scope='district';
item.priceComparison.peers=[0,1].map(tier=>({tier,lowData:false,transactionCount:12,
 yearlyRatios:{'2023':85,'2024':88,'2025':87}}));
assert.equal(verdict(item).tone,'yes');
""" + patch + """;
assert.equal(verdict(item).tone,'conditional');assert.equal(verdict(item).stars,3);
assert.equal(verdict(item).priceRatingCapped,true);
""")


LIVE_CASES = json.loads((Path(__file__).parent / 'fixtures/purchase_verdict_live_20261109.json').read_text())['cases']


@pytest.mark.parametrize('case', LIVE_CASES, ids=[case['request'][0] for case in LIVE_CASES])
def test_observed_apartments_cover_all_five_stars_and_missing_data(case):
    run("const sample=" + json.dumps(case, ensure_ascii=False) + ";" + """
const result=zippickCommonPurchaseVerdict(sample.report,new Date(2026,10,9));
assert.equal(result.tone,sample.expected,JSON.stringify(result));
assert.equal(result.stars,sample.expectedStars);
if(sample.expected==='yes'){
 assert.equal(result.priceRatingCapped,false);
 if(sample.report.priceComparison.scope==='district')assert.ok(result.basis.includes(`${sample.report.priceComparison.region || '같은 지역'} 내 다른 단지`));
 if(result.moderateEvidence)assert.match(result.basis,/자료 적음/);
}
""")


def test_observed_moderate_comparison_uses_available_history_without_overclaiming():
    sample = next(case for case in LIVE_CASES if case['request'][0] == '마포래미안푸르지오2단지')
    run("const item=" + json.dumps(sample['report'], ensure_ascii=False) + ";" + """
const actual=zippickCommonPurchaseVerdict(item,new Date(2026,10,9));
assert.equal(actual.stars,4);
assert.equal(actual.moderateEvidence,true);
assert.equal(actual.priceRatingCapped,false);
assert.match(actual.basis,/자료 적음/);
for(const weaken of [
  item=>item.priceComparison.peers[0].transactionCount=2,
  item=>item.priceComparison.peers[0].yearlyRatios={'2025':95.5},
  item=>item.priceComparison.areaAdjusted=true,
  item=>item.priceComparison.periodMonths=12,
  item=>item.priceComparison.scope='district',
]) {
 const changed=structuredClone(item);weaken(changed);
 const verdict=zippickCommonPurchaseVerdict(changed,new Date(2026,10,9));
 assert.equal(verdict.stars,3,JSON.stringify(verdict));
 assert.equal(verdict.priceRatingCapped,true);
}
item.priceComparison.shiftPp=-11;
assert.equal(zippickCommonPurchaseVerdict(item,new Date(2026,10,9)).stars,4,
  'limited evidence must never earn five stars');
""")


def test_older_large_complex_can_earn_four_only_with_reliable_fair_price():
    run("""
const item=base();item.buildingAge=28;item.priceIdentityVerified=true;
item.locationScore.parts[1].details[0].score=90;
item.locationScore.parts[1].details[1].score=25;
item.priceComparison.shiftPp=0;
item.priceComparison.peers.forEach(peer=>Object.assign(peer,{transactionCount:12,
  yearlyRatios:{'2023':85,'2024':88,'2025':87}}));
const actual=verdict(item);
assert.equal(actual.stars,4);assert.equal(actual.olderLargeCandidate,true);
assert.match(actual.reason,/적정해요.*28년차 연식은 약점/);
assert.match(actual.basis,/단지 규모 90점과 연식 25점/);
item.priceComparison.shiftPp=-4;assert.equal(verdict(item).stars,4);
item.priceComparison.shiftPp=4;assert.equal(verdict(item).stars,2);
item.priceComparison.shiftPp=0;
item.priceComparison.peers[0].transactionCount=2;assert.equal(verdict(item).stars,3);
item.priceComparison.peers[0].transactionCount=12;
item.priceComparison.conditionsRelaxed=true;assert.equal(verdict(item).stars,3);
item.priceComparison.conditionsRelaxed=false;
item.locationScore.parts[1].details[0].score=80;assert.equal(verdict(item).stars,3);
item.locationScore.parts[1].details[0].score=90;
item.locationScore.parts[0].details[0].score=30;assert.equal(verdict(item).stars,3);
item.locationScore.parts[0].details[0].score=80;
item.signals.recentDealCount=5;item.signals.priorDealCount=12;
assert.equal(verdict(item).stars,3);
""")


def test_observed_exceptional_fundamentals_can_earn_five_at_fair_price():
    sample = next(case for case in LIVE_CASES if case['request'][0] == '헬리오시티')
    run("const item=" + json.dumps(sample['report'], ensure_ascii=False) + ";" + """
const observedVerdict=item=>zippickCommonPurchaseVerdict(item,new Date(2026,10,9));
const actual=observedVerdict(item);
assert.equal(actual.stars,5);
assert.equal(actual.label,'우선 검토');
assert.deepEqual(actual.scores,{price:3,property:4.5});
assert.match(actual.reason,/가격이 평소 수준 이하이며 최근 거래도 충분해요/);
assert.match(actual.basis,/최근 6개월 32건.*그 전 6개월 52건보다 줄었어요/);
const fewer=structuredClone(item);fewer.signals.recentDealCount=19;fewer.signals.priorDealCount=30;
assert.equal(observedVerdict(fewer).stars,4);
const sharpDrop=structuredClone(item);sharpDrop.signals.recentDealCount=25;
assert.equal(observedVerdict(sharpDrop).stars,3);
const weakerAccess=structuredClone(item);
weakerAccess.locationScore.parts[0].details[0].score=70;
assert.equal(observedVerdict(weakerAccess).stars,4);
const referenceBand=structuredClone(item);referenceBand.valuation.referenceOnly=true;
assert.equal(observedVerdict(referenceBand).stars,4);
const widerBand=structuredClone(item);widerBand.valuation.dataQuality.periodMonths=12;
assert.equal(observedVerdict(widerBand).stars,4);
""")


EXTREME_FIXTURE = """
function complete(){
 const item=base();item.priceIdentityVerified=true;
 item.priceComparison.peers=[0,1].map(()=>({tier:0,lowData:false,transactionCount:12,
  yearlyRatios:{'2023':85,'2024':88,'2025':87}}));
 item.signals={status:'ok',recentDealCount:12,priorDealCount:12};
 item.valuation={status:'ready',latestTradeExcluded:true,referenceOnly:false,
  fairPrice:{lowEok:9,centerEok:10,highEok:11},dataQuality:{sampleCount:8,periodMonths:6}};
 item.latestDealPriceEok=10;
 return item;
}
function mixed(item){item.locationScore.parts[1].details[1].score=20;return item;}
"""


def test_five_star_candidate_needs_price_advantage_property_and_observed_trades():
    run(EXTREME_FIXTURE + """
const item=complete(), result=verdict(item);
assert.equal(result.stars,5);assert.equal(result.label,'우선 검토');
assert.match(result.reason,/우수.*저렴.*거래도 유지/);
assert.match(result.basis,/입지 80점·단지 80점/);
assert.match(result.basis,/최근 6개월 12건.*그 전 6개월 12건/);
item.signals.score=0;item.signals.momentumPct=-30;
assert.equal(verdict(item).stars,5,'market direction does not replace the observed criteria');
item.policyImpact={cashGapEok:-100};assert.equal(verdict(item).stars,5);
item.priceComparison.shiftPp=-3;assert.equal(verdict(item).stars,4);
item.priceComparison.shiftPp=-3.01;assert.equal(verdict(item).stars,5);
item.signals.recentDealCount=11;assert.equal(verdict(item).stars,4);
item.signals.recentDealCount=5;assert.equal(verdict(item).stars,3);
""")


@pytest.mark.parametrize('patch', [
    "item.priceIdentityVerified=undefined",
    "item.locationScore.parts[0].details[0].status='missing'",
    "item.locationScore.parts[0].details[0].score=69",
    "item.locationScore.parts[0].details[0].score=49;item.locationScore.parts[0].details[1].score=100",
    "item.signals.recentDealCount=null",
    "item.signals.priorDealCount=null",
    "item.signals.recentDealCount=4;item.signals.priorDealCount=4",
    "item.signals.status='error'",
    "item.signals.recentDealCount=Infinity",
    "item.signals.recentDealCount=12.5",
    "delete item.valuation",
    "item.valuation.referenceOnly=true",
    "item.valuation.dataQuality.sampleCount=2",
    "item.valuation.dataQuality.periodMonths=12",
    "item.valuation.dataQuality.periodWidened=true",
    "item.valuation.latestTradeExcluded=false",
    "delete item.priceComparison.peers[0].yearlyRatios",
    "item.priceComparison.peers[0].transactionCount=4",
])
def test_missing_or_weaker_extra_evidence_preserves_four_stars_without_claiming_five(patch):
    run(EXTREME_FIXTURE + "const item=complete();" + patch + ";assert.equal(verdict(item).stars,4);")


def test_five_star_property_and_trade_thresholds_are_inclusive():
    run(EXTREME_FIXTURE + """
const item=complete();
item.locationScore.parts[0].details[0].score=50;
item.locationScore.parts[0].details[1].score=100;
item.locationScore.parts[1].details[0].score=50;
item.locationScore.parts[1].details[1].score=100;
item.signals.recentDealCount=5;item.signals.priorDealCount=5;
assert.equal(verdict(item).stars,5);
item.locationScore.parts[0].details[0].score=49.99;
assert.equal(verdict(item).stars,4);
""")


def test_one_star_distinguishes_large_price_burden_from_ordinary_two_star_caution():
    run(EXTREME_FIXTURE + """
const item=mixed(complete());
item.priceComparison.shiftPp=3;assert.equal(verdict(item).stars,3);
item.priceComparison.shiftPp=3.01;assert.equal(verdict(item).stars,2);
item.priceComparison.shiftPp=10;assert.equal(verdict(item).stars,2);
item.priceComparison.shiftPp=10.01;
assert.equal(verdict(item).stars,1);assert.equal(verdict(item).label,'다른 후보 우선');
assert.match(verdict(item).reason,/가격 부담이 크게/);
assert.match(verdict(item).basis,/10.01포인트.*10포인트/);
item.locationScore.parts[1].details[1].score=80;
assert.equal(verdict(item).stars,3,'good property with expensive price remains a conditional candidate');
""")


def test_one_star_requires_combined_adverse_facts_and_respects_trade_drop_boundary():
    run(EXTREME_FIXTURE + """
const item=mixed(complete());item.priceComparison.shiftPp=4;
item.signals={status:'ok',recentDealCount:5,priorDealCount:10};
assert.equal(verdict(item).stars,2);
item.signals.recentDealCount=4;assert.equal(verdict(item).stars,1);
assert.match(verdict(item).reason,/비싸고.*절반 넘게/);
item.signals.status='error';assert.equal(verdict(item).stars,2);
item.signals={status:'ok',recentDealCount:0,priorDealCount:4};assert.equal(verdict(item).stars,2);
item.signals={status:'ok',recentDealCount:null,priorDealCount:10};assert.equal(verdict(item).stars,2);
for(const part of item.locationScore.parts.slice(0,2)) for(const metric of part.details) metric.score=30;
assert.equal(verdict(item).stars,1);assert.match(verdict(item).reason,/입지와 단지 조건이 모두 아쉽고/);
item.priceComparison.shiftPp=3;assert.equal(verdict(item).stars,2);
""")


@pytest.mark.parametrize('patch', [
    "item.priceIdentityVerified=undefined",
    "item.locationScore.parts[0].details[0].status='missing'",
    "item.priceComparison.lowData=true",
    "item.priceComparison.areaAdjusted=true",
    "item.priceComparison.conditionsRelaxed=true",
    "item.priceComparison.periodWidened=true",
    "item.priceComparison.periodMonths=12",
    "item.priceComparison.transactionCount=4",
    "item.priceComparison.peers[0].lowData=true",
    "item.priceComparison.peers[0].tier=2",
    "item.priceComparison.peers[0].transactionCount=4",
    "item.priceComparison.peers[0].yearlyRatios={'2025':90}",
])
def test_limited_evidence_cannot_escalate_a_caution_to_one_star(patch):
    run(EXTREME_FIXTURE + "const item=mixed(complete());item.priceComparison.shiftPp=11;" + patch + ";assert.equal(verdict(item).stars,2);")


def test_conflicting_price_evidence_and_missing_identity_never_get_extreme_ratings():
    run(EXTREME_FIXTURE + """
const good=complete();good.latestDealPriceEok=12;
assert.equal(verdict(good).stars,3);
const bad=mixed(complete());bad.priceComparison.shiftPp=11;bad.latestDealPriceEok=8;
assert.equal(verdict(bad).stars,3);
for(const item of [good,bad]){
 item.priceIdentityVerified=false;assert.equal(verdict(item).stars,null);
}
const unavailable=complete();delete unavailable.valuation;delete unavailable.priceComparison;
assert.equal(verdict(unavailable).stars,null);
""")


def test_review_grades_and_displayed_score_use_the_same_judgment():
    run(EXTREME_FIXTURE + r"""
const esc=s=>String(s);
const zippickReportTable=(head,rows)=>rows.map(row=>row.join(':')).join('\n');
const samples=[complete(),complete(),complete(),mixed(complete()),mixed(complete())];
samples[1].priceComparison.shiftPp=0;
samples[2].priceComparison.shiftPp=4;
samples[3].priceComparison.shiftPp=4;
samples[4].priceComparison.shiftPp=11;
const headlineByGrade=[/최근 거래도 받쳐줘 먼저 검토할 만해요/, /평소 수준 이하여서 매수를 검토할 만해요/,
 /가격이 비싸서 매수는 신중히 검토하세요/, /단지 조건에 아쉬움이 있고 가격도 비싼 편이에요/,
 /단지 조건에 아쉬움이 있고 가격도 많이 비싸요/];
for(const [index,item] of samples.entries()){
 const result=verdict(item), stars=5-index;
 assert.equal(result.stars,stars);
 const html=zippickOverallRatingHtml(result,result.label);
 assert.match(result.reviewHeadline,headlineByGrade[index]);
 assert.ok(html.includes(`<h3 class="zpr-overall-opinion">${result.insightHeadline.split(/(?<=\.)\s+/)[0]}`));
 assert.ok(html.includes(`zpr-verdict-tag is-${result.tone}`));
 assert.doesNotMatch(html,/zpr-overall-score|매수 판단 <b>/);
 assert.doesNotMatch(html,/zpr-section-stars|★★★★★/);
 const rules=zippickCommonDecisionBasisHtml(result);
 for(const label of ['80점 이상','65~79점','50~64점','50점 미만','평가 보류'])
   assert.ok(rules.includes(label));
 assert.doesNotMatch(rules,/검토 · [1-5]점/);
}
""", ['zippickOverallRatingHtml','zippickCommonDecisionBasisHtml'])


def test_all_complex_titles_include_both_independent_price_judgments():
    run("""
const ownWords=['저렴하게 거래됐','적정한 가격에 거래됐','비싸게 거래됐'];
const peerWords=['평소보다 낮아요','평소 수준이에요','평소보다 높아요'];
for(const grade of ['good','mixed','weak']) for(const drop of [false,true]) {
 for(const [ownIndex,latest] of [8,10,12].entries()) for(const [peerIndex,shift] of [-4,0,4].entries()) {
  const item=base();
  if(grade==='mixed') item.locationScore.parts[1].details[1].score=20;
  if(grade==='weak') for(const p of item.locationScore.parts.slice(0,2)) for(const m of p.details) m.score=30;
  if(drop) item.signals={recentDealCount:4,priorDealCount:12};
  item.latestDealPriceEok=latest;item.priceComparison.shiftPp=shift;
  item.valuation={status:'ready',latestTradeExcluded:true,fairPrice:{lowEok:9,centerEok:10,highEok:11},
   dataQuality:{sampleCount:8,periodMonths:6}};
  const v=verdict(item);
  assert.ok(v.title.includes('최근 한 건은 단지 내에서 '+ownWords[ownIndex]),v.title);
  assert.ok(v.title.startsWith('이 단지의 평균 거래 가격은 비슷한 주변 단지와 비교하면 '+peerWords[peerIndex]),v.title);
  assert.ok(v.reason.length>0);
 }
}
""")


def test_price_titles_do_not_invent_missing_or_mismatched_evidence():
    run("""
const item=base();item.latestDealPriceEok=10;
item.displayAreaLabel='59㎡';item.latestDealExclusiveArea=59.97;
item.valuation={status:'ready',latestTradeExcluded:true,fairPrice:{lowEok:9,centerEok:10,highEok:11},
 dataQuality:{sampleCount:8,periodMonths:6}};
item.valuation.dataQuality={sampleCount:3,periodMonths:24,periodWidened:true};
assert.match(verdict(item).title,/평소보다 낮아요.*최근 한 건은 단지의 과거 거래 기준으로 적정한 가격에 거래됐어요/);
item.valuation.status='loading';
assert.match(verdict(item).title,/평소보다 낮아요.*단지 내 가격을 확인 중이에요/);
item.valuation.status='error';
assert.match(verdict(item).title,/평소보다 낮아요.*단지 내 가격 자료를 불러오지 못했어요/);
item.valuation.status='ready';item.latestDealExclusiveArea=84;
assert.match(verdict(item).title,/평소보다 낮아요.*일치하는 단지 내 비교 가격대를 확인하지 못했어요/);
item.latestDealExclusiveArea=59.97;
for(const [state,word] of [['loading','불러오고 있어요'],['error','불러오지 못했어요'],['unavailable','비교할 자료가 부족해요']]) {
 item.priceComparison={status:state};item.reportPeerState=state;
 const v=verdict(item);
 assert.match(v.title,/^비슷한 주변 단지와 평균 거래 가격을 비교할.*적정한 가격에 거래됐어요/);
 assert.ok(v.title.includes(word),v.title);
 assert.doesNotMatch(v.title,/평소보다 낮아요|평소보다 높아요|평소 수준이에요/);
}
item.priceIdentityVerified=false;
assert.match(verdict(item).title,/단지 일치가 확인되지 않아.*최근 한 건은 이 단지 거래인지 확인되지 않았어요/);
assert.doesNotMatch(verdict(item).title,/적정한 가격|비싸게 거래|저렴하게 거래/);
""")


def test_detailed_decision_preserves_rating_reason_below_price_title():
    run("""
const esc=String,zippickReportTable=(_,rows)=>JSON.stringify(rows);
const item=base();item.signals={recentDealCount:4,priorDealCount:12};
const v=verdict(item);
assert.match(v.title,/비슷한 주변 단지.*최근 한 건/);
assert.match(zippickCommonDecisionBasisHtml(v),/최근 6개월 거래가 직전 6개월 12건에서 4건으로 줄었어요/);
""", ['zippickCommonDecisionBasisHtml'])


def test_peer_price_detail_reuses_verified_price_evidence():
    run("""
const esc=String;
const item=base();
Object.assign(item.priceComparison,{position:'high',peerAveragePriceEok:9.8,differencePct:2.1,
 currentGapPct:2.1,usualGapPct:6.2,yearlyGaps:[{year:2025,gapPct:6.2}]});
item.priceComparison.peers.forEach(peer=>Object.assign(peer,{name:'비교 단지',averagePriceEok:9.8}));
const render=()=>{const result=verdict(item);return zippickPriceEvidenceHtml(item,result.peerPriceAssessment);};
assert.match(render(),/평소보다 낮아요/);
assert.match(render(),/평소 → 지금/);
assert.doesNotMatch(render(),/평소보다 높아요/);
item.priceComparison.peers.pop();
item.priceComparison.method="simple";
assert.equal(verdict(item).scores.price,null);
assert.match(render(),/<h5>[^<]*비슷해요.*평소보다 싼지 비싼지는 자료가 부족해/);
assert.match(render(),/<p class="zpr-price-subtitle">[^<]*2[.]1%/);
assert.match(render(),/zpr-price-years is-high is-single/);
assert.doesNotMatch(render(),/평소 → 지금|zpr-price-years-usual|평소 가격 차이를 감안하면/);
item.priceComparison.throughMonth='2025-11';item.priceComparison.periodMonths=24;
assert.match(render(),/과거 평균 거래 가격은/);
assert.match(render(),/zpr-price-peer-table/);
assert.match(render(),/최근 24개월 평균 거래 가격/);
assert.match(render(),/비교 기간의 가격 차이/);
assert.doesNotMatch(render(),/이 단지가 지금/);
assert.equal(verdict(item).scores.price,null);
""", ['candidateDisplayName','zippickPriceGapSentence','zippickPriceSelectionTier',
       'zippickPriceEvidenceHtml','zippickPriceComparisonHtml'])


def test_own_price_detail_uses_the_same_bound_trade_and_sample():
    run(r"""
const esc=String, transactionMoney=String;
const zippickBandTradeHistoryHtml=()=>'', candidateTrendPanelHtml=()=>'',
 zippickBuyBandPriorTrades=()=>({}), zippickBuyBandResultHtml=()=>'';
const item=base();
item.areaLabel='59㎡';item.latestDealPriceEok=10;item.latestDealExclusiveArea=59.8;
item.latestDealDate='2026-10-12';item.latestDealFloor=7;
item.priceComparison={status:'unavailable'};
item.valuation={status:'ready',latestTradeExcluded:true,areaLabel:'59㎡',
 fairPrice:{lowEok:9,centerEok:10,highEok:11},dataQuality:{sampleCount:6,periodMonths:6},
 evaluatedTrade:{dealAmountEok:10,exclusiveArea:59.8,dealDate:'2026-10-12',floor:7}};
const render=()=>zippickNumberSteps(zippickBuyBandHtml(item,verdict(item)) +
  '<span class="zpr-kicker" data-zpr-step="가격 비교"></span>',item,verdict(item).scores);
assert.equal(verdict(item).priceSource,'same_complex');
assert.match(render(),/같은 평형 실거래가와 비교해 적정한 수준이에요/);
for (const [price, points] of [[8.99,4],[9,3],[11,3],[11.01,2]]) {
  item.latestDealPriceEok=price; item.valuation.evaluatedTrade.dealAmountEok=price;
  const html=render();
  assert.match(html,/1\. 같은 단지 실거래 비교[\s\S]*같은 단지 실거래 비교 별점 /);
  assert.ok(html.includes(`같은 단지 실거래 비교 별점 ${points}.0/5`));
  assert.match(html,/2\. 가격 비교/);
  assert.match(html,/<span class="zpr-buy-band-reference">최신 거래 · 비교 6건<\/span>/);
}
item.latestDealPriceEok=10; item.valuation.evaluatedTrade.dealAmountEok=10;
item.valuation.evaluatedTrade.dealDate='2026-09-30';
assert.equal(verdict(item).price,'missing');
assert.match(render(),/일치하는 단지 내 비교 가격대를 확인하지 못했어요/);
assert.doesNotMatch(render(),/zpr-buy-band-result|확인 중<\/span>/);
item.valuation.evaluatedTrade.dealDate=item.latestDealDate;
item.valuation.dataQuality.sampleCount=2;
assert.equal(verdict(item).price,'missing');
assert.match(render(),/판단할 자료가 부족해요/);
assert.doesNotMatch(render(),/zpr-buy-band-result|같은 단지 실거래 비교 별점 [234]/);
assert.match(render(),/1\. 같은 단지 실거래 비교[\s\S]*별점 보류[\s\S]*2\. 가격 비교/);
""", ['zippickPriceCheckBasis','reportTrendContentHtml','zippickBuyBandHtml','zippickBuyBandPeakText',
      'zippickNumberSteps','zippickSectionRatingData','zippickSectionRatingHtml'])


def test_score_sheet_keeps_the_report_snapshot_and_ignores_an_older_response():
    run("""
let locationScoreSheetRequest=0, locationScoreReturnFocus=null;
const requests=[];
const getJson=()=>new Promise(resolve=>requests.push(resolve));
const locationScoreNeedsRefresh=()=>true;
const locationScoreRefreshPayload=item=>item;
const locationScoreSheet={hidden:true,setAttribute(){},querySelector(){return null}};
const locationScoreTitle={}, locationScoreContent={};
const syncCandidateDetailScrollLock=()=>{}, requestAnimationFrame=()=>{};
const document={activeElement:null};
const candidateIdentityKey=item=>item.name+'|'+item.areaLabel;
const zippickReportAreaKey=item=>candidateIdentityKey(item);
const sameCandidateScoreIdentity=(a,b)=>candidateIdentityKey(a)===candidateIdentityKey(b);
const repaintCandidateScoreBadges=()=>{},syncCandidateReportScores=()=>{};
const candidateRowsForLookup=()=>[];
const locationScoreSheetHtml=item=>String(item.locationScore.score);
const candidateLegacySignalReportHtml=item=>String(item.signals.score);
const first={name:'A',areaLabel:'59㎡',locationScore:{score:50}};
const second={name:'A',areaLabel:'84㎡',locationScore:{score:74},signals:{score:59}};
const button={};
const event=selector=>({target:{closest:value=>value===selector ? button : null},stopPropagation(){}});
(async()=>{
  openLocationScoreSheet(first);
  assert.equal(requests.length,1);
  assert.equal(handleZippickReportScoreClick(event('[data-location-score-open]'),second),true);
  assert.equal(locationScoreContent.innerHTML,'74');
  assert.equal(requests.length,1);
  requests[0]({candidate:{locationScore:{score:22}}});
  await Promise.resolve();
  assert.equal(locationScoreContent.innerHTML,'74');
  assert.equal(handleZippickReportScoreClick(event('[data-flow-score-open]'),second),true);
  assert.equal(locationScoreContent.innerHTML,'59');
})().catch(error=>{console.error(error);process.exitCode=1;});
""", ['candidateDisplayName','openLocationScoreSheet','openFlowScoreSheet',
       'refreshLocationScoreSheet','handleZippickReportScoreClick'])


def test_single_trade_comparison_shows_section_stars_without_changing_the_overall_score():
    run(r'''
const esc=String, candidateDisplayName=item=>item.name;
const item=base();item.name='확인대상';
Object.assign(item.priceComparison,{scope:'district',region:'강남구',method:'simple',
  throughMonth:'2026-02',periodMonths:12,periodWidened:true,periodWidenedReason:'peer_evidence',
  areaLabel:'84㎡',transactionCount:1,averagePriceEok:10,peerAveragePriceEok:12.5,differencePct:-20,
  peers:[{name:'실제비교단지',legalDong:'논현동',region:'강남구',tier:1,transactionCount:2,
    latestDealDate:'2026-08-10',averagePriceEok:12.5,households:500,approvalYear:2000,distanceMeters:1500}]});
const v=verdict(item);
assert.equal(v.scores.price,null);
assert.equal(v.scores.peerReference,4);
assert.equal(v.peerPriceAssessment.ready,true);
assert.match(v.peerPriceAssessment.heading,/이번 거래 가격은 .*실제비교단지보다 많이 낮았어요[.] 평소보다 싼지는 알 수 없어요/);
const section=zippickNumberSteps(zippickPriceEvidenceHtml(item,v.peerPriceAssessment),item,v.scores);
assert.match(section,/가격 비교 참고 별점 4[.]0\/5/);
assert.match(section,/자료 적음/);
assert.match(section,/비교 단지보다 20% 쌌어요[.] 최근 12개월 거래 1건으로 비교했어요/);
item.priceComparison.usualGapReference={usualGapPct:-20,currentGapPct:-20,shiftPp:0,peerCount:1};
const usual=verdict(item);
assert.match(usual.peerPriceAssessment.heading,/이번 거래는 평소 수준이에요/);
assert.equal(usual.scores.peerReference,3);
assert.equal(usual.scores.price,null);
const usualSection=zippickPriceEvidenceHtml(item,usual.peerPriceAssessment);
assert.match(usualSection,/과거 거래를 비교할 수 있는 단지 1곳 기준/);
assert.match(usualSection,/평소에는 비교 단지보다 20% 쌌어요/);
assert.match(usualSection,/zpr-price-years-labels/);
delete item.priceComparison.usualGapReference;
assert.doesNotMatch(section,/과거 거래 가격 · 참고 비교/);
assert.doesNotMatch(v.priceTitle,/평균 거래 가격을 비교할 자료가 부족해요/);
const table=zippickPriceComparisonHtml(item,v.peerPriceAssessment);
for(const evidence of ['실제비교단지','12.5억','최근 2건','마지막 거래 2026-08-10','최근 12개월','비교 기간의 가격 차이']) assert.ok(table.includes(evidence),evidence);
assert.match(table,/참고 별점은 종합판정에 넣지 않아요/);
const chart=table.split('<table')[0];
assert.match(chart,/role="img" aria-label="최근 12개월 참고 이 단지의 가격 차이 · 가격이 같은 기준, 실제비교단지 20% 쌈"/);
item.priceComparison.peers[0].diffPct=74.98;
item.priceComparison.differencePct=-42.8;
const singlePeerComparison=zippickPriceComparisonHtml(item,verdict(item).peerPriceAssessment);
assert.match(singlePeerComparison,/실제비교단지 42\.8% 쌈"/);
assert.match(singlePeerComparison,/<td>42\.8% 쌈<\/td>/);
assert.doesNotMatch(singlePeerComparison,/42\.9%/);
delete item.priceComparison.peers[0].diffPct;
assert.doesNotMatch(chart,/zpr-price-years-usual|지금/);
item.priceComparison.differencePct=8.6;
const higher=zippickPriceComparisonHtml(item,verdict(item).peerPriceAssessment).split('<table')[0];
assert.match(higher,/is-high is-single/);
assert.match(higher,/실제비교단지 8\.6% 비쌈/);
assert.equal(verdict(item).scores.peerReference,2);
assert.equal(verdict(item).scores.price,null);
item.priceComparison.differencePct=5;
assert.equal(verdict(item).scores.peerReference,3);
const actualPeers = item.priceComparison.peers;
item.priceComparison.peers = [
  {...actualPeers[0], diffPct:25},
  {name:'둘째 단지', averagePriceEok:8, diffPct:-20},
  {name:'셋째 단지', averagePriceEok:20, diffPct:100},
  {name:'넷째 단지', averagePriceEok:10, diffPct:0},
];
item.priceComparison.differencePct=-20.8;
const manyPeers = zippickPriceComparisonHtml(item,verdict(item).peerPriceAssessment);
const [plot, peerTable] = manyPeers.split('<table');
assert.equal((plot.match(/class="zpr-price-years-col/g)||[]).length,5);
for (const datum of ['실제비교단지 20% 쌈','둘째 단지 25% 비쌈','셋째 단지 50% 쌈','넷째 단지 비슷','비교 단지 평균 20.8% 쌈'])
  assert.ok(plot.includes(datum),datum);
for (const datum of ['실제비교단지','둘째 단지','셋째 단지','넷째 단지','20% 쌈','25% 비쌈','50% 쌈'])
  assert.ok(peerTable.includes(datum),datum);
item.priceComparison.peers=actualPeers;
item.priceComparison.differencePct=5;
item.priceComparison.throughMonth='2026-10';
assert.match(verdict(item).peerPriceAssessment.heading,/이번 거래 가격은 .*비슷해요/);
assert.equal(verdict(item).scores.price,null);
for(const invalid of ['2027-01','2026-99','']) {
 item.priceComparison.throughMonth=invalid;
 assert.equal(verdict(item).peerPriceAssessment.ready,false);
 assert.equal(verdict(item).scores.peerReference,undefined);
}
item.priceComparison.throughMonth='2026-10';item.reportPeerState='error';
assert.equal(verdict(item).peerPriceAssessment.ready,false);
''', ['zippickPriceComparisonHtml','zippickPriceSelectionTier','zippickPriceEvidenceHtml','zippickPriceGapSentence',
      'zippickNumberSteps','zippickSectionRatingData','zippickSectionRatingHtml'])


def test_past_comparison_preserves_verified_year_bars_and_all_peer_rows():
    run(r'''
const esc=String, candidateDisplayName=item=>item.name;
const item=base();item.name='대상 단지';
Object.assign(item.priceComparison,{method:'usual_gap',throughMonth:'2026-04',recentTransactionCount:0,
  periodMonths:12,transactionCount:9,averagePriceEok:8.35,peerAveragePriceEok:7.69,
  differencePct:8.6,currentGapPct:11.2,usualGapPct:15.2,shiftPp:-4,position:'low',
  yearlyGaps:[{year:2023,gapPct:12.3,lowData:true},{year:2024,gapPct:15.2},{year:2025,gapPct:18}],
  peers:[{name:'가 단지',currentRatio:108.8,usualRatio:112.3,averagePriceEok:9.2},
    {name:'나 단지',currentRatio:136.6,usualRatio:139,averagePriceEok:6.3},
    {name:'다 단지',currentRatio:110.5,usualRatio:104.5,averagePriceEok:7.6}]});
const v=verdict(item);
assert.equal(v.peerPriceAssessment.method,'usual_gap');
assert.equal(v.peerPriceAssessment.referencePast,true);
assert.equal(v.scores.price,null);
assert.match(v.priceTitle,/과거 평균 거래 가격은 비슷한 주변 단지와 비교하면 평소보다 낮았어요/);
assert.equal(zippickPriceGapSentence({...item.priceComparison,referencePast:true}),
  '평소에는 비교 단지보다 15.2% 비쌌어요. 최근 12개월 거래로는 11.2% 비쌌어요.');
assert.equal(v.scores.peerReference,4);
for (const [position, word] of [['similar','평소 수준이었어요'],['high','평소보다 높았어요']]) {
  item.priceComparison.position=position;
  assert.ok(verdict(item).peerPriceAssessment.heading.endsWith(word));
}
item.priceComparison.position='low';
const html=zippickPriceComparisonHtml(item,v.peerPriceAssessment);
const chart=html.split('<table')[0];
assert.match(chart,/23년 12\.3% 비쌈, 24년 15\.2% 비쌈, 25년 18% 비쌈, 최근 12개월 · 참고 11\.2% 비쌈/);
assert.match(chart,/zpr-price-years-usual/);
assert.match(chart,/<span>→ 12개월 참고 <strong>11.2% 비쌈<\/strong><\/span>/);
assert.doesNotMatch(chart,/지금/);
assert.match(html,/평소 → 비교 기간/);
for(const name of ['가 단지','나 단지','다 단지']) assert.ok(html.includes(name),name);
item.priceComparison.peers = [item.priceComparison.peers[0]];
item.priceComparison.currentGapPct = 8.8;
item.priceComparison.usualGapPct = 12.3;
const singlePeer=verdict(item);
assert.equal(singlePeer.scores.price,null);
assert.equal(singlePeer.peerPriceAssessment.method,'usual_gap');
const onePeerHtml=zippickPriceComparisonHtml(item,singlePeer.peerPriceAssessment);
assert.match(onePeerHtml,/23년 12\.3% 비쌈/);
assert.match(onePeerHtml,/12개월 · 참고 8\.8% 비쌈/);
assert.match(onePeerHtml,/<th scope="row">가 단지/);
assert.doesNotMatch(onePeerHtml,/<th scope="row">나 단지/);
''', ['zippickPriceComparisonHtml','zippickPriceSelectionTier','zippickPriceGapSentence'])


def test_six_month_boundary_and_reference_trades_do_not_change_the_score():
    run(r'''
const item=base();
item.areaLabel='84㎡';
Object.assign(item.priceComparison,{transactionCount:2,recentTransactionCount:2,throughMonth:'2026-05'});
assert.equal(verdict(item).scores.price,4);
item.priceComparison.throughMonth='2026-04';
item.priceComparison.recentTransactionCount=0;
item.latestTrade={dealDate:'2026-04-30',dealAmountEok:9,exclusiveArea:84.97,floor:7};
assert.equal(verdict(item).scores.price,null);
assert.equal(verdict(item).stars,null);
assert.match(verdict(item).reviewHeadline,/이 평형은 최근 거래가 적어 가격을 판단하기 어려워요/);
assert.deepEqual(verdict(item).peerPriceAssessment.lastTradeReference,{date:'2026-04-30',price:9});
Object.assign(item.priceComparison,{periodMonths:12,transactionCount:8,recentTransactionCount:1,throughMonth:'2026-05',
 recentSingleComparison:{dealDate:'2026-05-01',priceEok:11,differencePct:5,peers:[{tier:0,transactionCount:3,averagePriceEok:10.4762}]}});
item.latestTrade={dealDate:'2026-05-01',dealAmountEok:11,exclusiveArea:84.97,floor:7};
assert.equal(verdict(item).scores.price,3);
assert.equal(verdict(item).scores.priceReference,true);
assert.equal(verdict(item).stars,3);
for(const [gap,score] of [[-6,4],[-5,3],[5,3],[6.5,2]]) {
 item.priceComparison.recentSingleComparison.differencePct=gap;
 assert.equal(verdict(item).scores.price,score);
 assert.equal(verdict(item).tone,'conditional');
}
assert.match(verdict(item).priceTitle,/평균보다 약간 높아요/);
assert.doesNotMatch(verdict(item).priceTitle,/6[.]5%/);
item.priceComparison.recentSingleComparison.differencePct=5;
assert.match(verdict(item).priceTitle,/가격은 주변 비슷한 단지 평균과 비슷해요\. 최근 거래가 적어 참고로만 봐 주세요/);
assert.match(verdict(item).reviewHeadline,/단지 조건은 좋고, 비교 가격은 비슷한 수준이에요/);
const official=zippickDevelopmentVerdictCopy(item,verdict(item),{
 progress:{text:'재건축 조합이 설립됐어요',active:true}});
assert.match(official.reviewHeadline,/최근 거래가 적어 참고로만 봐 주세요/);
assert.match(official.reviewHeadline,/재건축 조합이 설립됐어요/);
assert.doesNotMatch(official.reviewHeadline,/평균 거래 가격은 평소보다/);
item.valuation={status:'ready',latestTradeExcluded:true,
  fairPrice:{lowEok:9,centerEok:10,highEok:11},dataQuality:{sampleCount:8,periodMonths:6}};
const both=verdict(item);
assert.equal(both.bandEvidence.ready,true);
assert.equal(both.priceSource,'single_trade');
assert.match(both.referencePriceSummary,/평균과 비슷해요.*최근 거래가 적어/);
item.latestTrade.exclusiveArea=109.5;
assert.equal(verdict(item).scores.price,null);
item.latestTrade.exclusiveArea=84.97;
item.priceIdentityVerified=false;
assert.equal(verdict(item).scores.price,null);
item.priceIdentityVerified=true;
item.priceComparison.recentSingleComparison.peers[0].transactionCount=1;
assert.equal(verdict(item).scores.price,null);
delete item.priceComparison.recentSingleComparison;
item.latestTrade.exclusiveArea=109.5;
assert.doesNotMatch(verdict(item).reviewHeadline,/11억/);
''')


def test_reference_peers_never_fabricate_target_price_or_stars():
    run(r'''
const esc=String,candidateDisplayName=item=>item.name;
const item=base();item.name='대상';
item.priceComparison={status:'reference_only',method:'peer_reference',referenceReason:'missing_target_trades',
 region:'강남구',periodMonths:24,peers:[{name:'실제참고단지',region:'강남구',legalDong:'도곡동',exclusiveArea:84.98,
 averagePriceEok:10,transactionCount:2,latestDealDate:'2026-08-11'}]};
const result=verdict(item);
assert.equal(result.scores.price,null);assert.equal(result.stars,null);
assert.equal(result.scores.peerReference,undefined);
assert.equal(result.peerPriceAssessment.ready,true);assert.equal(result.peerPriceAssessment.referenceOnly,true);
assert.match(result.priceTitle,/최근 거래가 없어 비교 단지의 실거래를 참고/);
const html=zippickPriceEvidenceHtml(item,result.peerPriceAssessment);
for(const evidence of ['실제참고단지','84.98㎡','10억','마지막 거래 2026-08-11','참고 단지 실거래','가격 별점에는 넣지 않아요']) assert.ok(html.includes(evidence),evidence);
assert.doesNotMatch(html,/이 단지가 지금|이 단지가 평소|NaN|undefined/);
assert.equal(zippickPriceAssessment(item).referenceOnly,true);
item.priceComparison.referenceReason='different_area';
assert.match(verdict(item).priceTitle,/다른 크기의 참고 단지/);
assert.match(zippickPriceEvidenceHtml(item,verdict(item).peerPriceAssessment),/최대 25%/);
item.priceIdentityVerified=false;assert.equal(verdict(item).peerPriceAssessment.ready,false);
assert.equal(zippickPriceAssessment(item).ready,undefined);
''', ['zippickPriceEvidenceHtml','zippickPriceComparisonHtml','zippickPriceSelectionTier','zippickPriceGapSentence','zippickPriceAssessment','zippickHasPriceComparison','zippickPriceHeading','zippickPricePeerLabel'])


def test_insight_title_combines_living_conditions_price_and_purchase_conclusion():
    run(r'''
const item=base();
assert.match(verdict(item).insightHeadline,/살기 좋은 단지이고 가격도 괜찮아, 매수를 검토할 만해요/);
item.priceComparison.shiftPp=4;
assert.match(verdict(item).insightHeadline,/살기 좋은 단지지만, 가격은 비싼 편이에요\. 매수는 신중히 검토하세요/);
item.locationScore.parts[1].details.forEach(metric=>metric.score=40);
assert.match(verdict(item).insightHeadline,/가격이 비싸고 거주 여건도 아쉬워요\. 매수는 미루는 편이 좋아요/);
const v=verdict(item);
const stage=zippickPurchaseInsightHeadline(v,{progress:{text:'정비구역이 지정됐어요'}});
assert.match(stage,/정비구역이 지정됐어요/);
assert.doesNotMatch(stage,/undefined|NaN/);
''')


def test_older_home_title_uses_selected_area_and_verified_renewal_evidence():
    run(r"""
const zippickReportFinance=()=>({}), zippickSectionRatingData=()=>({ratio:.8});
const zippickLifestyleChangeRatingView=()=>({state:'scored',points:4});
const zippickOwnDevelopmentModel=()=>null, zippickDevelopmentPolicyKind=()=>'';
const regulatory={statutoryAssessment:{status:'review',preliminaryReview:{kind:'comparison',
  verdict:{referencePoints:1,currentFar:290,targetFar:306}}},remodelingAssessment:{stars:3}};
const item={...base(),apartmentId:'1',buildingAge:23,areaLabel:'전용 84.32㎡',priceIdentityVerified:true,
  reconstructionConditions:{version:'reconstruction-conditions-v1',apartmentId:'1',
    aiReview:{regulatoryComparison:regulatory}},
  signals:{status:'ok',comparisonBasis:{areaLabel:'전용 84.32㎡'},momentumBandMatched:true,
    momentumPct:3.2,districtRelativePct:-2.3,priorDealCount:6,recentDealCount:9}};
item.locationScore.score=90;
item.locationScore.parts[1].details[1].score=46;
const inputs={...verdict({...item,reconstructionConditions:null}),bandEvidence:{ready:true,position:'similar'}};
const heading=()=>{
  const result=zippickWeightedPurchaseVerdict(item,inputs);
  assert.equal(result.purchaseAssessment.score,90);
  assert.equal(result.label,'매우 좋음');
  assert.ok(result.insightHeadline.split(/(?<=\.)\s+/).length<=2);
  return result.insightHeadline;
};
assert.match(heading(),/예비평가상 재건축 여력은 작아요.*덜 올랐어요/);
assert.doesNotMatch(heading(),/추가 상승|가격 상승을 기대/);
item.signals.comparisonBasis.areaLabel='전용 59㎡';
assert.doesNotMatch(heading(),/덜 올랐어요|추가 상승/);
item.signals.comparisonBasis.areaLabel=item.areaLabel;
item.signals.status='error';
assert.doesNotMatch(heading(),/거래가 적어|추가 상승/);
item.signals.status='insufficient';
assert.match(heading(),/거래가 적어 가격 흐름을 판단하기 어려워요/);
assert.deepEqual(zippickOlderHomeHeadline(item,inputs,'리모델링 사업계획이 승인됐어요','좋음'),
  ['리모델링 사업계획이 승인됐어요','최근 거래가 적어 가격 흐름을 판단하기 어려워요']);
item.signals.status='ok';
regulatory.statutoryAssessment={status:'ready',stars:1};
const originalSignals={...item.signals};
Object.assign(item.signals,{momentumPct:5,districtRelativePct:-2});
assert.deepEqual(zippickOlderHomeHeadline(item,inputs,'','좋음'),
  ['살기 좋은 단지지만 재건축 여력은 작아요','최근 반년 가격은 같은 구 대표 단지보다 덜 올랐어요']);
assert.match(heading(),/재건축 여력은 작아요[.] 최근 반년 가격은 같은 구 대표 단지보다 덜 올랐어요[.]/);
for(const momentumPct of [-3,0]){
  item.signals.momentumPct=momentumPct;
  const title=zippickOlderHomeHeadline(item,inputs,'','보통').join(' ');
  assert.match(title,/입지는 좋지만 재건축 여력은 작아요 최근 반년 가격 변동률은 같은 구 대표 단지보다 낮았어요/);
  assert.doesNotMatch(title,/올랐어요|추가 상승/);
}
item.signals=originalSignals;
for(const [stars,expected] of [[3,'보통이에요'],[4,'커요']]){
  regulatory.statutoryAssessment.stars=stars;
  const title=zippickOlderHomeHeadline(item,{...inputs,price:'high'},'','좋음');
  assert.deepEqual(title,['비슷한 단지와 비교해 가격 부담이 커요','재건축 여력은 '+expected]);
}
regulatory.statutoryAssessment.stars=1;
regulatory.remodelingAssessment.stars=4;
item.signals.districtRelativePct=-.5;
assert.match(heading(),/실거주로 검토할 만해요.*리모델링 여력은 커요/);
item.valuation={tradeReview:{hold:true,gap:-35.78}};
assert.match(heading(),/한 건이 유난히 싸서/);
delete item.valuation;
inputs.tradeDrop=true;
inputs.price='similar';
item.signals.districtRelativePct=5;
assert.match(heading(),/더 올랐어요.*절반 넘게 줄었어요/);
inputs.price='high';
assert.match(heading(),/가격 부담이 크고 재건축 여력도 작아요/);
inputs.price='low';
inputs.tradeDrop=false;
regulatory.statutoryAssessment.stars=4;
assert.match(heading(),/재건축 여력도 커요/);
regulatory.sourceState='connection_error';
assert.doesNotMatch(heading(),/재건축 여력/);
delete regulatory.sourceState;
item.reconstructionConditions.apartmentId='2';
assert.doesNotMatch(heading(),/재건축 여력/);
""", ['zippickPurchaseGrade','zippickWeightedPurchaseVerdict','zippickTradeDeclineContinued',
      'zippickRenewalDirectionHeadline'])


def test_weighted_report_verdict_combines_prices_uses_measured_groups_and_checks_cash():
    run(r"""
const ratings={'업무지구 이동시간':.6,'최근 시장 흐름':.8,'하락기 거래':.7};
const zippickSectionRatingData=(_item,label)=>ratings[label]==null?null:{ratio:ratings[label]};
let lifestyle={state:'scored', points:4};
const zippickLifestyleChangeRatingView=()=>lifestyle;
let stage={state:'ready',points:3};
const zippickDevelopmentRatingView=()=>stage;
const zippickOwnDevelopmentModel=item=>item.own;
const zippickDevelopmentPolicyKind=()=> 'reconstruction';
let cash=NaN, required=NaN;
const zippickReportFinance=()=>({cash,required});
const esc=String, transactionMoney=value=>`${value}억 원`;
const item={apartmentId:'1',locationScore:{score:79},own:{status:'confirmed',projects:[{stageLabel:'조합설립인가',
  sourceUrl:'https://www.songpa.go.kr/test'}],rating:{sourceStage:'조합설립인가'}},
  reconstructionConditions:{version:'reconstruction-conditions-v1',apartmentId:'1',statutoryAssessment:{status:'ready',basis:'national_residential_maximum',
  scope:'whole_site',stars:4,differencePp:70}}};
const inputs={common:true, scores:{price:4,property:4}, price:'low', priceSource:'usual_gap',
  bandEvidence:{ready:true,position:'similar'}, priceSummary:'평소보다 저렴해요'};
const weighted=()=>{
  const v=zippickWeightedPurchaseVerdict(item,inputs);
  assert.ok(v.insightHeadline.split(/(?<=[.!?。])\s+/).length <= 2,v.insightHeadline);
  return v;
};
let v=weighted();
assert.deepEqual(v.purchaseAssessment.breakdown.map(row=>row.points),[30.4,22.8,15.2,8]);
inputs.limitedPrice=true;
assert.match(weighted().purchaseAssessment.priceBasis,/67%.*33%/);
assert.equal(weighted().purchaseAssessment.breakdown[0].stars,3.7);
delete inputs.limitedPrice;
inputs.bandEvidence.limitation='자료 적음';
assert.match(weighted().purchaseAssessment.priceBasis,/89%.*11%/);
delete inputs.bandEvidence.limitation;
item.signals={sampleConfidence:'low'};
ratings['하락기 거래']=.3;
assert.equal(weighted().purchaseAssessment.breakdown[2].stars,2.6);
delete item.signals;
ratings['하락기 거래']=1;
delete ratings['최근 시장 흐름'];
assert.equal(weighted().label,'좋음');
assert.equal(weighted().purchaseAssessment.breakdown[2].stars,5);
assert.equal(weighted().purchaseAssessment.score,79);
for (const compact of [true,false]) {
  assert.match(zippickOverallRatingHtml(weighted(),weighted().label,compact),/zpr-verdict-tag-grade">좋음</);
}
ratings['최근 시장 흐름']=.8;
ratings['하락기 거래']=.7;
const mixed=zippickWeightedPurchaseVerdict(item,{...inputs, scores:{price:1,property:4},
  price:'high',limitedPrice:true,tradeDrop:true,bandEvidence:{ready:true,position:'similar',limitation:'자료 적음'}});
assert.equal(mixed.purchaseAssessment.score,79);
assert.match(zippickOverallRatingHtml(mixed,mixed.label,true),/zpr-verdict-tag-grade">좋음</);
assert.equal(v.purchaseAssessment.score,79);
assert.match(v.purchaseAssessment.projectReason.label,/재건축 진행/);
assert.match(v.insightHeadline,/조합 설립/);
assert.match(v.purchaseAssessment.projectReason.copy,/사업성은 좋아요/);
assert.match(v.insightHeadline,/^재건축 조합 설립이 승인됐어요[.] 주변 단지와 비교한 평균 거래 가격은 평소보다 싼 편이고, 최근 거래는 같은 단지의 비슷한 집과 비교해 적정한 가격이었어요[.]$/);
const assessed = item.reconstructionConditions, confirmedProject = item.own;
delete item.reconstructionConditions;
stage={state:'ready',points:1};
v=weighted();
assert.match(v.insightHeadline,/^재건축 조합 설립이 승인됐어요[.] .*평소보다 싼 편/);
assert.match(v.purchaseAssessment.projectReason.copy,/아직 초기라/);
item.reconstructionConditions=assessed;
stage={state:'ready',points:3};
v=weighted();
assert.equal(v.label,'좋음');
assert.match(zippickOverallRatingHtml(v,v.label),/매수 여건[\s\S]*?좋음[\s\S]*?79점/);
cash=5;required=5.5;
v=weighted();
assert.equal(v.purchaseAssessment.score,79);
assert.equal(v.label,'좋음');
assert.equal(v.purchaseAssessment.cashShortfall,0.5);
assert.match(zippickOverallRatingHtml(v,v.label),/좋음[\s\S]*?79점[\s\S]*?재건축 조합 설립이 승인됐어요/);
assert.match(v.purchaseAssessment.reason,/79점.*좋음/);
cash=NaN;required=NaN;
inputs.bandEvidence.historicalOnly=true;
assert.equal(weighted().purchaseAssessment.breakdown[0].points,32);
inputs.scores.price=null;
assert.equal(weighted().purchaseAssessment.score,79);
assert.equal(weighted().label,'좋음');
inputs.scores.price=4;
lifestyle={state:'partial',points:4};
delete item.own; delete item.reconstructionConditions;
delete ratings['하락기 거래']; delete ratings['최근 시장 흐름'];
v=weighted();
assert.deepEqual(v.purchaseAssessment.breakdown.map(row=>row.points),[32,22.8,null,null]);
assert.equal(v.purchaseAssessment.possible,70);
assert.equal(v.label,'좋음');
assert.match(zippickPurchaseDataNote(item,v).detail,/최근 시장 흐름/);
inputs.scores.property=3.9;
assert.doesNotMatch(weighted().insightHeadline,/단지 조건은 보통이에요/);
lifestyle={state:'scored',points:4};
ratings['최근 시장 흐름']=.8; ratings['하락기 거래']=.7;
inputs.scores.price=2;
inputs.price='high';
inputs.property={grade:'mixed', access:80, metrics:[{key:'age',score:40}]};
item.buildingAge=26;
item.priceComparison={shiftPp:3.2};
assert.match(weighted().insightHeadline,/^주변 단지와 비교한 평균 거래 가격은 평소보다 조금 비싼 편이에요[.] 입지는 좋고, 건물은 오래된 아파트예요/);
item.priceComparison.shiftPp=6;
assert.match(weighted().insightHeadline,/조금 비싼 편/);
item.priceComparison.shiftPp=6.1;
assert.match(weighted().insightHeadline,/많이 비싼 편/);
item.buildingAge=33;
const beforeRenewalCopy=weighted();
assert.match(beforeRenewalCopy.insightHeadline,/오래된 아파트예요/);
const regulatory={statutoryAssessment:{status:'ready',stars:4},remodelingAssessment:{stars:3}};
item.reconstructionConditions={version:'reconstruction-conditions-v1',apartmentId:item.apartmentId,
 status:'identity_unverified',aiReview:{regulatoryComparison:regulatory}};
v=weighted();
assert.match(v.insightHeadline,/오래된 단지이고, 재건축 여건은 좋아요[.]$/);
assert.equal(v.purchaseAssessment.score,beforeRenewalCopy.purchaseAssessment.score);
regulatory.remodelingAssessment.stars=5;
assert.match(weighted().insightHeadline,/재건축과 리모델링 여건은 둘 다 좋아요[.]$/);
regulatory.statutoryAssessment.stars=2;
assert.match(weighted().insightHeadline,/오래된 단지이고, 리모델링 여건은 좋아요[.]$/);
regulatory.remodelingAssessment.stars=2;
assert.match(weighted().insightHeadline,/재건축과 리모델링 여건은 둘 다 나빠요[.]$/);
regulatory.statutoryAssessment={status:'review',preliminaryReview:{kind:'comparison',
  verdict:{referencePoints:4,currentFar:185,targetFar:300}}};
assert.match(weighted().insightHeadline,/참고 시나리오상 재건축 여건은 좋아요[.]$/);
regulatory.sourceState='connection_error';
assert.match(weighted().insightHeadline,/오래된 아파트예요[.]$/);
delete regulatory.sourceState;
item.buildingAge=19;
assert.doesNotMatch(weighted().insightHeadline,/구축|재건축 여건/);
delete item.reconstructionConditions;
const tradeHistory = quarterCounts => {
  const [oldest, earlier, previous, latest] = quarterCounts;
  const areaLabel='전용 84㎡';
  const prior=oldest+earlier, recent=previous+latest;
  item.signals={status:'ok',priorDealCount:prior,recentDealCount:recent,comparisonBasis:{areaLabel,recent6End:'2026-11'}};
  item.liquidityHistory={status:'ready',areaLabel,
    months:['202512',...Array.from({length:11},(_,i)=>String(202601+i))].map((period,i)=>({
      period, count:i%3===2 ? quarterCounts[Math.floor(i/3)] : 0
    }))};
  inputs.tradeDrop=true;
  inputs.tradeEvidence=`최근 6개월 거래가 직전 6개월 ${prior}건에서 ${recent}건으로 줄었어요.`;
};
const steadyDecline=/거래가 계속 줄어 나중에 집을 빨리 팔려면 신중해야 해요/;
tradeHistory([4,5,3,1]);
assert.match(weighted().insightHeadline,/^주변 단지와 비교한 평균 거래 가격은 평소보다 많이 비싼 편이에요[.]/);
assert.doesNotMatch(weighted().insightHeadline,/거래가.*줄어|9건|4건/);
inputs.price='similar'; inputs.scores.price=4.5;
assert.doesNotMatch(weighted().insightHeadline,steadyDecline);
tradeHistory([10,14,7,2]);
v=weighted();
assert.match(v.insightHeadline,steadyDecline);
assert.doesNotMatch(v.insightHeadline,/24건|9건/);
assert.equal(v.label,'좋음');
inputs.tradeDrop=false;
assert.equal(weighted().label,'좋음');
assert.equal(weighted().purchaseAssessment.score,v.purchaseAssessment.score);
inputs.tradeDrop=true;
cash=5;required=5.5;
assert.equal(weighted().label,'좋음');
assert.match(weighted().insightHeadline,steadyDecline);
cash=NaN;required=NaN;
item.own=confirmedProject;
assert.match(weighted().insightHeadline,/^재건축 조합 설립이 승인됐어요[.]/);
assert.match(weighted().insightHeadline,steadyDecline);
delete item.own;
item.liquidityHistory.areaLabel='전용 59㎡';
assert.doesNotMatch(weighted().insightHeadline,steadyDecline);
tradeHistory([10,14,2,7]);
assert.doesNotMatch(weighted().insightHeadline,steadyDecline);
tradeHistory([10,14,7,2]);
item.liquidityHistory.months[4].period='202605';
assert.doesNotMatch(weighted().insightHeadline,steadyDecline);
inputs.tradeDrop=false;
delete inputs.tradeEvidence;
delete item.signals;
delete item.liquidityHistory;
inputs.scores.price=2; inputs.scores.priceReference=true;
inputs.priceSource='single_trade'; inputs.price='high';
inputs.referencePriceSummary='가격은 비교 단지 평균보다 많이 높아요. 최근 거래가 적어 참고로만 봐 주세요';
item.priceComparison={method:'simple',transactionCount:1,usualGapReference:{shiftPp:4}};
assert.match(weighted().insightHeadline,/평소 가격 차이를 감안하면 이번 거래는 평소보다 조금 비싼 편이에요/);
item.priceComparison.usualGapReference.shiftPp=7;
assert.match(weighted().insightHeadline,/평소보다 많이 비싼 편/);
delete item.priceComparison.usualGapReference;
assert.match(weighted().insightHeadline,/평균보다 많이 높아요/);
delete inputs.scores.priceReference;
inputs.priceSource='usual_gap';
lifestyle={state:'partial',points:4};
delete ratings['하락기 거래']; delete ratings['최근 시장 흐름'];
// Exercise both the measured grade and the sentence actually rendered in the report.
item.buildingAge=undefined;
item.locationScore.score=54;
inputs.price='similar';inputs.scores.price=3;inputs.scores.property=2.5;
inputs.bandEvidence={ready:true,position:'high'};inputs.priceDisagreement=true;
v=weighted();
assert.equal(v.purchaseAssessment.breakdown[0].stars,2.8);
assert.equal(v.purchaseAssessment.breakdown[0].grade,'아쉬움');
assert.equal(v.purchaseAssessment.grade,'보통');
assert.equal(v.purchaseAssessment.score,54);
assert.match(v.purchaseAssessment.priceBasis,/3점\(80%\).+2점\(20%\).+2.8점/);
assert.match(zippickOverallRatingHtml(v,v.label),/보통[\s\S]*?평소 수준이고, 최근 거래는 같은 단지의 비슷한 집과 비교해 비쌌어요/);
inputs.bandEvidence.historicalOnly=true;
v=weighted();
assert.equal(v.purchaseAssessment.breakdown[0].stars,3);
assert.equal(v.purchaseAssessment.breakdown[0].grade,'보통');
assert.doesNotMatch(v.insightHeadline,/최근 거래는 같은 단지의 비슷한 집과 비교해/);
inputs.scores.price=null;
v=weighted();
assert.equal(v.purchaseAssessment.breakdown[0].grade,'');
assert.match(zippickOverallRatingHtml(v,v.label),/보통[\s\S]*54점/);
inputs.scores.price=3;
item.own=confirmedProject;item.reconstructionConditions=assessed;
v=weighted();
assert.equal(v.purchaseAssessment.breakdown[3].stars,null);
assert.equal(v.purchaseAssessment.possible,70);
assert.equal(v.purchaseAssessment.score,item.locationScore.score);
item.locationScore.score=71;

lifestyle={state:'scored',points:4.5};
inputs.scores.property=3.2;
delete item.own;
item.reconstructionConditions={...assessed,statutoryAssessment:{...assessed.statutoryAssessment,stars:2,differencePp:5}};
v=weighted();
assert.equal(v.purchaseAssessment.breakdown[3].points,9);
assert.equal(v.purchaseAssessment.breakdown[3].stars,4.5);
assert.equal(v.purchaseAssessment.score,item.locationScore.score);
assert.match(v.insightHeadline,/^주변 생활권의 변화가 큰 편이에요/);
const baseScore=v.purchaseAssessment.score;
item.reconstructionConditions={...assessed,statutoryAssessment:{status:'review',
  preliminaryReview:{kind:'comparison',verdict:{referencePoints:1,currentFar:290,targetFar:300}}}};
v=weighted();
assert.match(v.insightHeadline,/^주변 생활권의 변화가 큰 편이에요/);
assert.equal(v.purchaseAssessment.score,baseScore);
item.own=confirmedProject;item.reconstructionConditions=assessed;
v=weighted();
assert.equal(v.purchaseAssessment.breakdown[3].stars,4.5);
assert.equal(v.purchaseAssessment.score,baseScore);
item.locationScore.score=null;
assert.equal(weighted().purchaseAssessment.score,null);
assert.match(zippickOverallRatingHtml(weighted(),weighted().label),/평가 보류/);
""", ['zippickPurchaseGrade','zippickPurchaseDataNote','zippickCompactDataNoteHtml','zippickWeightedPurchaseVerdict','zippickTradeDeclineContinued','zippickOverallRatingHtml',
      'zippickRenewalDirectionHeadline','zippickDevelopmentCompletedOfficialZone'])


def test_card_shares_the_report_grade_without_displaying_the_score():
    run(r"""
const esc=String, spinnerHtml=()=>'<i>loading</i>', candidateShouldWaitForScores=()=>false;
const zippickSectionRatingData=()=>({ratio:.8});
const zippickLifestyleChangeRatingView=()=>({state:'scored',points:4});
const zippickReportFinance=item=>({cash:item.cash,required:6});
const zippickOwnDevelopmentModel=()=>null, zippickDevelopmentPolicyKind=()=>"";
const item={...base(),apartmentId:'1',areaLabel:'59.74',reportPeerState:'ready'};
item.reportPeerResolvedKey=zippickReportAreaKey(item);
const text=html=>html.replace(/<[^>]+>/g,' ').replace(/\s+/g,' ').trim();
for(const [score,cash,expected] of [[81,8,'매우 좋음'],[80,8,'매우 좋음'],[79,8,'좋음'],[79,5,'좋음'],[65,8,'좋음'],[64,8,'보통'],[50,8,'보통'],[49,8,'확인 필요'],[0,8,'확인 필요'],[null,8,'평가 보류']]){
  item.locationScore.score=score;
  item.cash=cash;
  const result=zippickWeightedPurchaseVerdict(item,zippickCommonPurchaseVerdict(item));
  const card=candidateTopScoreBadgesHtml(item);
  assert.doesNotMatch(card,/거래 자료 적음|가격 자료 적음/);
  const report=zippickOverallRatingHtml(result,result.label);
  const reportTag=report.split('<h3')[0];
  const scoreMarkup=/<span class="zpr-verdict-tag-score">\d+점<\/span>/;
  assert.equal(text(card),text(reportTag.split('<span class="zp-current-price"')[0].replace(scoreMarkup,'')));
  assert.doesNotMatch(card,/zpr-verdict-tag-score|\d+점/);
  assert.doesNotMatch(card,/현재 가격|가격 자료 적음/);
  assert.match(reportTag,/현재 가격/);
  if(Number.isFinite(result.purchaseAssessment?.score)){
    assert.match(reportTag,scoreMarkup);
    assert.ok(text(reportTag).includes(`${result.purchaseAssessment.score}점`));
  }
  assert.ok(text(card).includes(expected),text(card));
  assert.ok(text(report).includes(result.insightHeadline));
  assert.ok(!text(card).includes(result.insightHeadline));
  assert.doesNotMatch(card,/최근 시장 신호|종합 \d+점|<button/);
}
item.locationScore.score=79;
for(const [flag,hold] of [['가격 차이',false],['특이 거래',false],['우선 추천 보류',true]]){
  item.valuation={tradeReview:{flag,hold,gap:25}};
  assert.ok(zippickPurchaseDataNote(item).short.includes(flag));
  const card=candidateTopScoreBadgesHtml(item);
  assert.equal(text(card),'매수 여건 좋음');
  assert.doesNotMatch(card,/purchase-data-note/);
}
item.areaLabel='84.93';
assert.match(candidateTopScoreBadgesHtml(item),/loading/);
item.reportPeerState='error';
assert.match(candidateTopScoreBadgesHtml(item),/다시 시도/);
assert.doesNotMatch(candidateTopScoreBadgesHtml(item),/loading|평가 보류/);
""", ['candidateTopScoreBadgesHtml','budgetCandidateReportReady','zippickReportAreaKey',
      'zippickPurchaseGrade','zippickPurchaseDataNote','zippickCompactDataNoteHtml','zippickWeightedPurchaseVerdict','zippickTradeDeclineContinued','zippickOverallRatingHtml'])


def test_score_and_data_limits_stay_separate_across_card_report_comparison_and_score_sheet():
    run(r"""
const esc=String, candidateDisplayName=i=>i.name, locationScorePartHtml=()=>'';
const candidateShouldWaitForScores=()=>false, zippickReportFinance=()=>({});
const zippickOwnDevelopmentModel=()=>null, zippickDevelopmentPolicyKind=()=>'';
const zippickLifestyleChangeRatingView=()=>({state:'scored',points:4});
const zippickSectionRatingData=(_,label)=>label==='하락기 거래'?{ratio:1}:null;
const item={...base(),name:'단지',apartmentId:'1',areaLabel:'전용 84.83㎡',reportPeerState:'ready',
  signals:{status:'insufficient',score:null,recentDealCount:2,priorDealCount:6}};
item.reportPeerResolvedKey=zippickReportAreaKey(item);
Object.assign(item.priceComparison,{transactionCount:2,recentTransactionCount:2,lowData:true,
  throughMonth:new Date().toISOString().slice(0,7)});
Object.assign(item.locationScore,{score:81,label:'보통'});
const v=zippickWeightedPurchaseVerdict(item,zippickCommonPurchaseVerdict(item));
const note=zippickPurchaseDataNote(item,v);
assert.equal(v.purchaseAssessment.grade,'매우 좋음');
assert.equal(note.short,'가격·거래 자료 적음');
assert.match(note.detail,/가격을 비교할 자료가 적어요.*최근 6개월 거래가 2건/);
assert.doesNotMatch(v.insightHeadline,/최근 거래 여건은 좋아요/);
const report=zippickOverallRatingHtml(v,v.label);
assert.match(report,/매우 좋음[\s\S]*81점/);
const card=candidateTopScoreBadgesHtml(item);
assert.match(card,/매우 좋음/);
assert.doesNotMatch(card,/zpr-verdict-tag-score|\d+점/);
assert.doesNotMatch(card,/현재 가격|거래 자료 적음|가격 자료 적음/);
item.signals={status:'ready',score:73,sampleConfidence:'low'};
assert.doesNotMatch(candidateTopScoreBadgesHtml(item),/거래 자료 적음/);
assert.match(zippickPurchaseDataNote(item).detail,/최근 거래가 적어/);
item.signals={status:'insufficient',score:null,recentDealCount:2,priorDealCount:6};
for (const html of [locationScoreSheetHtml(item),
    comparisonTotalScoreCellHtml(item),comparisonKeyDifferencesHtml([item])]) {
  assert.match(html,/매우 좋음/);
  assert.ok(html.includes(note.detail),html);
  assert.doesNotMatch(html,/보통|좋은 편|등급은.*까지/);
}
for (const [status,pattern] of [['error',/불러오지 못/],['pending',/집계하고/],['stale',/오래돼/],
    ['insufficient',/자료가 부족/]]) {
  item.signals={status,score:null,recentDealCount:0,priorDealCount:0};
  const updated=zippickPurchaseDataNote(item);
  assert.match(updated.detail,pattern);
  assert.doesNotMatch(updated.detail,/0건/);
  assert.match(candidateTopScoreBadgesHtml(item),/매우 좋음/);
}
item.latestTradeStatus='no_selected_area_trade';
assert.match(candidateTopScoreBadgesHtml(item),/평가 보류/);
for(const html of [locationScoreSheetHtml(item),comparisonTotalScoreCellHtml(item),comparisonKeyDifferencesHtml([item])])
  assert.doesNotMatch(html,/81점|매우 좋음/);
""", ['zippickPurchaseGrade','zippickPurchaseDataNote','zippickCompactDataNoteHtml',
      'candidateTopScoreBadgesHtml','budgetCandidateReportReady','zippickReportAreaKey',
      'zippickWeightedPurchaseVerdict','zippickTradeDeclineContinued','zippickOverallRatingHtml',
      'comparisonNumber','comparisonTotalScoreCellHtml','comparisonKeyDifferencesHtml','locationScoreSheetHtml'])


def test_grade_matches_server_for_every_integer_total(monkeypatch):
    import location_scores

    labels = [location_scores.complex_competitiveness.grade_for(total) for total in range(101)]
    run('const labels=' + json.dumps(labels, ensure_ascii=False) + r''';
labels.forEach((label,score)=>assert.equal(zippickPurchaseGrade(score),label));
assert.equal(zippickPurchaseGrade(null),'');
const one=zippickPurchaseDataNote({signals:{status:'insufficient',recentDealCount:1}},
    {priceSource:'single_trade'});
assert.equal((one.detail.match(/1건/g)||[]).length,1);
assert.match(one.detail,/시장 흐름/);
''', ['zippickPurchaseGrade','zippickPurchaseDataNote'])


def test_current_price_uses_selected_trade_and_never_promotes_historical_band():
    run(r"""
for (const [position,label] of [['low','쌈'],['similar','적정'],['high','비쌈']]) {
  const band={ready:true,position};
  assert.equal(currentPriceLabel(band),label);
  assert.equal(currentPriceLabel({...band,historicalOnly:true}),'자료 부족');
  assert.equal(currentPriceLabel({...band,referenceOnly:true}),'자료 부족');
}
assert.equal(currentPriceLabel({loading:true}),'계산 중');
assert.equal(currentPriceLabel({error:true}),'불러오기 실패');
assert.equal(currentPriceLabel({ready:false}),'자료 부족');
""")

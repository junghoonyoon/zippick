"""The report chart works without opening a card chart or obtaining a price band."""

import molit_transactions as molit
import search_server
from test_price_data_collection import entity, source, trade, write_month
from test_report_loading import CORE, HARNESS, run_js


def test_report_history_matches_identity_area_and_window(source, monkeypatch):
    subject = entity()
    months = list(molit._deal_months_for_day(25, "2026-12-27"))
    monkeypatch.setattr(molit, '_deal_months', lambda count: months[:count])
    for month in months:
        write_month('99999', month, 'apartment', [
            trade('대상', '1', month, 1, 10, 84.98),
            trade('대상', '1', month, 2, 8, 59.76),
            trade('다른단지', '2', month, 3, 20, 84.98),
            dict(trade('대상', '1', month, 4, 7, 84.98), dealType='직거래'),
        ])

    def history(area):
        row = dict(subject, region='예시구', tradeAreaScope=molit.area_scope(area))
        return search_server._report_price_trend(row, subject)

    for area, price in [('59.76', 8), ('84.98', 10), ('50~59', 8)]:
        result = history(area)
        assert result['status'] == 'ready'
        rows = result['adjustedTransactions']
        assert len(rows) == 24
        assert {row['originalPriceEok'] for row in rows} == {price}
        assert {row['dealDate'][:7].replace('-', '') for row in rows} == set(months[:24])
    assert history('101')['status'] == 'empty'
    assert history('')['status'] == 'unresolved'


def test_missing_month_and_read_failure_are_not_zero_sales(source, monkeypatch):
    subject = entity()
    row = dict(subject, region='예시구', tradeAreaScope=molit.area_scope('84.98'))
    assert search_server._report_price_trend(row, subject)['status'] == 'missing'
    month = molit._deal_months(1)[0]
    write_month('99999', month, 'apartment', [trade('대상', '1', month, 1, 10, 84.98)])
    assert search_server._report_price_trend(row, subject)['status'] == 'partial'

    def fail(*args, **kwargs):
        raise OSError('test source error')

    monkeypatch.setattr(molit, 'transactions_for_apartment_cached', fail)
    assert search_server._report_price_trend(row, subject)['status'] == 'error'


def test_direct_and_candidate_chart_without_valuation_or_card_estimate():
    functions = ['marketPeriod', 'shiftMarketPeriod', 'sparklineWindowMonths', 'sparklineWindowPeriods',
                 'sparklineMonthlyTransactions', 'regionalIndexValues', 'sparklineSeries',
                 'candidateTrendSummary', 'candidateTrendSummaryHtml', 'candidateSparklineContext',
                 'candidateSparklineLegendHtml', 'sparkLegendRateHtml', 'sparklineTrendRateText',
                 'readableSparklinePeriod', 'sparklineWindowLabel', 'sparkTradeDetailPeriod',
                 'candidateSparklineHtml', 'candidateTrendPanelHtml', 'zippickPriceCheckBasis', 'reportTrendContentHtml', 'zippickBuyBandHtml']
    run_js([*CORE, *functions], HARNESS + r"""
const SPARKLINE_WINDOW_MONTHS=24, window={matchMedia:()=>({matches:true})};
const candidateDisplayName=item=>item.name,transactionMoney=String;
const candidateLeaderEstimateItem=()=>null,candidateDistrictLeaderEstimateItem=()=>null;
const sameCandidateIdentity=()=>false,candidateTrendPattern=()=>({comparable:false});
const periods=sparklineWindowPeriods();
const sale=(offset, price, area=84.98, day='01')=>({
  dealDate:periods.at(offset).replace(/^(....)(..)$/, '$1-$2-')+day,
  originalPriceEok:price,exclusiveArea:area
});
const data=response('대상',84.98);
data.report.valuation={status:'unavailable'};
data.report.reportTrend={status:'ready',adjustedTransactions:[
  sale(-24,10),sale(-2,12),sale(-2,14,84.98,'03'),sale(-1,9,59.76)
]};
const render=item=>zippickBuyBandHtml(item,{bandEvidence:{ready:false}});
const fetchAptReport=async()=>data;
(async()=>{
  const item=candidate('대상',84.98);
  await ensureZippickReportPeers(item);
  for (const model of [data.report,item]) {
    const html=render(model);
    assert.equal((html.match(/data-spark-point/g)||[]).length,2);
    assert.match(html,/평균 13억 · 2건/);
    assert.match(html,/\+30.0%/);
    assert.doesNotMatch(html,/평균 9억|NaN/);
    assert.equal(model.roneEstimate,undefined);
  }
  item.roneEstimate={adjustedTransactions:[sale(-1,9,59.76)]};
  item.reportTrend={status:'ready',adjustedTransactions:[sale(-1,13)]};
  assert.match(render(item),/data-spark-point/);
  assert.match(render(item),/한 달뿐/);
  item.reportTrend={status:'empty'};
  const empty=render({...item,latestTradeStatus:'no_selected_area_trade',latestDealPriceEok:null});
  assert.match(empty,/최근 2년간 이 평형의 실거래가 없어요/);
  assert.equal((empty.match(/실거래가 없어요/g)||[]).length,1);
  assert.doesNotMatch(empty,/확인 중|거래 흐름은 아래/);
  assert.doesNotMatch(render(item),/data-spark-point/);
  item.reportTrend={status:'error'};
  assert.match(render(item),/data-report-trend-retry/);
  await ensureZippickReportPeers(item);
  assert.match(render(item),/평균 13억 · 2건/);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")

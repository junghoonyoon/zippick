"""Exercise the actual card calculations, including year boundaries and the alternate price feed."""
from pathlib import Path
import subprocess


def test_card_windows_are_anchored_to_the_selected_units_last_deal():
    html = (Path(__file__).resolve().parents[1] / "앱화면" / "real-estate-search.html").read_text()
    functions = html[html.index("    function marketPeriod("):html.index("    function coloredRateHtml(")]
    functions += html[html.index("    function candidateMapAveragePrice("):html.index("    function candidateMapStatus(")]
    script = functions + """
    const assert = require("node:assert/strict");
    const policyMoney = value => value+"억";
    const item = {latestDealDate:"2026-02-12", statsThrough:"2026-02-12",
        recent3TradeCount:3, recent3AveragePriceEok:8, transactionCount:3, tradeLookbackMonths:24,
        recent6TradeCount:3, recent6AveragePriceEok:8, averagePriceEok:8};
    const c = candidatePriceContextParts(item);
    assert.match(c.note,/2025년 12월~2026년 2월 거래가 3건이라 24개월 평균/);
    assert.match(c.direction,/2025년 3월~8월/);
    assert.equal(candidateHeadlinePrice(item).countValue, "3");
    const roneEstimate = {index:{latestPeriod:"202612"},adjustedTransactions:[
      "2026-02-12","2025-12-31","2025-11-01"].map(dealDate=>({dealDate,originalPriceEok:8}))};
    const viaIndex = {...item,roneEstimate};
    assert.match(candidateHeadlinePrice(viaIndex).note,/2025년 12월~2026년 2월 거래가 2건/);
    assert.equal(recentQuarterStats(viaIndex).previousCount,1);
    assert.equal(candidateHeadlinePrice({...item,marketDataStatus:"no_selected_area_trade"}).note,"");
    assert.equal(candidateHeadlinePrice({...item,tradeLookbackMonths:3}).note,"");
    const five = candidateHeadlinePrice({...item,recent3TradeCount:5, statsThrough:"2026-11-15"});
    assert.match(five.label,/2026년 9월~11월/);
    assert.equal(five.note,"");
    const map = candidateMapAveragePrice({...item,recent3AdjustedAveragePriceEok:9,recent6AveragePriceEok:10});
    assert.equal(map.label,"24개월");
    assert.equal(map.value,"8억");
    assert.equal(candidateMapAveragePrice({...item,recent3TradeCount:5}).label,"3개월");
    assert.equal(candidateHeadlinePrice({...viaIndex,latestDealDate:"2026-08-01"}).note,"최근 실거래 통계 갱신 중");
    """
    subprocess.run(["node", "-e", script], check=True)

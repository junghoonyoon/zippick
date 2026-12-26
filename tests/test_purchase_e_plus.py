import datetime
from unittest.mock import patch

import location_scores
import price_valuation


def test_purchase_uses_both_prices_and_only_holds_first_look():
    row = dict(priceIdentityVerified=True, latestDealFloor="2", latestDealPriceEok=10,
               priceComparison=dict(status="ready", method="usual_gap", shiftPp=0, peers=[{}, {}],
                                    averagePriceEok=10, periodMonths=6, transactionCount=4,
                                    recentTransactionCount=4, throughMonth=datetime.date.today().isoformat()[:7]),
               valuation=dict(status="ready", latestTradeExcluded=True, floorComparison=dict(lowFloorCount=0),
                              fairPrice=dict(lowEok=9, highEok=11)))
    result = location_scores.apply_purchase_score(row, dict(score=80))
    assert result["score"] == 74 and result["label"] == "좋음"
    assert result["currentPriceScore"] == 60 and not result["firstLookEligible"]
    row["valuation"]["floorComparison"]["lowFloorCount"] = 1
    location_scores.apply_purchase_score(row, result)
    assert result["firstLookEligible"] and result["score"] == 74
    row["latestDealPriceEok"] = 13
    row["priceComparison"]["shiftPp"] = -5
    location_scores.apply_purchase_score(row, result)
    assert result["priceConflict"] and result["score"] == 53 and result["pricePenalty"] == 15
    row["priceComparison"]["referenceOnly"] = True
    location_scores.apply_purchase_score(row, result)
    assert result["score"] is None and result["competitionScore"] == 80


def test_e_plus_low_floor_blend_and_width():
    today = datetime.date.today()
    day = (today - datetime.timedelta(days=3)).isoformat()
    index = dict(label="서울", points=[[day, 100]])
    for count, weight in enumerate([0, .15, .25, 0]):
        trades = [[day, 8, "1"]] * count + [[day, 10, "6"]] * (10-count)
        row = dict(priceIdentityVerified=True, latestDealFloor="1", latestDealDate=today.isoformat(),
                   latestDealPriceEok=9, valuationTrades=trades, valuationEstimateSampleCount=10,
                   valuationEstimateMinPriceEok=8, valuationEstimateMidPriceEok=10, valuationEstimateMaxPriceEok=10)
        with patch.object(price_valuation.regional_price_index, "series_for_region", return_value=index):
            result = price_valuation.valuation_for_candidate(row)
        assert result["floorComparison"]["lowFloorWeight"] == weight
        band = result["fairPrice"]
        assert band["centerEok"] == round(9.26 + weight * (8 - 9.26), 2)
        assert band["highEok"] == round(band["centerEok"] * 1.07, 2)
        assert band["lowEok"] <= round(band["centerEok"] * .93, 2)

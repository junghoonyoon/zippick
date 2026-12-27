import math
from unittest.mock import patch

import complex_competitiveness as score
import competition_peers
import location_scores


def test_v5_month_caps_and_missing_evidence():
    for months, expected in [(0, 0), (3, 10), (4, 12), (5, 14), (6, 16), (24, 16)]:
        assert score.trading(months, min(months, 8), min(months, 6), 2)[1] == expected
    assert score.trading(5, 4, 3, 4)[1] == 40 / 3
    assert score.trading(5, 4, 3, None) == (4, None, None)
    assert score.trading(6, 5, None, 4) == (5, 16, None)
    for median in [0, 2, 3, 3.5, 6, 15, 24]:
        for months in range(25):
            old = min(16, 32*months/(3*max(3, median)))
            current = score.trading(months, 5, 2, median)[1]
            assert current <= old
            if months >= 6:
                assert current == old


def test_peer_median_counts_distinct_complexes_only():
    def entry(key, area, count):
        return (key, math.log(100), math.log(area), count)
    pool = [entry(str(i), 84, 5) for i in range(20)]
    pool += [entry("own", 84, 24), entry("other", 59, 24), entry("1", 85, 24)]
    assert competition_peers.peers(pool, "own", 100, 84) == (20, 5)
    assert competition_peers.peers(pool[1:], "own", 100, 84) == (19, None)


def test_price_personal_commute_and_signal_do_not_change_competitiveness():
    row = dict(name="테스트", priceIdentityVerified=True, latestDealPriceEok=8,
               latestDealDate="2026-10-12", latitude=37.5, longitude=127.02,
               commuteProfile={"hubs":{"a":{"rideMinutes":15},"b":{"rideMinutes":25}}})
    entity = dict(apartmentId="a", households=199, approvedAt="2011-01-01")
    observed = [{"details":[{"key":key, "score":80, "reason":"확인"}
                            for key in ("education", "station", "supply_pressure")]}]
    facts = dict(activity=5, quarters=4, weak=2, count=100, median=3)
    with patch.object(location_scores, "_purchase_score_parts", return_value=observed), \
         patch.object(location_scores, "verdict_card", return_value={}), \
         patch.object(score, "trade_facts", return_value=facts):
        first = location_scores.score_for_candidate(row, entity)
        second = location_scores.score_for_candidate(dict(row, latestDealPriceEok=15,
            commuteAccessScore=1, signals={"score":10}, jeonseRatioPct=90), entity)
        assert first["competitionScore"] == second["competitionScore"] is not None
        assert first["status"] == "insufficient" and first["score"] is None
        assert [p["maxPoints"] for p in first["parts"]] == [45,30,18,7]
        assert first["parts"][1]["details"][1]["points"] == 14
        missing = location_scores.score_for_candidate(dict(row, latestTradeStatus="no_selected_area_trade"), entity)
        assert missing["score"] is None and missing["label"] == ""

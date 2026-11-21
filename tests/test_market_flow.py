import datetime
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

# 개별 API 호출은 각 테스트에서 mock 처리한다. 모듈 전체를 전역 대체하면
# 함께 실행되는 서버 테스트의 실제 모듈까지 바뀌므로 정상 모듈을 가져온다.
import market_flow  # noqa: E402


def trade_rows(values):
    rows = []
    for month, price in values.items():
        for day in range(1, 9):
            rows.append({
                "dealDate": f"{month}-{day:02d}",
                "dealAmountManwon": price * 84,
                "exclusiveArea": 84,
                "dealType": "중개거래",
            })
    return rows


class MarketFlowTest(unittest.TestCase):
    def setUp(self):
        configured = mock.patch.object(market_flow.molit_transactions, "configured", return_value=True)
        configured.start()
        self.addCleanup(configured.stop)

    def test_incheon_routes_use_three_nodes_and_registered_adjacent_names(self):
        routes = [r for r in market_flow.FLOW_ROUTES if any(
            code.startswith("28") for node in r["nodes"] for code in node[1])]
        self.assertEqual(len(routes), 2)
        self.assertTrue(all(len(r["nodes"]) == 3 for r in routes))
        names = {n[0] for r in market_flow.FLOW_ROUTES for n in r["nodes"]}
        for pair in market_flow.FLOW_ADJACENT_REGION_PAIRS:
            self.assertTrue(set(pair) <= names, pair)
        self.assertTrue({"28237", "28245", "28185", "28200", "28177"}
                        <= set(market_flow._all_region_codes()))


    def test_regional_signal_compares_price_per_area_and_ignores_cancelled_trades(self):
        rows = trade_rows({
            "2026-02": 100,
            "2026-03": 100,
            "2026-04": 100,
            "2026-05": 100,
            "2026-06": 110,
            "2026-07": 110,
            "2026-08": 120,
        })
        rows.append({
            "dealDate": "2026-08-10",
            "dealAmountManwon": 999 * 84,
            "exclusiveArea": 84,
            "cancellationDate": "2026-08-11",
        })
        signal = market_flow._regional_signal(rows, datetime.date(2026, 8, 1), 1)

        self.assertEqual(signal["pastPriceChangePct"], 10.0)
        self.assertEqual(signal["pastTradeChangePct"], 0.0)
        self.assertEqual(signal["currentPriceChangePct"], 10.0)
        self.assertEqual(signal["currentTradeChangePct"], 0.0)

    def test_active_flow_keeps_candidate_when_source_is_still_rising(self):
        source = {"pastPriceChangePct": 8.0, "currentPriceChangePct": 10.0}
        current = {"pastPriceChangePct": 3.0, "currentPriceChangePct": 9.0}
        next_candidate = {"pastPriceChangePct": 0.5, "currentPriceChangePct": 6.0}
        already_ahead = {"pastPriceChangePct": 2.0, "currentPriceChangePct": 10.0}

        self.assertTrue(market_flow._is_active_flow_sequence(source, current, next_candidate))
        self.assertFalse(market_flow._is_active_flow_sequence(source, current, already_ahead))

    def test_flow_status_separates_candidate_already_rising_and_waiting(self):
        source = {"pastPriceChangePct": 8.0, "currentPriceChangePct": 10.0}
        current = {"pastPriceChangePct": 3.0, "currentPriceChangePct": 9.0}

        self.assertEqual(
            market_flow._flow_status(
                source, current, {"pastPriceChangePct": 0.5, "currentPriceChangePct": 6.0}
            ),
            market_flow.FLOW_STATUS_NEXT_CANDIDATE,
        )
        self.assertEqual(
            market_flow._flow_status(
                source, current, {"pastPriceChangePct": 2.0, "currentPriceChangePct": 10.0}
            ),
            market_flow.FLOW_STATUS_ALREADY_RISING,
        )
        self.assertEqual(
            market_flow._flow_status(
                source, current, {"pastPriceChangePct": 1.0, "currentPriceChangePct": 1.2}
            ),
            market_flow.FLOW_STATUS_WAITING,
        )

    def test_target_region_appears_once_even_when_routes_disagree(self):
        target = {"name": "중랑구", "signal": {"currentPriceChangePct": 7.6}}
        routes = [
            {"id": "through-dongdaemun", "status": market_flow.FLOW_STATUS_NEXT_CANDIDATE,
             "nodes": [{"name": "성동구"}, {"name": "동대문구"}, target]},
            {"id": "through-seongbuk", "status": market_flow.FLOW_STATUS_ALREADY_RISING,
             "nodes": [{"name": "동대문구"}, {"name": "성북구"}, target]},
        ]

        regions = market_flow._target_regions(routes)

        self.assertEqual(len(regions), 1)
        self.assertEqual(regions[0]["name"], "중랑구")
        self.assertEqual(regions[0]["status"], "watch")
        self.assertEqual(regions[0]["candidateRouteCount"], 1)
        self.assertEqual(regions[0]["alreadyRisingRouteCount"], 1)
        self.assertEqual(regions[0]["routeIds"], ["through-dongdaemun", "through-seongbuk"])

    def test_watch_ranking_uses_history_without_relabeling_already_risen_regions(self):
        def route(route_id, target_name, status, history_rate, current_price, target_price):
            return {
                "id": route_id,
                "status": status,
                "score": 50,
                "historicalPattern": {
                    "targetRiseRatePct": history_rate,
                    "precedingPatternCount": 10,
                },
                "nodes": [
                    {"name": "앞 지역"},
                    {"name": "오르는 지역", "signal": {"currentPriceChangePct": current_price}},
                    {"name": target_name, "signal": {"currentPriceChangePct": target_price}},
                ],
            }

        routes = [
            route("near-miss", "가구", market_flow.FLOW_STATUS_WAITING, 90, 5.0, 2.0),
            route("weaker-history", "나구", market_flow.FLOW_STATUS_WAITING, 70, 4.0, 1.0),
            route("already-risen", "다구", market_flow.FLOW_STATUS_ALREADY_RISING, 95, 4.0, 5.0),
            route("another-way-to-risen", "다구", market_flow.FLOW_STATUS_WAITING, 99, 6.0, 5.0),
            route("falling-target", "라구", market_flow.FLOW_STATUS_WAITING, 96, 4.0, -2.0),
        ]
        watch_ids = market_flow._watch_routes(routes)
        regions = market_flow._target_regions(routes, watch_ids)

        self.assertEqual(watch_ids, ["near-miss", "weaker-history"])
        self.assertEqual([region["name"] for region in regions[:2]], ["가구", "나구"])
        self.assertEqual([region["status"] for region in regions[:2]], ["watch", "watch"])
        self.assertNotEqual(next(region for region in regions if region["name"] == "다구")["status"], "watch")

    def test_snapshot_has_only_real_calculated_routes_and_marks_next_as_score(self):
        route = {
            "id": "test-route",
            "color": "#3182f6",
            "nodes": (
                ("과거구", ("11111",), 37.5, 127.0),
                ("현재구", ("22222",), 37.6, 127.1),
                ("후보구", ("33333",), 37.7, 127.2),
            ),
        }
        first_month = datetime.date(2016, 9, 1)
        values = {
            market_flow._shift_month(first_month, offset).strftime("%Y-%m"): 100 + offset
            for offset in range(120)
        }
        # Ten years of actual delayed turns, rather than a shared bull market.
        source_values = {month: (120 if (offset // 3) % 4 == 0 else 100)
                         for offset, month in enumerate(values)}
        current_values = {month: (120 if (offset // 3) % 4 == 1 else 100)
                          for offset, month in enumerate(values)}
        target_values = {month: (120 if (offset // 3) % 4 == 2 else 100)
                         for offset, month in enumerate(values)}
        for month in ("2025-12", "2026-01", "2026-02"):
            source_values[month] = current_values[month] = target_values[month] = 100
        for month in ("2026-03", "2026-04", "2026-05"):
            source_values[month] = 120
            current_values[month] = 105
            target_values[month] = 100
        for month in ("2026-06", "2026-07", "2026-08"):
            source_values[month] = 115
            current_values[month] = 115
            target_values[month] = 105
        transactions = {
            "11111": trade_rows(source_values),
            "22222": trade_rows(current_values),
            "33333": trade_rows(target_values),
        }
        with mock.patch.object(market_flow, "FLOW_ROUTES", (route,)), mock.patch.object(
            market_flow, "_fetch_region_transactions", return_value=(transactions, 0)
        ):
            payload = market_flow._build_snapshot(datetime.date(2026, 8, 1), 3)

        self.assertEqual(payload["source"], "국토교통부 실거래가 공개시스템 신고 거래")
        self.assertEqual(payload["historyMonths"], 120)
        self.assertEqual(payload["routeMode"], "data_generated")
        self.assertGreaterEqual(len(payload["routes"]), 1)
        self.assertLessEqual(len(payload["routes"]), market_flow.MAX_DISPLAY_ROUTES)
        self.assertEqual(payload["totalRouteCount"], len(payload["routes"]))
        self.assertEqual(payload["candidateRouteCount"], payload["statusCounts"]["next_candidate"])
        self.assertEqual(payload["targetRegionCount"], len(payload["targetRegions"]))
        self.assertEqual(payload["watchRegionCount"], 1)
        self.assertEqual(payload["displayRouteLimit"], market_flow.MAX_DISPLAY_ROUTES)
        self.assertIsInstance(payload["routes"][0]["score"], int)
        self.assertNotIn("prediction", payload["routes"][0])
        self.assertEqual(payload["candidateCriteria"]["minimumTargetLagPct"], 1.0)
        self.assertEqual(payload["routes"][0]["status"], market_flow.FLOW_STATUS_NEXT_CANDIDATE)
        self.assertEqual(payload["routes"][0]["nodes"][1]["signal"]["currentPriceChangePct"], 9.5)
        self.assertEqual(payload["routes"][0]["stageMetrics"]["targetLagPct"], 4.5)

    def test_historical_pattern_counts_completed_three_step_sequences(self):
        first_month = datetime.date(2016, 9, 1)
        values = {
            market_flow._shift_month(first_month, offset).strftime("%Y-%m"): 100 + offset
            for offset in range(120)
        }
        rows = trade_rows(values)

        pattern = market_flow._historical_route_pattern(
            rows, rows, rows, datetime.date(2026, 8, 1)
        )

        self.assertEqual(pattern["observedWindows"], 106)
        self.assertEqual(pattern["precedingPatternCount"], 106)
        self.assertEqual(pattern["targetRiseCount"], 106)
        self.assertEqual(pattern["distinctSequenceCount"], 0)
        self.assertEqual(pattern["nonoverlappingPatternCount"], 36)
        self.assertEqual(pattern["targetRiseRatePct"], 100)
        self.assertEqual(pattern["minimumPatternCount"], 5)
        self.assertTrue(pattern["enoughHistory"])
        self.assertEqual(len(pattern["evidenceCases"]), 106)
        self.assertEqual(pattern["evidenceCases"][0]["targetEndMonth"], "2026-05")
        self.assertEqual(pattern["evidenceCases"][1]["targetEndMonth"], "2026-04")
        self.assertTrue(pattern["evidenceCases"][0]["targetRose"])

    def test_route_edges_are_directional(self):
        regions = {
            name: {"name": name}
            for name in ("동작구", "영등포구", "구로구")
        }

        self.assertTrue(market_flow._route_step_allowed(regions["동작구"], regions["영등포구"]))
        self.assertTrue(market_flow._route_step_allowed(regions["영등포구"], regions["구로구"]))
        self.assertFalse(market_flow._route_step_allowed(regions["구로구"], regions["영등포구"]))
        self.assertFalse(market_flow._route_step_allowed(regions["영등포구"], regions["동작구"]))

    def test_stale_snapshot_is_returned_while_refresh_runs_in_background(self):
        reference = datetime.date(2026, 8, 1)
        with tempfile.TemporaryDirectory() as cache_root, mock.patch.object(
            market_flow, "CACHE_DIR", Path(cache_root)
        ), mock.patch.object(market_flow, "_base_month", return_value=reference), mock.patch.object(
            market_flow, "_schedule_snapshot_refresh", return_value=True
        ) as schedule_refresh:
            path = market_flow._cache_path(reference, market_flow.FLOW_PERIOD_MONTHS)
            market_flow._write_cache(path, {"cachedAt": 1, "routes": []})

            payload = market_flow.get_snapshot()

        self.assertTrue(payload["cached"])
        self.assertTrue(payload["stale"])
        self.assertTrue(payload["refreshing"])
        schedule_refresh.assert_called_once_with(reference, market_flow.FLOW_PERIOD_MONTHS, path)

    def test_missing_snapshot_returns_preparing_state_without_blocking(self):
        reference = datetime.date(2026, 8, 1)
        with tempfile.TemporaryDirectory() as cache_root, mock.patch.object(
            market_flow, "CACHE_DIR", Path(cache_root)
        ), mock.patch.object(market_flow, "_base_month", return_value=reference), mock.patch.object(
            market_flow, "_schedule_snapshot_refresh", return_value=True
        ) as schedule_refresh:
            payload = market_flow.get_snapshot()

        self.assertTrue(payload["pending"])
        self.assertTrue(payload["refreshing"])
        self.assertEqual(payload["baseMonth"], "2026-08")
        schedule_refresh.assert_called_once()

    def test_source_version_changes_do_not_start_duplicate_window_calculations(self):
        reference = datetime.date(2026, 8, 1)
        with mock.patch.object(market_flow, "REFRESHING_CACHE_PATHS", set()), \
             mock.patch.object(market_flow.threading, "Thread") as thread:
            self.assertTrue(market_flow._schedule_snapshot_refresh(reference, 3, Path('/cache/old.json')))
            for index in range(20):
                self.assertFalse(market_flow._schedule_snapshot_refresh(reference, 3, Path(f'/cache/version-{index}.json')))
            self.assertEqual(thread.call_count, 1)
            self.assertEqual(thread.return_value.start.call_count, 1)

    def test_version_change_discards_mixed_result_and_queues_only_the_latest(self):
        reference = datetime.date(2026, 8, 1)
        old, latest = Path('/cache/old.json'), Path('/cache/latest.json')
        with mock.patch.object(market_flow, "REFRESHING_CACHE_PATHS", {'active'}), \
             mock.patch.object(market_flow, "_build_snapshot", return_value={'routes': []}), \
             mock.patch.object(market_flow, "_cache_path", return_value=latest), \
             mock.patch.object(market_flow, "_write_cache") as write, \
             mock.patch.object(market_flow, "_schedule_snapshot_refresh") as schedule:
            market_flow._refresh_snapshot(reference, 3, old, 'active')
            write.assert_not_called()
            schedule.assert_called_once_with(reference, 3, latest)
            self.assertNotIn('active', market_flow.REFRESHING_CACHE_PATHS)

    def test_stable_source_publishes_once_and_releases_the_refresh_slot(self):
        reference = datetime.date(2026, 8, 1)
        path = Path('/cache/current.json')
        with mock.patch.object(market_flow, "REFRESHING_CACHE_PATHS", {'active'}), \
             mock.patch.object(market_flow, "_build_snapshot", return_value={'routes': []}), \
             mock.patch.object(market_flow, "_cache_path", return_value=path), \
             mock.patch.object(market_flow, "_write_cache") as write, \
             mock.patch.object(market_flow, "_schedule_snapshot_refresh") as schedule:
            market_flow._refresh_snapshot(reference, 3, path, 'active')
            self.assertEqual(write.call_count, 1)
            self.assertEqual(write.call_args.args[0], path)
            self.assertIn('cachedAt', write.call_args.args[1])
            schedule.assert_not_called()
            self.assertNotIn('active', market_flow.REFRESHING_CACHE_PATHS)

    def test_saved_snapshot_survives_temporary_upstream_circuit_break(self):
        reference = datetime.date(2026, 8, 1)
        with tempfile.TemporaryDirectory() as cache_root, mock.patch.object(
            market_flow, "CACHE_DIR", Path(cache_root)
        ), mock.patch.object(market_flow, "_base_month", return_value=reference), mock.patch.object(
            market_flow.molit_transactions, "enabled", return_value=False
        ), mock.patch.object(market_flow, "_schedule_snapshot_refresh") as schedule_refresh:
            path = market_flow._cache_path(reference, market_flow.FLOW_PERIOD_MONTHS)
            market_flow._write_cache(path, {"cachedAt": 1, "routes": []})

            payload = market_flow.get_snapshot()

        self.assertTrue(payload["cached"])
        self.assertTrue(payload["stale"])
        self.assertFalse(payload["refreshing"])
        schedule_refresh.assert_not_called()


class MarketFlowEvidenceTest(unittest.TestCase):
    def cohort_rows(self, month, apartment, amount, count=8, dong='동일동', parcel='1'):
        return [{**row, 'apartment':apartment,'legalDong':dong,'jibun':parcel}
                for row in trade_rows({month:amount})[:count]]

    def test_price_does_not_rise_when_only_expensive_apartment_mix_increases(self):
        rows = (self.cohort_rows('2026-05','저가',100) + self.cohort_rows('2026-05','고가',200)[:2]
                + self.cohort_rows('2026-08','저가',100)[:2] + self.cohort_rows('2026-08','고가',200))
        signal=market_flow._window_signal(rows,datetime.date(2026,8,1))
        self.assertEqual(signal['priceChangePct'],0)
        self.assertEqual(signal['priceMethod'],'matched_cohorts')
        self.assertEqual(signal['matchedCohortCount'],2)
        self.assertEqual(signal['tradeChangePct'],0)

    def test_same_name_at_different_addresses_does_not_form_a_matched_cohort(self):
        rows = self.cohort_rows('2026-05','동일이름',100,dong='가동') + self.cohort_rows('2026-08','동일이름',200,dong='나동')
        signal=market_flow._window_signal(rows,datetime.date(2026,8,1))
        self.assertEqual(signal['priceMethod'],'regional_median')
        self.assertEqual(signal['matchedCohortCount'],0)
        self.assertEqual(signal['priceChangePct'],100)

    def test_missing_month_is_unknown_rather_than_zero_trade(self):
        rows=trade_rows({'2026-05':100,'2026-08':110})
        coverage=set(market_flow._month_keys(datetime.date(2026,8,1),6)) - {'202607'}
        signal=market_flow._window_signal(rows,datetime.date(2026,8,1),coverage)
        self.assertIsNone(signal['priceChangePct'])
        self.assertIsNone(signal['tradeChangePct'])
        self.assertEqual(signal['priceMethod'],'incomplete_months')

    def test_baseline_uses_the_same_eligible_windows_and_excludes_sparse_targets(self):
        def signal(price,count=20):
            return {'priceChangePct':price,'tradeCount':count,'previousTradeCount':count}
        target={3:signal(2),6:signal(-2),9:signal(2),12:signal(5,2)}
        current={6:signal(2),9:signal(2),12:signal(-2),15:signal(2)}
        source={9:signal(2),12:signal(2),15:signal(2),18:signal(2)}
        history=market_flow._historical_route_pattern_from_series(source,current,target,datetime.date(2026,8,1))
        self.assertEqual(history['precedingPatternCount'],2)
        self.assertEqual(history['targetRiseCount'],1)
        self.assertEqual(history['baselineWindowCount'],3)
        self.assertEqual(history['baselineRiseCount'],2)
        self.assertEqual(history['riseRateDifferencePct'],-16.7)
        self.assertEqual([case['targetRose'] for case in history['evidenceCases']],[True,False])

    def test_recent_price_and_volume_outweigh_a_higher_historical_hit_rate(self):
        def route(name,trade,rate):
            return {'id':name,'status':'waiting','score':50,
                'historicalPattern':{'precedingPatternCount':10,'targetRiseRatePct':rate},
                'nodes':[{'name':'앞'},{'name':'뒤','signal':{'currentPriceChangePct':5}},
                         {'name':name,'signal':{'currentPriceChangePct':1,'currentTradeChangePct':trade}}]}
        self.assertEqual(market_flow._watch_routes([route('거래감소',-20,95),route('거래증가',20,60)]),['거래증가','거래감소'])


class HistoricalSequenceAuditTest(unittest.TestCase):
    def pattern(self, matrix):
        def signal(price):
            return {'priceChangePct':price,'tradeCount':20,'previousTradeCount':20}
        series=[{9:signal(row[0]),6:signal(row[1]),3:signal(row[2])} for row in matrix]
        return market_flow._historical_route_pattern_from_series(*series,datetime.date(2026,10,1))

    def test_shared_bull_market_is_not_a_distinct_sequence(self):
        pattern=self.pattern([[10.8,2.3,1.2],[8.1,1.9,2.4],[6.9,4.5,1.8]])
        self.assertEqual(pattern['targetRiseCount'],1)
        self.assertEqual(pattern['distinctSequenceCount'],0)
        self.assertEqual(pattern['sequenceAuditCompleteCount'],1)
        case=pattern['evidenceCases'][0]
        self.assertEqual(case['sequenceStatus'],'overlapping_rises')
        self.assertEqual(case['periodComparison'][0]['priceChangePcts'],[10.8,8.1,6.9])
        self.assertEqual(case['periodComparison'][0]['endMonth'],'2026-01')

    def test_distinct_rise_requires_second_and_third_regions_not_to_rise_early(self):
        pattern=self.pattern([[3,2,1],[0,2,3],[0,0.5,4]])
        self.assertEqual(pattern['distinctSequenceCount'],1)
        self.assertEqual(pattern['distinctPrecedingPatternCount'],1)
        self.assertEqual(pattern['evidenceCases'][0]['sequenceStatus'],'confirmed')

    def test_finds_real_three_step_sequence_between_previous_scan_months(self):
        ref = datetime.date(2022, 10, 1)
        # A distinct rise ends in Dec, Mar and June. June is offset four and
        # would not have been checked on the old 3, 6, 9 ... month grid.
        first = datetime.date(2021, 9, 1)
        rows = []
        for change_start in (1, 4, 7):
            values = {
                market_flow._shift_month(first, offset).strftime("%Y-%m"):
                    120 if change_start <= offset <= change_start + 2 else 100
                for offset in range(-3, 11)
            }
            rows.append(trade_rows(values))
        history = market_flow._historical_route_pattern(*rows, ref)
        self.assertTrue(any(case["targetEndMonth"] == "2022-06" and case["distinctSequence"]
                            for case in history["evidenceCases"]))
        self.assertTrue(all(case["targetEndMonth"] < "2022-08" for case in history["evidenceCases"]))

    def test_overlapping_monthly_checks_do_not_inflate_minimum_history(self):
        signal = {"priceChangePct": 2, "tradeCount": 20, "previousTradeCount": 20}
        source = {offset: signal for offset in range(9, 14)}
        middle = {offset: signal for offset in range(6, 11)}
        target = {offset: signal for offset in range(3, 8)}
        history = market_flow._historical_route_pattern_from_series(
            source, middle, target, datetime.date(2026, 10, 1)
        )
        self.assertEqual(history["precedingPatternCount"], 5)
        self.assertEqual(history["nonoverlappingPatternCount"], 2)
        self.assertFalse(history["enoughHistory"])

    def test_target_that_was_already_rising_cannot_prove_a_later_turn(self):
        pattern=self.pattern([[3,2,1],[0,2,3],[2,0.5,4]])
        self.assertEqual(pattern['distinctSequenceCount'],0)
        self.assertEqual(pattern['evidenceCases'][0]['sequenceStatus'],'overlapping_rises')

    def test_missing_cross_period_observation_is_unknown_not_confirmed(self):
        pattern=self.pattern([[3,None,1],[0,2,3],[0,0.5,4]])
        self.assertEqual(pattern['sequenceAuditCompleteCount'],0)
        self.assertEqual(pattern['distinctSequenceCount'],0)
        self.assertEqual(pattern['evidenceCases'][0]['sequenceStatus'],'insufficient_data')

    def test_target_missing_the_rise_threshold_is_a_failed_sequence(self):
        pattern=self.pattern([[3,2,1],[0,2,3],[0,0.5,0.9]])
        self.assertEqual(pattern['distinctPrecedingPatternCount'],1)
        self.assertEqual(pattern['distinctSequenceCount'],0)
        self.assertEqual(pattern['evidenceCases'][0]['sequenceStatus'],'not_completed')


class ConfirmedSequenceOnlyTest(unittest.TestCase):
    def route(self, route_id, confirmed=True, audited=True):
        return {'id':route_id,'status':'waiting','score':50,
                'nodes':[{'name':'앞'},{'name':'중간','signal':{'currentPriceChangePct':5}},
                         {'name':route_id,'signal':{'currentPriceChangePct':1}}],
                'historicalPattern':{'sequenceAuditVersion':1 if audited else 0,
                    'evidenceCases':[{'distinctSequence':confirmed,'sequenceAuditComplete':True,
                                      'sequenceStatus':'confirmed' if confirmed else 'overlapping_rises'}]}}

    def test_unverified_routes_cannot_reappear_from_a_cached_snapshot(self):
        rows=[self.route('확인'),self.route('동반상승',False),self.route('이전캐시',True,False)]
        payload=market_flow._apply_watch_ranking({'routes':rows,'totalRouteCount':3})
        self.assertEqual([r['id'] for r in payload['routes']],['확인'])
        self.assertEqual([r['name'] for r in payload['targetRegions']],['확인'])
        self.assertEqual(payload['watchRouteIds'],['확인'])
        self.assertEqual(payload['totalRouteCount'],1)
        self.assertTrue(payload['confirmedSequencesOnly'])

    def test_no_verified_route_returns_an_explicit_empty_result(self):
        payload=market_flow._apply_watch_ranking({'routes':[self.route('동반상승',False)]})
        self.assertEqual(payload['routes'],[])
        self.assertEqual(payload['targetRegions'],[])
        self.assertEqual(payload['watchRegionCount'],0)
        self.assertEqual(payload['emptyReason'],'no_confirmed_sequence')

    def test_positive_counter_without_an_actual_verified_case_is_excluded(self):
        row=self.route('확인안됨',False)
        row['historicalPattern']['distinctSequenceCount']=5
        self.assertFalse(market_flow._has_confirmed_sequence(row))

    def test_missing_or_incomplete_evidence_is_excluded(self):
        row=self.route('미완료')
        row['historicalPattern']['evidenceCases'][0]['sequenceAuditComplete']=False
        self.assertFalse(market_flow._has_confirmed_sequence(row))

    def test_missing_data_is_not_reported_as_no_historical_pattern(self):
        payload=market_flow._apply_watch_ranking({'routes':[],'partialFetchErrors':1})
        self.assertEqual(payload['emptyReason'],'incomplete_data')

import sys
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

import budget_candidates  # noqa: E402


class BudgetCandidatesTest(unittest.TestCase):
    def setUp(self):
        self.live_price_patch = mock.patch.object(
            budget_candidates.molit_transactions,
            "enabled",
            return_value=False,
        )
        self.live_price_patch.start()

    def tearDown(self):
        self.live_price_patch.stop()

    def test_supplied_apartment_id_resolves_name_variant_without_name_search(self):
        entity = {
            "name": "신트리1단지아파트",
            "apartmentId": "11560100001002",
            "province": "서울특별시",
            "city": "서울시",
            "district": "양천구",
            "legalDong": "신정동",
            "jibun": "1259",
        }
        with mock.patch.object(
            budget_candidates.real_estate_search,
            "APARTMENT_MASTER",
            [entity],
        ), mock.patch.object(
            budget_candidates,
            "_find_entities",
            return_value=[],
        ):
            result = budget_candidates.resolve_apartment_identity(
                "신트리1단지",
                "서울특별시 양천구",
                "신정동",
                "1259",
                identities={"apartmentId": "11560100001002"},
                allow_semantic=False,
            )
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["method"], "exact_id")
        self.assertIs(result["entity"], entity)

    def test_candidate_identity_keeps_official_ids_address_and_aliases(self):
        fields = budget_candidates._candidate_identity_fields(
            {"name": "남성"},
            {
                "name": "남성",
                "aliases": ["남성맨션아파트", "문래동 남성", "남성맨션아파트"],
                "apartmentId": "11560100001002",
                "kaptCode": "A-id",
                "complexNo": "naver-id",
                "province": "서울특별시",
                "district": "영등포구",
                "legalDong": "문래동2가",
                "jibun": "35",
                "address": "서울특별시 영등포구 문래동2가 35",
            },
        )

        self.assertEqual(fields["apartmentId"], "11560100001002")
        self.assertEqual(fields["kaptCode"], "A-id")
        self.assertEqual(fields["complexNo"], "naver-id")
        self.assertEqual(fields["address"], "서울특별시 영등포구 문래동2가 35")
        self.assertEqual(fields["aliases"], ["남성", "남성맨션아파트", "문래동 남성"])

    def test_purchase_power_stretch_includes_up_to_three_percent(self):
        self.assertEqual(budget_candidates._fit_status(10.3, 10)[0], "상한 근접")
        self.assertEqual(budget_candidates._fit_status(10.31, 10)[0], "제외")

    def test_budget_near_sort_key_prefers_prices_close_to_upper_budget(self):
        slightly_over_budget = {
            "name": "조금초과",
            "midPriceEok": 20.1,
            "budgetGapEok": -0.1,
            "_fitRank": 0,
            "_score": 100,
        }
        cheap_high_score = {
            "name": "저가고점수",
            "midPriceEok": 11.0,
            "budgetGapEok": 9.0,
            "_fitRank": 1,
            "_score": 99,
        }
        near_budget = {
            "name": "상한근접",
            "midPriceEok": 19.2,
            "budgetGapEok": 0.8,
            "_fitRank": 0,
            "_score": 70,
        }
        middle_budget = {
            "name": "중간가격",
            "midPriceEok": 16.2,
            "budgetGapEok": 3.8,
            "_fitRank": 0,
            "_score": 95,
        }

        rows = [cheap_high_score, slightly_over_budget, middle_budget, near_budget]
        rows.sort(key=budget_candidates._budget_near_sort_key)

        self.assertEqual(
            [row["name"] for row in rows],
            ["상한근접", "중간가격", "저가고점수", "조금초과"],
        )

    def test_budget_result_sorts_and_filters_24_eok_on_recent_deal(self):
        prices = [
            ("하한미달", 23.51, 24.0),
            ("하한", 23.52, 23.52),
            ("예산근접", 24.05, 26.0),
            ("상한", 24.72, 24.72),
            ("상한초과", 24.73, 24.0),
            ("철산자이더헤리티지", 20.1, 24.0),
        ]
        price_rows = [
            {
                "name": name,
                "region": "강남구",
                "legalDong": "역삼동",
                "jibun": str(index + 1),
                "areaLabel": "전용 59㎡",
                "midPriceEok": estimate,
                "latestDealPriceEok": price,
                "averagePriceEok": estimate,
                "minPriceEok": price,
                "maxPriceEok": price,
                "latestDealDate": "2026-09-14",
                "priceSource": "molit_csv",
                "transactionCount": 3,
            }
            for index, (name, price, estimate) in enumerate(prices)
        ]

        with mock.patch.object(budget_candidates, "_load_price_bands", return_value=price_rows), \
             mock.patch.object(budget_candidates, "_find_entities", return_value=[]), \
             mock.patch.object(budget_candidates.real_estate_search, "APARTMENT_MASTER", []), \
             mock.patch.object(budget_candidates, "_finalize_candidate_rows"), \
             mock.patch.object(budget_candidates.config, "BUDGET_ALL_MATCHES_RESULT_LIMIT", 2):
            result = budget_candidates.budget_candidates(
                "24억", all_matches=True, home_ownership="no_home", first_time="true",
                cash_eok=5, annual_income=9000, mortgage_rate=4.3, purchase_cost_rate=3,
            )

        self.assertEqual(result["totalMatchedCount"], 3)
        self.assertFalse(result["resultLimited"])
        self.assertEqual(
            [row["name"] for row in result["candidates"]],
            ["예산근접", "하한", "상한"],
        )

    def test_jeonse_ratio_uses_bundled_snapshot_when_live_rent_api_fails(self):
        row = {
            "name": "전세후보아파트",
            "region": "성북구",
            "areaLabel": "전용 59㎡",
            "currentEstimateMidPriceEok": 9.4,
            "legalDong": "길음동",
            "jibun": "1281",
        }
        entity = {
            "name": "전세후보아파트",
            "district": "성북구",
            "legalDong": "길음동",
            "jibun": "1281",
        }
        bundled = {
            "latestJeonseDepositEok": 6.7,
            "latestJeonseDate": "2026-07-25",
            "jeonseTransactionCount": 20,
            "jeonseRatioPct": 71.3,
            "jeonseSalePriceBasisEok": 9.4,
        }

        with mock.patch.object(
            budget_candidates.molit_transactions,
            "configured",
            return_value=True,
        ), mock.patch.object(
            budget_candidates,
            "_price_lookup_entity",
            return_value=entity,
        ), mock.patch.object(
            budget_candidates.molit_transactions,
            "jeonse_ratio_for_apartment",
            side_effect=RuntimeError("rent api failed"),
        ), mock.patch.object(
            budget_candidates.molit_transactions,
            "cached_jeonse_ratio_for_apartment",
            return_value=None,
        ), mock.patch.object(
            budget_candidates.molit_transactions,
            "bundled_jeonse_ratio_for_apartment",
            return_value=bundled,
        ):
            result = budget_candidates._apply_jeonse_ratio(row)

        self.assertIs(result, row)
        self.assertEqual(row["jeonseDataStatus"], "bundled")
        self.assertEqual(row["jeonseRatioPct"], 71.3)
        self.assertEqual(row["latestJeonseDepositEok"], 6.7)
        self.assertNotIn("임시 추정", row["jeonseSourceNote"])

    def test_verified_result_analyzes_first_page_and_final_result_fills_the_rest(self):
        entities, price_rows = [], []
        for index in range(14):
            entity = {
                "name": f"생활권지연{index:02d}아파트",
                "dedupeKey": f"defer-{index}",
                "province": "서울특별시",
                "city": "서울시",
                "district": "테스트구",
                "legalDong": "테스트동",
                "address": f"서울특별시 테스트구 테스트동 {index + 1}",
                "households": 1200,
                "approvedAt": "2015-01-01",
            }
            entities.append(entity)
            price_rows.append({
                "name": entity["name"],
                "region": "테스트구",
                "legalDong": "테스트동",
                "jibun": str(index + 1),
                "areaLabel": "전용 59~60㎡",
                "minPriceEok": 9.8,
                "midPriceEok": 9.8 + index / 100,
                "maxPriceEok": 10.0,
                "priceSource": "molit_csv",
                "transactionCount": 8,
                "latestDealDate": "2026-07-01",
                "sourceNote": "국토부 실거래",
            })
        by_name = {entity["name"]: entity for entity in entities}
        analyzed = []
        verified_payloads = []

        def analyze(row, entity):
            analyzed.append(row["name"])
            return {"status": "ready", "apartmentId": row["name"]}

        with mock.patch.object(budget_candidates, "_load_price_bands", return_value=price_rows), \
             mock.patch.object(budget_candidates, "_find_entities",
                               side_effect=lambda name, *_args, **_kwargs: [by_name[name]] if name in by_name else []), \
             mock.patch.object(budget_candidates, "_find_entity",
                               side_effect=lambda name, *_args, **_kwargs: by_name.get(name)), \
             mock.patch.object(budget_candidates.real_estate_search, "APARTMENT_MASTER", entities), \
             mock.patch.object(budget_candidates.molit_transactions, "configured", return_value=False), \
             mock.patch.object(budget_candidates.molit_transactions, "price_band_for_apartment", return_value=None), \
             mock.patch.object(budget_candidates.momentum_signals, "attach_signals"), \
             mock.patch.object(budget_candidates.naver_complex, "attach_links"), \
             mock.patch.object(budget_candidates.future_transformation, "analyze", side_effect=analyze), \
             mock.patch.object(budget_candidates.future_transformation, "public_facts", side_effect=lambda value: value):
            payload = budget_candidates.budget_candidates(
                "10",
                region="테스트구",
                all_matches=True,
                verified_result_callback=verified_payloads.append,
            )
            analyzed_before_defer = list(analyzed)
            deferred = budget_candidates.budget_candidates(
                "10", region="테스트구", all_matches=True,
                defer_report_data=True,
            )
            self.assertEqual(analyzed, analyzed_before_defer, "list must not build reports")
            self.assertTrue(deferred["candidateScoreDataReady"])
            self.assertTrue(all(row["futureTransformation"] == {"status": "pending"}
                                for row in deferred["candidates"]))
            for full, lazy in zip(payload["candidates"], deferred["candidates"]):
                for field in ("name", "areaLabel", "midPriceEok", "policyImpact", "signals", "locationScore", "valuation", "verdict"):
                    self.assertEqual(full.get(field), lazy.get(field), field)

        limit = budget_candidates.FIRST_LOOK_FUTURE_ROW_LIMIT
        verified = verified_payloads[0]["candidates"]
        self.assertEqual(len(verified), 14)
        self.assertTrue(all(row["futureTransformation"]["status"] == "ready" for row in verified[:limit]))
        self.assertTrue(all(row["futureTransformation"] == {"status": "pending"} for row in verified[limit:]))
        # Each candidate is analyzed once, and the final result has every report.
        self.assertEqual(sorted(analyzed), sorted(by_name))
        self.assertEqual(
            [row["futureTransformation"]["apartmentId"] for row in payload["candidates"]],
            [row["name"] for row in payload["candidates"]],
        )
        self.assertEqual([row["name"] for row in verified], [row["name"] for row in payload["candidates"]])

    def test_step_and_direct_search_share_the_same_canonical_candidate_fields(self):
        verified_payloads = []
        entity = {
            "name": "공통파이프라인아파트",
            "dedupeKey": "common-apt",
            "province": "서울특별시",
            "city": "서울시",
            "district": "테스트구",
            "legalDong": "테스트동",
            "address": "서울특별시 테스트구 테스트동 1",
            "households": 1200,
            "approvedAt": "2015-01-01",
        }
        price_row = {
            "name": entity["name"],
            "region": "테스트구",
            "legalDong": "테스트동",
            "jibun": "1",
            "areaLabel": "전용 59~60㎡",
            "minPriceEok": 8.0,
            "midPriceEok": 8.5,
            "averagePriceEok": 8.6,
            "maxPriceEok": 9.0,
            "priceSource": "molit_csv",
            "transactionCount": 8,
            "latestDealDate": "2026-07-01",
            "sourceNote": "국토부 실거래",
        }

        def attach_signals(rows, **_kwargs):
            for row in rows:
                row["signals"] = {
                    "status": "ready",
                    "score": 67,
                    "areaLabel": row.get("areaLabel"),
                }

        def attach_verdicts(rows, budget_eok):
            for row in rows:
                row["verdict"] = {
                    "label": "검토",
                    "budgetEok": budget_eok,
                }

        with mock.patch.object(
            budget_candidates,
            "_load_price_bands",
            return_value=[price_row],
        ), mock.patch.object(
            budget_candidates,
            "_find_entities",
            return_value=[entity],
        ), mock.patch.object(
            budget_candidates,
            "_find_entity",
            return_value=entity,
        ), mock.patch.object(
            budget_candidates.real_estate_search,
            "APARTMENT_MASTER",
            [entity],
        ), mock.patch.object(
            budget_candidates.molit_transactions,
            "configured",
            return_value=False,
        ), mock.patch.object(
            budget_candidates.molit_transactions,
            "price_band_for_apartment",
            return_value=None,
        ), mock.patch.object(
            budget_candidates.momentum_signals,
            "attach_signals",
            side_effect=attach_signals,
        ), mock.patch.object(
            budget_candidates.naver_complex,
            "attach_links",
        ), mock.patch.object(
            budget_candidates.verdicts,
            "attach_verdicts",
            side_effect=attach_verdicts,
        ):
            step_payload = budget_candidates.budget_candidates(
                "8.5",
                region="테스트구",
                min_area=59,
                all_matches=True,
                verified_result_callback=verified_payloads.append,
            )
            direct_candidate = budget_candidates.apartment_candidate_result(
                entity["name"],
                region="테스트구",
                search_region="테스트구",
                budget="8.5",
                min_area=59,
            )

        step_candidate = step_payload["candidates"][0]
        self.assertEqual(len(verified_payloads), 1)
        verified_candidate = verified_payloads[0]["candidates"][0]
        self.assertTrue(verified_payloads[0]["verifiedResultReady"])
        self.assertFalse(verified_payloads[0]["candidateScoreDataReady"])
        self.assertNotIn("signals", verified_candidate)
        self.assertNotIn("locationScore", verified_candidate)
        self.assertNotIn("verdict", verified_candidate)
        self.assertTrue(step_payload["candidateScoreDataReady"])
        common_fields = (
            "resultSchemaVersion",
            "name",
            "region",
            "areaLabel",
            "displayAreaLabel",
            "minPriceEok",
            "midPriceEok",
            "maxPriceEok",
            "priceSource",
            "transactionCount",
            "latestDealDate",
            "policyImpact",
            "signals",
            "verdict",
            "displayName",
            "displayRegion",
            "mapAddress",
            "educationEnvironment",
            "locationScore",
            "reasons",
            "risks",
            "nextChecks",
        )
        self.assertIsNotNone(direct_candidate)
        self.assertEqual(
            {key: step_candidate.get(key) for key in common_fields},
            {key: direct_candidate.get(key) for key in common_fields},
        )

    def test_every_actionable_candidate_price_obeys_three_percent_cap(self):
        price_fields = (
            "latestDealPriceEok",
            "lastObservedDealPriceEok",
            "recent3AdjustedAveragePriceEok",
            "recent3AveragePriceEok",
            "estimatedMidPriceEok",
            "currentEstimateMidPriceEok",
            "midPriceEok",
            "averagePriceEok",
        )
        for field in price_fields:
            with self.subTest(field=field, boundary="included"):
                self.assertFalse(budget_candidates._candidate_over_purchase_cap(
                    {field: 10.3}, 10,
                ))
            with self.subTest(field=field, boundary="excluded"):
                self.assertTrue(budget_candidates._candidate_over_purchase_cap(
                    {field: 10.31}, 10,
                ))

    def test_candidate_cap_uses_latest_sale_before_estimate_or_range_ceiling(self):
        self.assertTrue(budget_candidates._candidate_over_purchase_cap({
            "latestDealPriceEok": 10.4,
            "recent3AdjustedAveragePriceEok": 10.6,
            "estimatedMidPriceEok": 10.0,
        }, 10))
        self.assertFalse(budget_candidates._candidate_over_purchase_cap({
            "midPriceEok": 10.0,
            "maxPriceEok": 12.0,
        }, 10))
        self.assertTrue(budget_candidates._candidate_over_purchase_cap({
            "maxPriceEok": 10.51,
        }, 10))

    def test_fast_cached_seed_rows_exclude_prices_over_stretch_cap(self):
        entries = [
            (
                {
                    "name": "상한초과",
                    "region": "은평구",
                    "midPriceEok": 0,
                    "_budgetEok": 10,
                    "_liveLookup": True,
                },
                {"name": "상한초과"},
            ),
            (
                {
                    "name": "상한근접",
                    "region": "은평구",
                    "midPriceEok": 0,
                    "_budgetEok": 10,
                    "_liveLookup": True,
                },
                {"name": "상한근접"},
            ),
            (
                {
                    "name": "최근거래상한초과",
                    "region": "은평구",
                    "midPriceEok": 0,
                    "_budgetEok": 10,
                    "_liveLookup": True,
                },
                {"name": "최근거래상한초과"},
            ),
            (
                {
                    "name": "가격미확인",
                    "region": "은평구",
                    "midPriceEok": 0,
                    "_budgetEok": 10,
                    "_liveLookup": True,
                },
                {"name": "가격미확인"},
            ),
        ]
        live_bands = {
            "상한초과": {"midPriceEok": 10.51},
            "상한근접": {"midPriceEok": 10.3},
            "최근거래상한초과": {
                "midPriceEok": 10.0,
                "latestDealPriceEok": 12.0,
            },
            "가격미확인": None,
        }
        filtered = {"price": 0}

        def cached(row, _entity, _min_area):
            return live_bands[row["name"]]

        def apply_band(row, live):
            row.update(live)
            return row

        with mock.patch.object(
            budget_candidates,
            "_cached_live_band_for_seed",
            side_effect=cached,
        ), mock.patch.object(
            budget_candidates,
            "_apply_live_band",
            side_effect=apply_band,
        ), mock.patch.object(
            budget_candidates,
            "_candidate_score",
            return_value=1,
        ):
            rows = budget_candidates._fast_cached_seed_rows(
                entries,
                min_area=0,
                budget_eok=10,
                purpose="",
                priority="",
                commute="",
                price_strategy="stretch",
                filtered=filtered,
            )

        self.assertEqual([row["name"] for row in rows], ["상한근접", "가격미확인"])
        self.assertNotIn("_liveLookup", rows[0])
        self.assertTrue(rows[1]["_liveLookup"])
        self.assertEqual(filtered["price"], 2)

    def test_region_adjacency_normalizes_general_districts_and_prefixed_regions(self):
        adjacency = budget_candidates.region_adjacency

        self.assertEqual(adjacency.normalize_region("경기도 성남시 분당구"), "성남시")
        self.assertEqual(adjacency.normalize_region("서울특별시 강남구"), "강남구")
        self.assertEqual(adjacency.normalize_region("서울시"), "")
        self.assertIn("서초구", adjacency.adjacent_to(["강남구"]))

    def test_map_address_prefers_precise_master_address(self):
        address = budget_candidates._map_address(
            {"region": "성남중원구", "legalDong": "금광동", "jibun": "2600"},
            {"address": "경기도 성남시 중원구 금광동 2600"},
        )

        self.assertEqual(address, "경기도 성남시 중원구 금광동 2600")

    def test_map_address_falls_back_to_candidate_location_fields(self):
        address = budget_candidates._map_address(
            {"region": "성남중원구", "legalDong": "금광동", "jibun": "2600"},
        )

        self.assertEqual(address, "성남중원구 금광동 2600")

    def test_nearby_collection_uses_cheapest_band_and_deduplicates_complex(self):
        bucket = {}
        nearby_keys = {budget_candidates.real_estate_search.compact("서초구")}
        base = {
            "name": "테스트아파트",
            "region": "서초구",
            "priceSource": "molit_csv",
            "areaLabel": "전용 59㎡",
        }

        budget_candidates._collect_nearby_candidate(
            bucket, nearby_keys, {**base, "midPriceEok": 9.0}, None, 0, 0, 0,
        )
        budget_candidates._collect_nearby_candidate(
            bucket, nearby_keys, {**base, "midPriceEok": 8.5, "areaLabel": "전용 84㎡"}, None, 0, 0, 0,
        )
        budget_candidates._collect_nearby_candidate(
            bucket, nearby_keys,
            {**base, "name": "수동가격단지", "midPriceEok": 7.0, "priceSource": "manual"},
            None, 0, 0, 0,
        )

        entries = list(bucket["서초구"].values())
        self.assertEqual(len(entries), 2)
        self.assertEqual(next(item for item in entries if item["name"] == "테스트아파트")["price"], 8.5)
        self.assertFalse(next(item for item in entries if item["name"] == "수동가격단지")["verifiedPrice"])

    def test_nearby_suggestions_use_each_regions_own_purchase_ceiling(self):
        bucket = {
            "서초구": {("name", "a"): {"name": "A", "price": 8.0}},
            "송파구": {("name", "b"): {"name": "B", "price": 8.0}},
        }
        ceilings = {"서초구": 0.0, "송파구": 8.0}

        with mock.patch.object(
            budget_candidates.policy_evaluator,
            "estimated_purchase_ceiling",
            side_effect=lambda _profile, regions: ceilings[regions[0]],
        ) as estimate:
            suggestions = budget_candidates._nearby_region_suggestions(
                bucket, ["서초구", "송파구"], {}, True, 10.0,
            )

        self.assertEqual([item["region"] for item in suggestions], ["송파구"])
        self.assertEqual(suggestions[0]["hop"], 1)
        self.assertEqual(estimate.call_count, 2)

    def test_empty_budget_result_includes_nearby_region_candidates(self):
        price_rows = [
            {
                "name": "서초테스트",
                "region": "서초구",
                "legalDong": "서초동",
                "jibun": "1",
                "midPriceEok": 4.8,
                "averagePriceEok": 4.8,
                "minPriceEok": 4.7,
                "maxPriceEok": 4.9,
                "priceSource": "manual",
                "areaLabel": "전용 59㎡",
            },
        ]
        with mock.patch.object(budget_candidates, "_load_price_bands", return_value=price_rows), \
             mock.patch.object(budget_candidates.real_estate_search, "APARTMENT_MASTER", []), \
             mock.patch.object(budget_candidates, "_find_entities", return_value=[]):
            result = budget_candidates.budget_candidates(
                "5억", region="강남구", fast_mode=True,
            )

        self.assertEqual(result["candidates"], [])
        self.assertEqual(result["nearbyRegionsVersion"], 3)
        self.assertEqual(result["nearbyRegions"][0]["region"], "서초구")
        self.assertEqual(result["nearbyRegions"][0]["count"], 1)
        self.assertEqual(result["nearbyRegions"][0]["minPriceEok"], 4.8)

    def test_all_matches_response_suggests_nearby_when_policy_rows_are_hidden(self):
        price_rows = [
            {
                "name": "강남테스트",
                "region": "강남구",
                "legalDong": "역삼동",
                "jibun": "1",
                "midPriceEok": 10.0,
                "averagePriceEok": 10.0,
                "minPriceEok": 7.8,
                "maxPriceEok": 8.2,
                "priceSource": "molit_csv",
                "areaLabel": "전용 59㎡",
            },
            {
                "name": "서초테스트",
                "region": "서초구",
                "legalDong": "서초동",
                "jibun": "1",
                "midPriceEok": 5.0,
                "averagePriceEok": 5.0,
                "minPriceEok": 4.8,
                "maxPriceEok": 5.2,
                "priceSource": "manual",
                "areaLabel": "전용 59㎡",
            },
        ]
        with mock.patch.object(budget_candidates, "_load_price_bands", return_value=price_rows), \
             mock.patch.object(budget_candidates.real_estate_search, "APARTMENT_MASTER", []), \
             mock.patch.object(budget_candidates, "_find_entities", return_value=[]):
            result = budget_candidates.budget_candidates(
                "10억", region="강남구", all_matches=True, fast_mode=True,
            )

        self.assertEqual(len(result["candidates"]), 1)
        self.assertEqual(result["candidates"][0]["policyImpact"]["status"], "needs_input")
        self.assertEqual(result["nearbyRegions"][0]["region"], "서초구")
        self.assertEqual(result["nearbyRegions"][0]["referencePriceCount"], 1)

    def test_fast_mode_keeps_first_look_candidate_without_policy_price(self):
        entity = {
            "name": "빠른후보",
            "dedupeKey": "fast-look",
            "district": "강남구",
            "legalDong": "역삼동",
            "jibun": "1",
            "households": 1000,
        }
        price_rows = [{
            "name": "빠른후보",
            "region": "강남구",
            "legalDong": "역삼동",
            "jibun": "1",
            "areaLabel": "전용 59㎡",
            "priceSource": "manual",
        }]

        with mock.patch.object(budget_candidates, "_load_price_bands", return_value=price_rows), \
             mock.patch.object(budget_candidates.real_estate_search, "APARTMENT_MASTER", []), \
             mock.patch.object(budget_candidates, "_find_entities", return_value=[entity]), \
             mock.patch.object(budget_candidates, "_apply_stored_live_price"), \
             mock.patch.object(budget_candidates.location_scores, "attach_scores"), \
             mock.patch.object(budget_candidates.verdicts, "attach_verdicts"):
            result = budget_candidates.budget_candidates(
                "10억",
                region="강남구",
                fast_mode=True,
                home_ownership="no_home",
                first_time="true",
                cash_eok="5",
                annual_income="9000",
                mortgage_rate="4.3",
            )

        self.assertEqual(len(result["candidates"]), 1)
        self.assertIsNone(result["candidates"][0]["policyImpact"])
        self.assertEqual(result["candidates"][0]["fitStatus"], "가격 확인 필요")

    def test_aggregate_master_row_can_signal_a_nearby_region(self):
        price_rows = [{
            "name": "서초집계단지",
            "region": "서초구",
            "midPriceEok": 5.0,
            "averagePriceEok": 5.0,
            "minPriceEok": 4.8,
            "maxPriceEok": 5.2,
            "priceSource": "manual",
            "areaLabel": "전용 84㎡",
        }]
        aggregate_entity = {
            "name": "서초집계단지",
            "district": "서초구",
            "households": 1000,
            "aggregate": True,
        }
        with mock.patch.object(budget_candidates, "_load_price_bands", return_value=price_rows), mock.patch.object(
            budget_candidates, "_find_entities", return_value=[aggregate_entity],
        ):
            result = budget_candidates.budget_candidates(
                "5억", region="강남구", min_area=84, min_households=500, fast_mode=True,
            )

        self.assertEqual(result["candidates"], [])
        self.assertEqual(result["nearbyRegions"][0]["region"], "서초구")
        self.assertEqual(result["nearbyRegions"][0]["referencePriceCount"], 1)

    def test_full_empty_result_uses_cached_live_prices_for_nearby_regions(self):
        entity = {
            "name": "서초캐시단지",
            "district": "서초구",
            "households": 700,
            "constructionYear": 2015,
        }
        live_band = {
            "name": "서초캐시단지",
            "region": "서초구",
            "areaLabel": "전용 84~85㎡",
            "midPriceEok": 4.8,
            "averagePriceEok": 4.8,
            "minPriceEok": 4.7,
            "maxPriceEok": 4.9,
            "transactionCount": 3,
            "latestDealDate": "2026-07-01",
        }
        with mock.patch.object(budget_candidates, "_load_price_bands", return_value=[]), \
             mock.patch.object(budget_candidates.real_estate_search, "APARTMENT_MASTER", [entity]), \
             mock.patch.object(
                 budget_candidates.molit_transactions,
                 "cached_price_band_for_apartment",
                 return_value=live_band,
             ) as cached_lookup:
            result = budget_candidates.budget_candidates(
                "5억",
                region="강남구",
                min_area=84,
                min_households=500,
                fast_mode=False,
            )

        self.assertEqual(result["candidates"], [])
        self.assertEqual(result["nearbyRegionsVersion"], 3)
        self.assertEqual(result["nearbyRegions"][0]["region"], "서초구")
        self.assertEqual(result["nearbyRegions"][0]["verifiedPriceCount"], 1)
        cached_lookup.assert_called_once_with(
            "서초캐시단지",
            region="서초구",
            area_label="전용 84~85㎡",
            entity=entity,
        )

    def test_missing_purchase_power_inputs_are_rejected(self):
        result = budget_candidates.budget_candidates("예산 미정")
        self.assertEqual(result["status"], 400)
        self.assertIn("자기자금", result["error"])

    def test_city_name_matches_district_price_rows(self):
        result = budget_candidates.budget_candidates(
            "16.55억",
            region="성남시",
            purpose="live",
            priority="transport",
            commute="강남역",
            move_timing="within_1y",
            limit=3,
        )

        names = [row["name"] for row in result["candidates"]]
        self.assertGreaterEqual(len(names), 1)
        self.assertIn("산성역 포레스티아", names)
        forestia = next(row for row in result["candidates"] if row["name"] == "산성역 포레스티아")
        self.assertEqual(forestia["households"], 4089)
        self.assertEqual(result["purposeLabel"], "실거주")
        self.assertEqual(result["moveTimingLabel"], "1년 안")

    def test_candidate_explains_commute_and_data_limit(self):
        result = budget_candidates.budget_candidates(
            "16.55억",
            region="성남시",
            purpose="live",
            priority="transport",
            commute="강남역",
            move_timing="within_1y",
            limit=1,
        )
        candidate = result["candidates"][0]

        self.assertTrue(candidate["commuteMatched"])
        self.assertTrue(any("권역 기준" in item for item in candidate["reasons"]))
        self.assertTrue(any("실제 출근 시간" in item for item in candidate["risks"]))
        self.assertEqual(candidate["priceSource"], "molit_reference")

    def test_recent_deal_gap_adds_a_cautious_review_comment(self):
        candidate = budget_candidates._decision_support(
            {
                "_budgetEok": 12,
                "midPriceEok": 10.0,
                "latestDealPriceEok": 10.0,
                "recentMedianPriceEok": 8.5,
                "transactionCount": 8,
                "priceSource": "molit",
                "priceIdentityVerified": True,
            },
            {}, "", "", "", "", "stretch", "",
        )

        self.assertTrue(any("18% 차이" in item and "신중 검토" in item for item in candidate["risks"]))

    def test_stale_manual_prices_without_a_last_deal_are_not_used_as_budget_candidates(self):
        result = budget_candidates.budget_candidates(
            "20억",
            region="성남수정구",
            purpose="live",
            limit=6,
        )

        self.assertGreater(result["noLastDealCount"], 0)
        self.assertTrue(all(row["priceSource"] in budget_candidates.VERIFIED_PRICE_SOURCES for row in result["candidates"]))

    def test_forestia_recent_84_price_is_not_a_twelve_eok_candidate(self):
        result = budget_candidates.budget_candidates(
            "12억",
            region="성남수정구",
            purpose="live",
            limit=6,
        )

        self.assertNotIn("산성역 포레스티아", [row["name"] for row in result["candidates"]])
        forestia = next(row for row in budget_candidates._load_price_bands() if row["name"] == "산성역 포레스티아")
        self.assertEqual(forestia["minPriceEok"], 15.5)
        self.assertEqual(forestia["midPriceEok"], 16.55)
        self.assertEqual(forestia["maxPriceEok"], 17.0)

    def test_seoul_nine_eok_uses_official_small_apartment_trades(self):
        result = budget_candidates.budget_candidates(
            "9억",
            region="서울시",
            purpose="live",
            priority="transport",
            commute="광화문",
            move_timing="within_1y",
            limit=3,
        )

        self.assertEqual(len(result["candidates"]), 3)
        self.assertEqual(result["livePriceCount"], 3)
        self.assertTrue(all(row["priceSource"] == "molit_csv" for row in result["candidates"]))
        self.assertTrue(all(row["transactionCount"] >= 3 for row in result["candidates"]))
        self.assertTrue(all(row["fitStatus"] != "제외" for row in result["candidates"]))

    def test_investment_profile_shows_missing_cost_inputs(self):
        result = budget_candidates.budget_candidates(
            "16.55억",
            region="성남시",
            purpose="invest",
            priority="price_buffer",
            move_timing="flexible",
            limit=1,
        )
        candidate = result["candidates"][0]

        self.assertEqual(result["purposeLabel"], "투자 검토")
        self.assertTrue(any("전세가율" in item for item in candidate["risks"]))

    def test_complex_name_is_not_mistaken_for_its_region(self):
        self.assertFalse(budget_candidates._matches_region(
            {"name": "강남팰리스", "region": "송파구"},
            {"city": "서울특별시", "district": "송파구", "legalDong": "가락동"},
            "강남구",
        ))

    def test_seoul_filter_rejects_gyeonggi_general_districts(self):
        self.assertFalse(budget_candidates._matches_region(
            {"name": "산성역 포레스티아", "region": "성남수정구"},
            {"province": "경기도", "city": "성남시", "district": "성남수정구"},
            "서울시",
        ))
        self.assertFalse(budget_candidates._matches_region(
            {"name": "수원역푸르지오자이", "region": "수원팔달구"},
            {"province": "경기도", "city": "수원시", "district": "수원팔달구"},
            "서울시",
        ))

    def test_seoul_filter_accepts_seoul_city_and_district_fallback(self):
        self.assertTrue(budget_candidates._matches_region(
            {"name": "서울 단지", "region": "강남구"},
            {"province": "서울특별시", "city": "서울시", "district": "강남구"},
            "서울시",
        ))
        self.assertTrue(budget_candidates._matches_region(
            {"name": "서울 단지", "region": "중랑구"},
            None,
            "서울시",
        ))

    def test_gyeonggi_filter_accepts_province_and_region_fallback(self):
        self.assertTrue(budget_candidates._matches_region(
            {"name": "경기 단지", "region": "성남수정구"},
            {"province": "경기도", "city": "성남시", "district": "성남수정구"},
            "경기도",
        ))
        self.assertTrue(budget_candidates._matches_region(
            {"name": "경기 단지", "region": "수원팔달구"},
            None,
            "경기도",
        ))
        self.assertFalse(budget_candidates._matches_region(
            {"name": "서울 단지", "region": "강남구"},
            {"province": "서울특별시", "city": "서울시", "district": "강남구"},
            "경기도",
        ))

    def test_condition_profile_exposes_filters_and_score_evidence(self):
        result = budget_candidates.budget_candidates(
            "9억",
            region="서울시",
            purpose="live",
            priority="transport",
            commute="광화문",
            price_strategy="balanced",
            min_area="59",
            min_households="1000",
            max_building_age="30",
            limit=3,
        )

        self.assertEqual(result["priceStrategy"], "balanced")
        self.assertGreater(result["eligibleCount"], 0)
        self.assertGreater(result["filterSummary"]["households"], 0)
        candidate = result["candidates"][0]
        self.assertGreater(candidate["matchScore"], 0)
        self.assertTrue(any(item["kind"] == "confidence" for item in candidate["scoreBreakdown"]))
        self.assertIn(candidate["matchLabel"], {"매우 잘 맞아요", "대체로 잘 맞아요", "보통이에요", "조건을 더 확인해보세요"})
        self.assertTrue(candidate["matchSummary"])
        self.assertGreaterEqual(candidate["buildingAge"], 1)

    def test_unverified_priority_is_not_presented_as_a_match(self):
        result = budget_candidates.budget_candidates(
            "9억",
            region="서울시",
            purpose="live",
            priority="school",
            limit=1,
        )

        candidate = result["candidates"][0]
        self.assertFalse(any("학군 우선 조건" in item for item in candidate["reasons"]))
        self.assertTrue(any("학군" in item and "반영하지" in item for item in candidate["risks"]))

    def test_policy_impact_is_attached_to_each_candidate(self):
        result = budget_candidates.budget_candidates(
            "9억",
            region="서울시",
            home_ownership="no_home",
            cash_eok="8",
            limit=1,
        )

        candidate = result["candidates"][0]
        self.assertTrue(candidate["policyImpact"]["isRegulated"])
        self.assertEqual(candidate["policyImpact"]["asOf"], budget_candidates.policy_evaluator.load_policy_snapshot()["asOf"])
        self.assertEqual(result["policySnapshot"]["cashEok"], 8)

    def test_multiple_purposes_priorities_and_commutes_are_combined(self):
        result = budget_candidates.budget_candidates(
            "9억",
            region="서울시",
            purpose="live,move",
            priority="transport,price_buffer",
            commute="광화문,여의도",
            limit=1,
        )

        self.assertEqual(result["purposeLabel"], "실거주 · 갈아타기")
        self.assertEqual(result["priorityLabel"], "교통·접근성 · 예산 여유")
        self.assertIn("광화문", result["commute"])
        self.assertTrue(any(item["label"] == "생활권" for item in result["candidates"][0]["scoreBreakdown"]))

    def test_empty_priority_remains_neutral(self):
        result = budget_candidates.budget_candidates(
            "9억",
            region="서울시",
            purpose="live",
            priority="",
            limit=1,
        )

        self.assertEqual(result["priority"], "")
        self.assertEqual(result["priorityLabel"], "")

    def test_detail_region_does_not_match_other_districts_in_same_city(self):
        yeongtong = {"province": "경기도", "city": "수원시", "district": "수원영통구"}
        gwonseon = {"province": "경기도", "city": "수원시", "district": "수원권선구"}
        self.assertTrue(budget_candidates._matches_region({}, yeongtong, "수원시 영통구"))
        self.assertFalse(budget_candidates._matches_region({}, gwonseon, "수원시 영통구"))
        self.assertTrue(budget_candidates._matches_region({}, gwonseon, "수원시"))

    def test_multiple_regions_use_or_matching(self):
        result = budget_candidates.budget_candidates(
            "12억",
            region="서울시,성남시",
            purpose="live",
            limit=6,
        )

        self.assertGreater(len(result["candidates"]), 0)
        self.assertEqual(result["region"], "서울시,성남시")

    def test_cash_short_candidates_are_excluded_from_default_results(self):
        result = budget_candidates.budget_candidates(
            "9억",
            region="서울시",
            home_ownership="no_home",
            cash_eok="1",
            limit=6,
        )

        self.assertEqual(result["candidates"], [])
        self.assertGreater(result["policyExcludedCount"], 0)
        self.assertGreater(len(result["policyExcludedCandidates"]), 0)
        self.assertTrue(all(row["policyImpact"]["status"] != "possible" for row in result["policyExcludedCandidates"]))
        self.assertIn("통과한 후보가 없", result["message"])

    def test_cash_sufficient_candidates_remain_in_default_results(self):
        result = budget_candidates.budget_candidates(
            "9억",
            region="서울시",
            home_ownership="no_home",
            cash_eok="8",
            limit=3,
        )

        self.assertEqual(len(result["candidates"]), 3)
        self.assertTrue(all(row["policyImpact"]["status"] == "possible" for row in result["candidates"]))

    def test_budget_candidate_does_not_wait_for_naver_complex_resolution(self):
        result = budget_candidates.budget_candidates(
            "9억",
            region="서울시",
            home_ownership="no_home",
            limit=1,
        )

        candidate = result["candidates"][0]
        # 번들 연결표에 있는 단지는 네트워크 보강을 기다리지 않고 바로 연다.
        if candidate.get("naverLinkKind"):
            self.assertEqual(candidate["naverLinkKind"], "complex")
        self.assertTrue(candidate.get("naverPropertyQuery"))

    def test_naver_link_uses_unique_name_without_internal_region_tokens(self):
        entity = budget_candidates._find_entity("산성역 헤리스톤", "성남수정구")
        link = budget_candidates._naver_property_link(
            {"name": "산성역 헤리스톤", "region": "성남수정구"},
            entity,
        )

        self.assertEqual(link["naverPropertyQuery"], "산성역 헤리스톤")

    def test_naver_link_uses_bundled_complex_number_before_background_lookup(self):
        link = budget_candidates._naver_property_link(
            {"name": "동성3", "region": "중랑구"},
            {
                "name": "동성3",
                "aliases": ["동성아파트"],
                "legalDong": "신내동",
                "jibun": "618",
            },
        )

        self.assertEqual(link["naverComplexNo"], "813")
        self.assertEqual(link["naverComplexName"], "동성3차")
        self.assertEqual(
            link["naverPropertyUrl"],
            "https://fin.land.naver.com/complexes/813",
        )

    def test_find_entity_accepts_city_district_spacing_variants(self):
        entity = budget_candidates._find_entity("산성역포레스티아", "성남시 수정구")

        self.assertIsNotNone(entity)
        self.assertEqual(entity["name"], "산성역 포레스티아")
        self.assertEqual(entity["district"], "성남수정구")
        self.assertEqual(entity["legalDong"], "신흥동")

    def test_find_entity_accepts_xi_brand_typo(self):
        entity = budget_candidates._find_entity("서울숲 리버뷰 ZI")

        self.assertIsNotNone(entity)
        self.assertEqual(entity["name"], "서울숲리버뷰자이")
        self.assertEqual(entity["district"], "성동구")
        self.assertEqual(entity["legalDong"], "행당동")
        self.assertEqual(entity["households"], 858)

    def test_naver_link_disambiguates_generic_name_and_removes_floor_marker(self):
        generic = budget_candidates._naver_property_link(
            {"name": "현대", "region": "구로구"},
            {"legalDong": "개봉동"},
        )
        floor = budget_candidates._naver_property_link(
            {"name": "상계주공3(고층)", "region": "노원구"},
            {"legalDong": "상계동"},
        )

        self.assertEqual(generic["naverPropertyQuery"], "개봉동 현대")
        self.assertEqual(floor["naverPropertyQuery"], "상계주공3단지")

    def test_naver_link_restores_numbered_complex_suffix_and_trailing_quote(self):
        link = budget_candidates._naver_property_link(
            {"name": '관악산벽산타운5"', "region": "금천구"},
            {"legalDong": "시흥동"},
        )

        self.assertEqual(link["naverPropertyQuery"], "관악산벽산타운5단지")

    def test_naver_link_adds_location_to_short_name_with_apartment_suffix(self):
        link = budget_candidates._naver_property_link(
            {"name": "계룡아파트", "region": "금천구"},
            {"legalDong": "시흥동"},
        )

        self.assertEqual(link["naverPropertyQuery"], "시흥동 계룡아파트")

    def test_naver_link_uses_canonical_name_for_public_data_alias(self):
        link = budget_candidates._naver_property_link(
            {"name": "대우디오빌", "region": "강남구"},
            {"name": "대우양재디오빌", "legalDong": "도곡동"},
        )

        self.assertEqual(link["naverPropertyQuery"], "대우양재디오빌")

    def test_ambiguous_public_data_alias_is_not_used_as_candidate(self):
        matches = budget_candidates._find_entities("대우디오빌", "강남구")
        self.assertGreater(len(matches), 1)

        result = budget_candidates.budget_candidates(
            "20억",
            region="강남구",
            home_ownership="no_home",
            limit=20,
        )
        result_names = [
            row["name"]
            for row in [*result["candidates"], *result.get("policyExcludedCandidates", [])]
        ]

        self.assertNotIn("대우디오빌", result_names)
        self.assertGreater(result["filterSummary"]["identity"], 0)

    def test_exact_dong_and_jibun_resolve_when_feed_name_differs_from_master(self):
        matches = budget_candidates._find_entities(
            "현대",
            "서대문구",
            "홍은동",
            "202-5",
        )

        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["name"], "현대(1,2차)")
        self.assertEqual(matches[0]["jibun"], "202-5")

        resolution = budget_candidates.resolve_apartment_identity(
            "현대",
            "서대문구",
            "홍은동",
            "202-5",
        )
        self.assertEqual(resolution["status"], "matched")
        self.assertEqual(resolution["method"], "exact_location")

    def test_single_digit_jibun_does_not_match_longer_address_suffixes(self):
        matches = budget_candidates._find_entities(
            "래미안 원베일리",
            "서초구",
            "반포동",
            "1",
        )

        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["name"], "래미안 원베일리")
        self.assertEqual(matches[0]["jibun"], "1")
        self.assertIsNotNone(
            budget_candidates._price_lookup_entity({
                "name": "래미안 원베일리",
                "region": "서초구",
                "legalDong": "반포동",
                "jibun": "1",
            })
        )

    def test_structured_identity_uses_jev_only_for_ambiguous_candidates(self):
        entities = [
            {"name": "현대1", "district": "서대문구", "legalDong": "홍은동", "jibun": "1"},
            {"name": "현대2", "district": "서대문구", "legalDong": "홍은동", "jibun": "2"},
        ]
        with mock.patch.object(
            budget_candidates,
            "_find_entities",
            return_value=entities,
        ), mock.patch.object(
            budget_candidates.typesafe_jev,
            "choose_apartment_identity",
            return_value={
                "status": "matched",
                "selectedIndex": 1,
                "selectionProbability": 0.93,
                "confidence": 0.89,
                "probabilities": {"candidate_0": 0.05, "candidate_1": 0.93, "no_match": 0.02},
            },
        ):
            resolution = budget_candidates.resolve_apartment_identity(
                "홍은동 현대",
                "서대문구",
                "홍은동",
            )

        self.assertEqual(resolution["status"], "matched")
        self.assertEqual(resolution["method"], "typesafe_jev")
        self.assertEqual(resolution["entity"]["name"], "현대2")
        self.assertEqual(resolution["candidateCount"], 2)

    def test_generic_complex_display_name_includes_location_without_jibun(self):
        entity = budget_candidates._find_entity("벽산", "금천구")
        display_name = budget_candidates._candidate_display_name(
            {"name": "벽산", "region": "금천구"},
            entity,
        )

        self.assertEqual(display_name, "시흥동 벽산아파트")

    def test_complex_aliases_are_deduplicated_by_master_identity(self):
        rows = [
            {"name": "삼부컨비니언", "region": "성북구", "legalDong": "길음동", "jibun": "1276"},
            {"name": "돈암2-1 삼부아파트", "region": "성북구", "legalDong": "길음동", "jibun": "1276"},
        ]

        self.assertEqual(len(budget_candidates._dedupe_candidate_rows(rows)), 1)

    def test_presale_entity_with_jibun_holds_score_until_trades_exist(self):
        matches = budget_candidates._find_entities(
            "산성역 헤리스톤",
            "성남수정구",
            "산성동",
            "1336",
        )

        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["status"], "분양권")
        def candidate():
            return budget_candidates.apartment_candidate_result(
                "산성역 헤리스톤", region="성남수정구", legal_dong="산성동",
                jibun="1336", area="74", min_households=0, max_building_age=0,
            )

        with mock.patch.object(budget_candidates.molit_transactions, "price_band_for_apartment", return_value=None), \
                mock.patch.object(budget_candidates, "_apply_last_observed_deal"):
            self.assertIsNone(candidate()["locationScore"]["score"])

        trade = {
            "areaLabel": "74", "latestDealExclusiveArea": 74.96, "latestDealPriceEok": 12.5,
            "latestDealDate": "2026-10-01", "latestDealFloor": "8", "transactionCount": 3,
            "midPriceEok": 12.4, "minPriceEok": 12, "maxPriceEok": 12.5,
        }
        with mock.patch.object(budget_candidates.molit_transactions, "price_band_for_apartment", return_value=trade):
            result = candidate()
        self.assertEqual(result["latestDealPriceEok"], 12.5)
        self.assertIsNotNone(result)
        self.assertEqual(result["status"], "분양권")
        self.assertEqual(result["jibun"], "1336")
        self.assertEqual(result["locationScore"]["status"], "insufficient")
        self.assertIsNone(result["locationScore"]["score"])
        self.assertIn("signals", result)

    def test_parent_complex_does_not_claim_numbered_alias_location(self):
        parent = budget_candidates._find_entity("산성역 자이푸르지오", "성남수정구")
        alias_keys = budget_candidates._entity_alias_keys(parent)
        self.assertNotIn("산성역자이푸르지오2단지", alias_keys)
        matches = budget_candidates._find_entities(
            "산성역자이푸르지오2단지", "성남수정구", "신흥동", "6963",
        )
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["name"], "산성역자이푸르지오 2단지")
        self.assertEqual(matches[0]["jibun"], "6963")

    def test_budget_is_automatically_derived_when_not_entered(self):
        result = budget_candidates.budget_candidates(
            "",
            region="서울시",
            home_ownership="no_home",
            cash_eok="3",
            annual_income="8000",
            mortgage_rate="4.2",
            loan_term_years="30",
            purchase_cost_rate="4",
            limit=3,
        )

        self.assertEqual(result["budgetSource"], "calculated")
        self.assertLess(result["budgetEok"], 15)
        self.assertEqual(result["policySnapshot"]["estimatedPurchaseCeilingEok"], result["budgetEok"])

    def test_input_purchase_power_remains_the_candidate_search_cap(self):
        result = budget_candidates.budget_candidates(
            "8.9억",
            region="은평구",
            home_ownership="no_home",
            cash_eok="5",
            annual_income="8000",
            mortgage_rate="4.2",
            loan_term_years="30",
            purchase_cost_rate="0",
            limit=3,
        )

        self.assertEqual(result["budgetSource"], "input")
        self.assertEqual(result["budgetEok"], 8.9)
        self.assertEqual(result["policySnapshot"]["estimatedPurchaseCeilingEok"], result["budgetEok"])

    def test_candidate_price_uses_exact_older_trade_when_recent_window_is_empty(self):
        row = {"name": "검증단지", "region": "동대문구", "areaLabel": "전용 84㎡"}
        entity = {"apartmentId": "verified", "legalDong": "용두동", "jibun": "1"}
        stale_band = {"lookbackMonths": 36, "transactionCount": 1}
        lookbacks = []

        def price_band(*_args, **kwargs):
            lookbacks.append(kwargs.get("lookback_months"))
            return stale_band if kwargs.get("lookback_months") == 36 else None

        with mock.patch.object(budget_candidates, "_price_lookup_entity", return_value=entity), \
             mock.patch.object(
                 budget_candidates.molit_transactions,
                 "price_band_for_apartment",
                 side_effect=price_band,
             ), \
             mock.patch.object(budget_candidates, "_apply_live_band", return_value=row) as apply:
            result = budget_candidates._apply_live_price(row)

        self.assertIs(result, row)
        self.assertEqual(lookbacks, [None, 36])
        self.assertEqual(apply.call_args.args[1], stale_band)


class RegionMatchTest(unittest.TestCase):
    """이름이 부분적으로 겹치는 다른 지역이 후보에 섞이면 안 된다."""

    def _entity(self, district, legal_dong):
        return {
            "province": "경기도",
            "city": district,
            "district": district,
            "legalDong": legal_dong,
        }

    def _matches(self, entity, region):
        return budget_candidates._matches_region(
            {"region": entity["district"]}, entity, region
        )

    def test_yangju_is_not_matched_by_namyangju(self):
        yangju = self._entity("양주시", "옥정동")
        self.assertFalse(self._matches(yangju, "남양주시"))
        self.assertTrue(self._matches(yangju, "양주시"))

    def test_namyangju_is_not_matched_by_yangju(self):
        namyangju = self._entity("남양주시", "호평동")
        self.assertFalse(self._matches(namyangju, "양주시"))
        self.assertTrue(self._matches(namyangju, "남양주시"))

    def test_parent_region_still_matches_child_district(self):
        suwon = self._entity("수원영통구", "매탄동")
        self.assertTrue(self._matches(suwon, "수원"))
        self.assertTrue(self._matches(suwon, "수원시"))
        self.assertTrue(self._matches(suwon, "수원영통구"))

    def test_nickname_inside_district_still_matches(self):
        bundang = self._entity("성남분당구", "정자동")
        self.assertTrue(self._matches(bundang, "분당"))

    def test_seoul_districts_do_not_collide(self):
        jungnang = {
            "province": "서울특별시",
            "city": "서울특별시",
            "district": "중랑구",
            "legalDong": "면목동",
        }
        self.assertFalse(
            budget_candidates._matches_region(
                {"region": "중랑구"}, jungnang, "중구"
            )
        )


if __name__ == "__main__":
    unittest.main()

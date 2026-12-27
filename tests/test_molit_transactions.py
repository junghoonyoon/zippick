import csv
import datetime
import json
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))

import molit_transactions  # noqa: E402
import budget_candidates  # noqa: E402
import real_estate_search  # noqa: E402


def test_leader_month_reuse_fetches_each_month_once_without_crossing_trade_kinds():
    sell = molit_transactions.TRANSACTION_KIND_APARTMENT
    presale = molit_transactions.TRANSACTION_KIND_PRESALE
    row = {"lawdCd": "11740"}
    month = "202610"
    cache = {}
    sales = [{"apartment": "실거래 단지"}]
    rights = [{"apartment": "분양권 단지"}]
    with mock.patch.object(molit_transactions, "_deal_months", return_value=[month]), \
         mock.patch.object(molit_transactions, "prefetch_months"), \
         mock.patch.object(molit_transactions, "_row_lawd_cd", return_value="11740"), \
         mock.patch.object(molit_transactions, "fetch_month", side_effect=[sales, rights]) as fetch, \
         mock.patch.object(molit_transactions, "_matching_transactions",
                           side_effect=lambda rows, name, area, window, monthly: monthly[("11740", month)]):
        for kind, expected in ((sell, sales), (sell, sales), (presale, rights), (presale, rights)):
            actual = molit_transactions._transactions_for_apartment_kind(
                [row], "단지", "", 1, kind, monthly_cache=cache,
            )
            assert actual == expected
        assert fetch.call_count == 2


class MolitTransactionsTest(unittest.TestCase):
    def test_cached_sale_price_search_uses_normal_recent_sales_at_both_bounds(self):
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as directory:
            cache = Path(directory)
            for name in ("11680_202611.json", "11680_202610.json", "presale_11680_202611.json"):
                (cache / name).touch()

            items = [
                {"dealAmountEok": 23.51},
                {"dealAmountEok": 23.52},
                {"dealAmountEok": 24.72},
                {"dealAmountEok": 24.73},
                {"dealAmountEok": 24, "dealType": "직거래"},
                {"dealAmountEok": 24, "cancellationType": "O"},
            ]
            with mock.patch.object(molit_transactions, "TRANSACTION_CACHE_DIR", cache), \
                 mock.patch.object(molit_transactions, "_deal_months", return_value=["202611"]), \
                 mock.patch.object(molit_transactions, "_read_cached_month_memory", return_value=items) as lookup:
                matches = list(molit_transactions.cached_sales_in_price_range(23.52, 24.72))

        lookup.assert_called_once_with("11680", "202611")
        self.assertEqual(matches, [("11680", items[1]), ("11680", items[2])])

    def test_generic_same_district_name_fails_closed_but_exact_entity_resolves(self):
        columns = ["단지종류명", "대표단지명", "자치구", "법정동", "지번", "필지고유번호"]
        rows = [
            ["아파트", "현대아파트", "테스트구", "가동", "1", "9999910100100010000"],
            ["아파트", "현대아파트", "테스트구", "나동", "2", "9999910200100020000"],
        ]
        entities = [
            {"name": "현대", "aliases": ["현대아파트"], "district": "테스트구", "legalDong": "가동", "jibun": "1"},
            {"name": "현대", "aliases": ["현대아파트"], "district": "테스트구", "legalDong": "나동", "jibun": "2"},
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "apartments.csv"
            with path.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(columns)
                writer.writerows(rows)
            with mock.patch.object(molit_transactions.real_estate_search, "APARTMENT_CSV_PATHS", [path]), \
                 mock.patch.object(molit_transactions.real_estate_search, "APARTMENT_MASTER", entities):
                ambiguous = molit_transactions.source_rows("현대", "테스트구")
                exact = molit_transactions.source_rows_for_entity(entities[0], "테스트구")

        self.assertEqual(ambiguous, [])
        self.assertEqual([(row["법정동"], row["지번"]) for row in exact], [("가동", "1")])

    def test_entity_parcel_rejects_a_same_dong_different_jibun(self):
        self.assertFalse(molit_transactions._row_matches_entity(
            {"법정동": "이문동", "지번": "55"},
            {"name": "현대", "legalDong": "이문동", "jibun": "54"},
        ))

    def test_entity_source_rows_keep_both_verified_transaction_parcels(self):
        row = {
            "단지고유번호": "41590120455122",
            "시군구": "화성시",
            "읍면동": "신동",
            "지번": "산137-2",
            "필지고유번호": "4159013300201370002",
        }
        entity = {
            "apartmentId": "41590120455122",
            "name": "동탄 파크아너스",
            "legalDong": "신동",
            "lawdCd": "41590",
            "jibun": "815",
        }
        index = ([row], {molit_transactions.compact(entity["name"]): [row]})
        with mock.patch.object(molit_transactions, "_source_row_index", return_value=index):
            matches = molit_transactions.source_rows_for_entity(entity)
            self.assertEqual([match["지번"] for match in matches], ["산137-2", "815"])
            self.assertEqual(
                molit_transactions.source_rows_for_entity({**entity, "apartmentId": ""}),
                [],
            )

    def test_entity_without_address_still_matches_its_legal_dong(self):
        source_row = {
            "법정동": "개봉동",
            "지번": "481",
        }
        candidate = {
            "name": "현대",
            "region": "구로구",
            "legalDong": "개봉동",
            "jibun": "481",
            "address": None,
        }

        self.assertTrue(
            molit_transactions._row_matches_entity(source_row, candidate)
        )

    def test_live_transaction_lookup_uses_exact_master_entity_when_provided(self):
        entity = {
            "name": "현대아파트",
            "district": "테스트구",
            "legalDong": "가동",
            "jibun": "1",
        }
        with mock.patch.object(
            molit_transactions,
            "source_rows_for_entity",
            return_value=[],
        ) as exact, mock.patch.object(
            molit_transactions,
            "source_rows",
            side_effect=AssertionError("generic lookup must not run"),
        ):
            rows = molit_transactions.transactions_for_apartment(
                "현대아파트",
                region="테스트구",
                entity=entity,
            )

        self.assertEqual(rows, [])
        exact.assert_called_once_with(entity, "테스트구")

    def test_presale_complex_uses_completed_apartment_trades_when_newer(self):
        entity = {
            "name": "리버센SK뷰롯데캐슬",
            "aliases": ["리버센"],
            "district": "중랑구",
            "legalDong": "중화동",
            "jibun": "462",
            "lawdCd": "11260",
            "status": "분양권",
        }
        source_row = {
            "대표단지명": "리버센SK뷰롯데캐슬",
            "자치구": "중랑구",
            "법정동": "중화동",
            "지번": "462",
            "필지고유번호": "1126010300104620000",
        }

        def fake_lookup(rows, name, area_label, lookback_months, transaction_kind):
            if transaction_kind == molit_transactions.TRANSACTION_KIND_PRESALE:
                return [{"dealDate": "2026-01-09", "dealAmountEok": 12.37}]
            return [{"dealDate": "2026-05-26", "dealAmountEok": 10.2}]

        with mock.patch.object(molit_transactions.real_estate_search, "APARTMENT_MASTER", [entity]), \
             mock.patch.object(
                 molit_transactions,
                 "source_rows_for_entity",
                 return_value=[source_row],
             ), \
             mock.patch.object(
                 molit_transactions,
                 "_transactions_for_apartment_kind",
                 side_effect=fake_lookup,
             ):
            rows = molit_transactions.transactions_for_apartment(
                "리버센SK뷰롯데캐슬",
                region="중랑구",
                entity=entity,
            )

        self.assertEqual(rows, [{"dealDate": "2026-05-26", "dealAmountEok": 10.2}])

    def test_split_region_matches_exact_name_when_address_changed(self):
        source = {
            "필지고유번호": "4159012900700030011",
            "대표단지명": "동탄역 롯데캐슬",
            "법정동": "오산동",
            "지번": "지구BL 3-11",
        }
        item = {
            "apartment": "동탄역롯데캐슬",
            "legalDong": "여울동",
            "jibun": "1089",
            "dealDate": "2026-06-04",
            "dealAmountManwon": 222500,
            "exclusiveArea": 84.7,
            "floor": "20",
        }
        with mock.patch.object(
            molit_transactions,
            "_deal_months",
            return_value=["202606"],
        ):
            rows = molit_transactions._matching_transactions(
                [source],
                "동탄역 롯데캐슬",
                "",
                12,
                {("41597", "202606"): [item]},
            )

        self.assertEqual(rows, [item])

    def test_quarter_trade_stats_use_latest_trade_month_for_both_windows(self):
        transactions = [
            {"dealDate": "2026-07-09", "dealAmountEok": 10.8},
            {"dealDate": "2026-06-12", "dealAmountEok": 9.6},
            {"dealDate": "2026-05-04", "dealAmountEok": 9.1},
            {"dealDate": "2026-04-21", "dealAmountEok": 8.8},
            {"dealDate": "2026-03-18", "dealAmountEok": 8.5},
            {"dealDate": "2026-02-03", "dealAmountEok": 8.2},
        ]

        stats = molit_transactions._quarter_trade_stats(transactions)

        self.assertEqual(stats["statsThrough"], "2026-07-09")
        self.assertEqual(stats["recent3TradeCount"], 3)
        self.assertEqual(stats["recent3AveragePriceEok"], 9.83)
        self.assertEqual(stats["previous3TradeCount"], 3)
        self.assertEqual(stats["previous3AveragePriceEok"], 8.5)

    def test_quarter_trade_stats_exclude_isolated_price_from_adjusted_average(self):
        transactions = [
            {"dealDate": "2026-04-29", "dealAmountEok": 8.99},
            {"dealDate": "2026-04-20", "dealAmountEok": 5.5},
            {"dealDate": "2026-04-04", "dealAmountEok": 8.8},
        ]

        stats = molit_transactions._quarter_trade_stats(transactions)

        self.assertEqual(stats["recent3AveragePriceEok"], 7.76)
        self.assertEqual(stats["recent3AdjustedAveragePriceEok"], 8.89)
        self.assertEqual(stats["recent3AdjustedTradeCount"], 2)
        self.assertEqual(stats["recent3ExcludedTradeCount"], 1)

    def test_previous_trade_comparison_skips_the_same_isolated_price(self):
        transactions = [
            {"dealDate": "2026-04-29", "dealAmountEok": 8.99},
            {"dealDate": "2026-04-20", "dealAmountEok": 5.5},
            {"dealDate": "2026-04-04", "dealAmountEok": 8.8},
        ]

        band = molit_transactions._price_band_payload(
            "안암골벽산",
            "동대문구",
            "전용 59.94㎡",
            12,
            transactions,
        )

        # 원장의 직전 거래는 그대로 보존한다.
        self.assertEqual(band["previousDealPriceEok"], 5.5)
        self.assertEqual(band["previousDealDate"], "2026-04-20")
        # 흐름 비교는 평균에서도 제외한 같은 이상거래를 건너뛴다.
        self.assertEqual(band["comparisonDealPriceEok"], 8.8)
        self.assertEqual(band["comparisonDealDate"], "2026-04-04")
        self.assertEqual(band["comparisonDealSkippedOutlierCount"], 1)

    def test_half_year_trade_stats_compare_recent_and_previous_six_months(self):
        transactions = [
            {"dealDate": "2026-07-09", "dealAmountEok": 11.0},
            {"dealDate": "2026-05-12", "dealAmountEok": 10.5},
            {"dealDate": "2026-03-04", "dealAmountEok": 10.0},
            {"dealDate": "2026-02-21", "dealAmountEok": 9.5},
            {"dealDate": "2026-01-18", "dealAmountEok": 9.0},
            {"dealDate": "2025-12-03", "dealAmountEok": 8.5},
            {"dealDate": "2025-10-11", "dealAmountEok": 8.0},
            {"dealDate": "2025-08-08", "dealAmountEok": 7.5},
        ]

        stats = molit_transactions._half_year_trade_stats(transactions)

        self.assertEqual(stats["recent6TradeCount"], 4)
        self.assertEqual(stats["recent6AveragePriceEok"], 10.25)
        self.assertEqual(stats["previous6TradeCount"], 4)
        self.assertEqual(stats["previous6AveragePriceEok"], 8.25)

    def test_current_estimate_is_narrower_than_raw_trade_range(self):
        today = datetime.date.today().isoformat()
        prices = [8.0, 8.2, 8.4, 8.6, 8.8, 9.0, 9.2, 9.4, 9.6, 9.8, 10.0, 12.0]
        estimate = molit_transactions._current_price_estimate([
            {"dealAmountEok": price, "dealDate": today}
            for price in prices
        ])

        self.assertEqual(estimate["minPriceEok"], 8.6)
        self.assertEqual(estimate["midPriceEok"], 9.0)
        self.assertEqual(estimate["maxPriceEok"], 9.6)
        self.assertEqual(estimate["trimmedCount"], 2)

    def test_price_band_builds_latest_trade_excluded_valuation_estimate(self):
        transactions = [
            {"dealDate": "2026-08-10", "dealAmountEok": 9.0, "floor": "1"},
            {"dealDate": "2026-09-10", "dealAmountEok": 15.0, "floor": "18"},
            {"dealDate": "2026-07-10", "dealAmountEok": 9.2, "floor": "2"},
            {"dealDate": "2026-06-10", "dealAmountEok": 9.4, "floor": "3"},
        ]

        band = molit_transactions._price_band_payload(
            "테스트아파트",
            "서울 강남구",
            "전용 84㎡",
            12,
            transactions,
        )

        self.assertEqual(band["latestDealPriceEok"], 15.0)
        self.assertEqual(band["valuationEstimateSampleCount"], 3)
        self.assertEqual(band["valuationEstimateMidPriceEok"], 9.2)
        self.assertIn("가장 최근 거래를 제외한", band["valuationEstimateMethod"])
        # 지역 가격지수 보정에 쓰도록 평가할 최근 거래를 뺀 거래만 넘긴다.
        self.assertEqual(
            [trade[:3] for trade in band["valuationTrades"]],
            [["2026-08-10", 9.0, "1"], ["2026-07-10", 9.2, "2"], ["2026-06-10", 9.4, "3"]],
        )

    def test_price_band_omits_valuation_trades_without_an_estimate(self):
        band = molit_transactions._price_band_payload(
            "테스트아파트", "서울 강남구", "전용 84㎡", 12,
            [
                {"dealDate": "2026-09-10", "dealAmountEok": 15.0},
                {"dealDate": "2026-08-10", "dealAmountEok": 9.0},
            ],
        )

        self.assertEqual(band["valuationTrades"], [])

    def test_rent_feed_parses_jeonse_and_monthly_contracts(self):
        xml = """<?xml version="1.0" encoding="UTF-8"?>
        <response><header><resultCode>00</resultCode></header><body><items>
          <item>
            <아파트>테스트아파트</아파트><법정동>테스트동</법정동><지번>1</지번>
            <전용면적>84.9</전용면적><층>10</층>
            <년>2026</년><월>7</월><일>3</일>
            <보증금액>74,000</보증금액><월세금액>0</월세금액>
          </item>
          <item>
            <아파트>테스트아파트</아파트><법정동>테스트동</법정동><지번>1</지번>
            <전용면적>84.9</전용면적><층>11</층>
            <년>2026</년><월>7</월><일>4</일>
            <보증금액>30,000</보증금액><월세금액>120</월세금액>
          </item>
        </items></body></response>"""

        rows = molit_transactions._parse_items(
            xml,
            molit_transactions.TRANSACTION_KIND_RENT,
        )

        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["depositEok"], 7.4)
        self.assertEqual(rows[0]["monthlyRentManwon"], 0)
        self.assertEqual(rows[0]["rentType"], "전세")
        self.assertEqual(rows[1]["rentType"], "월세")

    def test_jeonse_payload_excludes_monthly_rent_from_ratio(self):
        payload = molit_transactions._jeonse_payload(
            "테스트아파트",
            "테스트구",
            "전용 84㎡",
            6,
            [
                {"depositEok": 7.4, "monthlyRentManwon": 0, "dealDate": "2026-07-03", "exclusiveArea": 84.9, "floor": "10"},
                {"depositEok": 3.0, "monthlyRentManwon": 120, "dealDate": "2026-07-04", "exclusiveArea": 84.9, "floor": "11"},
            ],
            sale_price_eok=12,
        )

        self.assertEqual(payload["latestJeonseDepositEok"], 7.4)
        self.assertEqual(payload["jeonseTransactionCount"], 1)
        self.assertEqual(payload["jeonseRatioPct"], 61.7)

    def test_jeonse_payload_uses_latest_dated_jeonse_and_median(self):
        payload = molit_transactions._jeonse_payload(
            "테스트아파트",
            "테스트구",
            "전용 84㎡",
            6,
            [
                {"depositEok": 7.0, "monthlyRentManwon": 0, "dealDate": "2026-05-03", "exclusiveArea": 84.9, "floor": "8"},
                {"depositEok": 7.8, "monthlyRentManwon": 0, "dealDate": "2026-07-03", "exclusiveArea": 84.9, "floor": "10"},
                {"depositEok": 7.4, "monthlyRentManwon": 0, "dealDate": "2026-06-03", "exclusiveArea": 84.9, "floor": "9"},
            ],
            sale_price_eok=12,
        )

        self.assertEqual(payload["latestJeonseDepositEok"], 7.8)
        self.assertEqual(payload["latestJeonseDate"], "2026-07-03")
        self.assertEqual(payload["medianJeonseDepositEok"], 7.4)
        self.assertEqual(payload["jeonseRatioPct"], 65.0)

    def test_rent_matching_keeps_selected_area_only_for_jeonse_ratio(self):
        source = {
            "필지고유번호": "1111010100100010000",
            "대표단지명": "테스트아파트",
            "법정동": "테스트동",
            "지번": "1",
        }
        same_area = {
            "apartment": "테스트아파트",
            "legalDong": "테스트동",
            "jibun": "1",
            "exclusiveArea": 59.9,
            "dealDate": "2026-07-04",
            "depositEok": 5.4,
            "depositManwon": 54000,
            "monthlyRentManwon": 0,
        }
        other_area = {
            "apartment": "테스트아파트",
            "legalDong": "테스트동",
            "jibun": "1",
            "exclusiveArea": 84.9,
            "dealDate": "2026-07-05",
            "depositEok": 7.8,
            "depositManwon": 78000,
            "monthlyRentManwon": 0,
        }
        with mock.patch.object(
            molit_transactions,
            "_deal_months",
            return_value=["202607"],
        ):
            rows = molit_transactions._matching_transactions(
                [source],
                "테스트아파트",
                "전용 59㎡",
                6,
                {("11110", "202607"): [other_area, same_area]},
            )

        payload = molit_transactions._jeonse_payload(
            "테스트아파트",
            "테스트구",
            "전용 59㎡",
            6,
            rows,
            sale_price_eok=9,
        )

        self.assertEqual(rows, [same_area])
        self.assertEqual(payload["latestJeonseExclusiveArea"], 59.9)
        self.assertEqual(payload["latestJeonseDepositEok"], 5.4)
        self.assertEqual(payload["jeonseRatioPct"], 60.0)

    def test_configured_stays_true_during_temporary_circuit_breaker(self):
        with mock.patch.object(molit_transactions.config, "MOLIT_APARTMENT_TRADE_API_KEY", "test-key"):
            molit_transactions._disable_temporarily("테스트 장애", seconds=60)
            self.assertTrue(molit_transactions.configured())
            self.assertFalse(molit_transactions.enabled())
            molit_transactions._mark_success()

    def test_expired_circuit_breaker_clears_transient_error(self):
        with mock.patch.object(molit_transactions.config, "MOLIT_APARTMENT_TRADE_API_KEY", "test-key"):
            state = molit_transactions._circuit_state(
                molit_transactions.TRANSACTION_KIND_APARTMENT
            )
            state.update({"disabledUntil": time.time() - 1, "lastError": "이전 지연"})
            self.assertTrue(molit_transactions.enabled())
            self.assertEqual(molit_transactions.last_error(), "")

    def test_presale_failure_does_not_disable_apartment_feed(self):
        with mock.patch.object(molit_transactions.config, "MOLIT_APARTMENT_TRADE_API_KEY", "apartment-key"), \
             mock.patch.object(molit_transactions.config, "MOLIT_PRESALE_TRADE_API_KEY", "presale-key"):
            molit_transactions._mark_success()
            molit_transactions._disable_temporarily(
                "분양권 피드 지연",
                seconds=60,
                transaction_kind=molit_transactions.TRANSACTION_KIND_PRESALE,
            )

            self.assertFalse(
                molit_transactions.enabled(
                    molit_transactions.TRANSACTION_KIND_PRESALE
                )
            )
            self.assertEqual(
                molit_transactions.last_error(
                    molit_transactions.TRANSACTION_KIND_PRESALE
                ),
                "분양권 피드 지연",
            )
            self.assertTrue(molit_transactions.enabled())
            self.assertEqual(molit_transactions.last_error(), "")
            molit_transactions._mark_success(
                molit_transactions.TRANSACTION_KIND_PRESALE
            )

    def test_settled_months_use_long_cache_ttl(self):
        recent = molit_transactions._deal_months(1)[0]
        settled = molit_transactions._deal_months(12)[-1]
        self.assertEqual(molit_transactions._month_cache_ttl(recent), molit_transactions.MONTH_CACHE_TTL_SECONDS)
        self.assertEqual(molit_transactions._month_cache_ttl(settled), molit_transactions.SETTLED_MONTH_CACHE_TTL_SECONDS)
        self.assertGreater(molit_transactions.SETTLED_MONTH_CACHE_TTL_SECONDS, molit_transactions.MONTH_CACHE_TTL_SECONDS)

    def test_fetch_month_uses_expired_cache_when_api_times_out(self):
        items = [{"apartment": "캐시아파트", "dealAmountManwon": 80000}]
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(molit_transactions, "TRANSACTION_CACHE_DIR", Path(directory)), \
             mock.patch.object(molit_transactions.config, "MOLIT_APARTMENT_TRADE_API_KEY", "test-key"), \
             mock.patch.object(molit_transactions.requests, "get", side_effect=molit_transactions.requests.Timeout):
            molit_transactions._mark_success()
            molit_transactions._write_cached_month("11710", "202607", items)
            path = molit_transactions._cache_path("11710", "202607")
            payload = json.loads(path.read_text(encoding="utf-8"))
            payload["fetchedAt"] = time.time() - molit_transactions.MONTH_CACHE_TTL_SECONDS - 1
            path.write_text(json.dumps(payload), encoding="utf-8")
            molit_transactions._MONTH_MEMORY_CACHE.clear()

            result = molit_transactions.fetch_month("11710", "202607")

        self.assertEqual(result, items)

    def test_official_api_uses_system_tls_client_after_python_certificate_failure(self):
        xml = "<response><header><resultCode>000</resultCode></header><body><totalCount>0</totalCount></body></response>"
        completed = mock.Mock(stdout=xml.encode("utf-8"))
        with mock.patch.object(
            molit_transactions.requests,
            "get",
            side_effect=molit_transactions.requests.exceptions.SSLError("certificate chain"),
        ), mock.patch.object(
            molit_transactions.subprocess,
            "run",
            return_value=completed,
        ) as run:
            response = molit_transactions._official_api_xml(
                molit_transactions.APARTMENT_ENDPOINT,
                {"serviceKey": "test-key", "LAWD_CD": "11230", "DEAL_YMD": "202610"},
                5,
            )

        command = run.call_args.args[0]
        self.assertEqual(response, xml)
        self.assertIn("--proto", command)
        self.assertIn("=https", command)
        self.assertNotIn("--insecure", command)
        self.assertNotIn("-k", command)
        self.assertTrue(command[-1].startswith("https://"))

    def test_fetch_month_reads_every_api_page(self):
        def response_for(name, total_count, item_count):
            response = mock.Mock()
            items = ''.join(f'''<item><aptNm>{name}-{index}</aptNm><dealAmount>100,000</dealAmount>
                <dealYear>2026</dealYear><dealMonth>6</dealMonth><dealDay>1</dealDay>
                <excluUseAr>84.8</excluUseAr><floor>10</floor>
                <umdNm>테스트동</umdNm><jibun>1</jibun></item>''' for index in range(item_count))
            response.text = f"""<?xml version="1.0" encoding="UTF-8"?>
            <response>
              <header><resultCode>000</resultCode><resultMsg>OK</resultMsg></header>
              <body><totalCount>{total_count}</totalCount><items>{items}</items></body>
            </response>"""
            response.raise_for_status.return_value = None
            return response

        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(molit_transactions, "TRANSACTION_CACHE_DIR", Path(directory)), \
             mock.patch.object(molit_transactions.config, "MOLIT_APARTMENT_TRADE_API_KEY", "test-key"), \
             mock.patch.object(
                 molit_transactions.requests,
                 "get",
                 side_effect=[
                    response_for("첫페이지", 1001, 1000),
                    response_for("둘째페이지", 1001, 1),
                 ],
             ) as get:
            molit_transactions._mark_success()
            molit_transactions._MONTH_MEMORY_CACHE.clear()
            result = molit_transactions.fetch_month("99999", "202606")

        self.assertEqual(len(result), 1001)
        self.assertEqual((result[0]["apartment"], result[-1]["apartment"]), ("첫페이지-0", "둘째페이지-0"))
        self.assertEqual(
            [call.kwargs["params"]["pageNo"] for call in get.call_args_list],
            [1, 2],
        )

    def test_same_month_concurrent_requests_share_one_api_call(self):
        xml = """<?xml version="1.0" encoding="UTF-8"?>
        <response>
          <header><resultCode>000</resultCode><resultMsg>OK</resultMsg></header>
          <body><totalCount>1</totalCount><items><item>
            <aptNm>공유호출아파트</aptNm><dealAmount>100,000</dealAmount>
            <dealYear>2026</dealYear><dealMonth>6</dealMonth><dealDay>1</dealDay>
            <excluUseAr>84.8</excluUseAr><floor>10</floor>
            <umdNm>테스트동</umdNm><jibun>1</jibun>
          </item></items></body>
        </response>"""
        response = mock.Mock()
        response.text = xml
        response.raise_for_status.return_value = None
        started = threading.Event()
        release = threading.Event()

        def delayed_get(*_args, **_kwargs):
            started.set()
            release.wait(1)
            return response

        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(molit_transactions, "TRANSACTION_CACHE_DIR", Path(directory)), \
             mock.patch.object(molit_transactions.config, "MOLIT_APARTMENT_TRADE_API_KEY", "test-key"), \
             mock.patch.object(molit_transactions.requests, "get", side_effect=delayed_get) as get:
            molit_transactions._mark_success()
            molit_transactions._MONTH_MEMORY_CACHE.clear()
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(molit_transactions.fetch_month, "99998", "202606")
                self.assertTrue(started.wait(0.5))
                second = pool.submit(molit_transactions.fetch_month, "99998", "202606")
                release.set()
                first_result = first.result(timeout=1)
                second_result = second.result(timeout=1)

        self.assertEqual(get.call_count, 1)
        self.assertEqual(first_result, second_result)

    def test_presale_month_uses_separate_endpoint_key_and_cache(self):
        xml = """<?xml version="1.0" encoding="UTF-8"?>
        <response>
          <header><resultCode>000</resultCode><resultMsg>OK</resultMsg></header>
          <body><totalCount>1</totalCount><items><item>
            <aptNm>산성역 헤리스톤</aptNm>
            <dealAmount>110,076</dealAmount>
            <dealYear>2026</dealYear><dealMonth>7</dealMonth><dealDay>7</dealDay>
            <excluUseAr>59.83</excluUseAr><floor>22</floor>
            <umdNm>산성동</umdNm><jibun>1336</jibun>
            <dealingGbn>중개거래</dealingGbn><cdealDay></cdealDay><cdealType></cdealType>
          </item></items></body>
        </response>"""
        response = mock.Mock()
        response.text = xml
        response.raise_for_status.return_value = None
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(molit_transactions, "TRANSACTION_CACHE_DIR", Path(directory)), \
             mock.patch.object(molit_transactions.config, "MOLIT_PRESALE_TRADE_API_KEY", "presale-key"), \
             mock.patch.object(molit_transactions.requests, "get", return_value=response) as get:
            molit_transactions._mark_success(
                molit_transactions.TRANSACTION_KIND_PRESALE
            )
            molit_transactions._MONTH_MEMORY_CACHE.clear()
            result = molit_transactions.fetch_month(
                "41131",
                "202607",
                transaction_kind=molit_transactions.TRANSACTION_KIND_PRESALE,
            )
            cache_path = molit_transactions._cache_path(
                "41131",
                "202607",
                molit_transactions.TRANSACTION_KIND_PRESALE,
            )

        self.assertEqual(get.call_args.args[0], molit_transactions.PRESALE_ENDPOINT)
        self.assertEqual(get.call_args.kwargs["params"]["serviceKey"], "presale-key")
        self.assertEqual(result[0]["apartment"], "산성역 헤리스톤")
        self.assertEqual(result[0]["dealAmountEok"], 11.0076)
        self.assertEqual(result[0]["exclusiveArea"], 59.83)
        self.assertEqual(result[0]["transactionKind"], molit_transactions.TRANSACTION_KIND_PRESALE)
        self.assertTrue(cache_path.name.startswith("presale_"))

    def test_presale_complex_uses_exact_master_parcel(self):
        name = "산성역헤리스톤"
        region = "경기도 성남시 수정구 산성동"

        self.assertEqual(
            molit_transactions.transaction_kind_for_apartment(name, region),
            molit_transactions.TRANSACTION_KIND_PRESALE,
        )
        rows = molit_transactions.source_rows(name, region)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["법정동"], "산성동")
        self.assertEqual(rows[0]["지번"], "1336")
        self.assertEqual(molit_transactions._row_lawd_cd(rows[0]), "41131")

    def test_presale_apartment_suggestion_keeps_status(self):
        suggestions = real_estate_search.suggest_apartments("헤리스톤")
        target = next(row for row in suggestions if row["name"] == "산성역 헤리스톤")

        self.assertEqual(target["status"], "분양권")

    def test_new_presale_supplement_is_searchable_and_uses_presale_feed(self):
        suggestions = real_estate_search.suggest_apartments("인덕원 퍼스비엘")
        target = next(row for row in suggestions if row["name"] == "인덕원 퍼스비엘")

        self.assertEqual(target["status"], "분양권")
        self.assertEqual(target["households"], 2180)
        self.assertEqual(target["legalDong"], "내손동")
        self.assertEqual(target["jibun"], "661")
        self.assertEqual(target["lawdCd"], "41430")
        self.assertEqual(
            molit_transactions.transaction_kind_for_apartment(
                target["name"],
                target["region"],
            ),
            molit_transactions.TRANSACTION_KIND_PRESALE,
        )

    def test_cached_transaction_lookup_never_prefetches_or_fetches(self):
        source_row = {
            "대표단지명": "캐시아파트",
            "자치구": "성남중원구",
            "법정동": "금광동",
            "지번": "1",
            "필지고유번호": "4113310100100010000",
        }
        transaction = {
            "apartment": "캐시아파트",
            "legalDong": "금광동",
            "jibun": "1",
            "exclusiveArea": 84.92,
            "floor": "10",
            "dealDate": "2026-07-01",
            "dealAmountManwon": 82000,
            "dealAmountEok": 8.2,
            "dealType": "중개거래",
        }
        with mock.patch.object(molit_transactions, "source_rows", return_value=[source_row]), \
             mock.patch.object(molit_transactions, "_deal_months", return_value=["202607"]), \
             mock.patch.object(
                 molit_transactions,
                 "_read_cached_month_memory",
                 return_value=[transaction],
             ), \
             mock.patch.object(
                 molit_transactions,
                 "prefetch_months",
                 side_effect=AssertionError("cache-only lookup must not prefetch"),
             ), \
             mock.patch.object(
                 molit_transactions,
                 "fetch_month",
                 side_effect=AssertionError("cache-only lookup must not fetch"),
             ):
            result = molit_transactions.transactions_for_apartment_cached(
                "캐시아파트",
                region="성남중원구",
                area_label="전용 84~85㎡",
            )

        self.assertEqual(result, [transaction])

    def test_exact_complex_name_wins_over_substring_matches(self):
        columns = ["단지종류명", "대표단지명", "자치구", "법정동", "지번", "필지고유번호"]
        rows = [
            ["아파트", "동아아파트", "강동구", "둔촌동", "94-16", "1174010600100940016"],
            ["아파트", "상일동아아파트", "강동구", "상일동", "473", "1174010300104730000"],
            ["아파트", "동아하이빌아파트", "강동구", "천호동", "217-132", "1174010900102170132"],
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "apartments.csv"
            with path.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(columns)
                writer.writerows(rows)
            with mock.patch.object(molit_transactions.real_estate_search, "APARTMENT_CSV_PATHS", [path]):
                matches = molit_transactions.source_rows("동아하이빌아파트", "강동구")

        self.assertEqual([row["대표단지명"] for row in matches], ["동아하이빌아파트"])

    def test_source_row_accepts_explicit_lawd_code_without_pnu(self):
        columns = ["단지종류명", "대표단지명", "시군구", "법정동", "지번", "법정동코드"]
        rows = [
            ["아파트", "인덕원 퍼스비엘", "의왕시", "내손동", "661", "41430"],
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "presale.csv"
            with path.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(columns)
                writer.writerows(rows)
            with mock.patch.object(molit_transactions.real_estate_search, "APARTMENT_CSV_PATHS", [path]):
                matches = molit_transactions.source_rows("인덕원 퍼스비엘", "의왕시")

        self.assertEqual(len(matches), 1)
        self.assertEqual(molit_transactions._row_lawd_cd(matches[0]), "41430")
        self.assertEqual(matches[0]["지번"], "661")

    def test_master_alias_finds_public_source_row_by_address(self):
        columns = ["단지종류명", "대표단지명", "단지명_공시가격", "자치구", "법정동", "지번", "필지고유번호"]
        rows = [
            ["아파트", "주공아파트", "주공1", "동대문구", "휘경동", "57", "1123010900100570000"],
            ["아파트", "주공아파트", "주공1", "동대문구", "이문동", "73", "1123011000100730000"],
        ]
        master = [{
            "name": "주공아파트",
            "aliases": ["휘경동 주공아파트", "주공2"],
            "district": "동대문구",
            "legalDong": "휘경동",
            "address": "서울특별시 동대문구 휘경동 57",
        }]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "apartments.csv"
            with path.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(columns)
                writer.writerows(rows)
            with mock.patch.object(molit_transactions.real_estate_search, "APARTMENT_CSV_PATHS", [path]), \
                 mock.patch.object(molit_transactions.real_estate_search, "APARTMENT_MASTER", master):
                matches = molit_transactions.source_rows("주공2", "동대문구")

        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["법정동"], "휘경동")
        self.assertEqual(matches[0]["지번"], "57")

    def test_rounded_sixty_square_meter_label_excludes_eighty_four(self):
        self.assertTrue(molit_transactions._matches_area({"exclusiveArea": 59.98}, "전용 60~60㎡"))
        self.assertFalse(molit_transactions._matches_area({"exclusiveArea": 84.97}, "전용 60~60㎡"))

    def test_integer_area_label_keeps_truncated_decimal_transactions(self):
        self.assertTrue(
            molit_transactions._matches_area(
                {"exclusiveArea": 84.89},
                "전용 84㎡",
            )
        )
        self.assertTrue(
            molit_transactions._matches_area(
                {"exclusiveArea": 59.98},
                "전용 59㎡",
            )
        )
        self.assertFalse(
            molit_transactions._matches_area(
                {"exclusiveArea": 74.89},
                "전용 84㎡",
            )
        )

    def test_minimum_area_prefers_smallest_qualifying_transaction_band(self):
        row = {
            "name": "산성역 자이푸르지오",
            "region": "성남수정구",
            "areaLabel": "전용 84",
        }
        live = {
            "areaLabel": "전용 59~60㎡",
            "minPriceEok": 8.1,
            "midPriceEok": 8.5,
            "averagePriceEok": 8.45,
            "maxPriceEok": 8.9,
            "latestDealPriceEok": 8.7,
            "latestDealExclusiveArea": 59.98,
            "latestDealFloor": "12",
            "previousDealPriceEok": 8.5,
            "previousDealDate": "2026-05-11",
            "transactionCount": 4,
            "latestDealDate": "2026-06-01",
            "statsThrough": "2026-06-01",
            "recent3AveragePriceEok": 8.6,
            "recent3TradeCount": 4,
            "previous3AveragePriceEok": 8.2,
            "previous3TradeCount": 3,
            "sourceNote": "국토부 실거래가 최근 6개월",
        }
        with mock.patch.object(
            budget_candidates.molit_transactions,
            "price_band_for_apartment",
            return_value=live,
        ) as lookup, mock.patch.object(
            budget_candidates,
            "_price_lookup_entity",
            return_value={"name": row["name"], "legalDong": "산성동", "jibun": "1"},
        ):
            budget_candidates._apply_live_price(row, preferred_min_area=59)

        self.assertEqual(lookup.call_args.kwargs["area_label"], "전용 59~60㎡")
        self.assertEqual(lookup.call_args.kwargs["entity"]["legalDong"], "산성동")
        self.assertEqual(row["areaLabel"], "전용 59~60㎡")
        self.assertEqual(row["midPriceEok"], 8.5)
        self.assertEqual(row["minPriceEok"], 8.1)
        self.assertEqual(row["maxPriceEok"], 8.9)
        self.assertEqual(row["recentMedianPriceEok"], 8.5)
        self.assertEqual(row["recentAveragePriceEok"], 8.45)
        self.assertEqual(row["previousDealPriceEok"], 8.5)
        self.assertEqual(row["statsThrough"], "2026-06-01")
        self.assertEqual(row["recent3TradeCount"], 4)
        self.assertEqual(row["previous3TradeCount"], 3)

    def test_price_band_lookup_caches_band_and_missing_result(self):
        transactions = [{
            "dealAmountEok": 8.2,
            "dealAmountManwon": 82000,
            "exclusiveArea": 59.98,
            "floor": "12",
            "dealDate": "2026-06-22",
        }]
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(molit_transactions, "PRICE_BAND_CACHE_DIR", Path(directory)), \
             mock.patch.object(molit_transactions, "transactions_for_apartment", return_value=transactions) as lookup:
            first = molit_transactions.price_band_for_apartment("캐시아파트", "성남시", "전용 59~60㎡")
            second = molit_transactions.price_band_for_apartment("캐시아파트", "성남시", "전용 59~60㎡")

        self.assertEqual(first, second)
        self.assertEqual(first["latestDealPriceEok"], 8.2)
        self.assertEqual(first["averagePriceEok"], 8.2)
        self.assertEqual(lookup.call_count, 1)

        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(molit_transactions, "PRICE_BAND_CACHE_DIR", Path(directory)), \
             mock.patch.object(molit_transactions, "transactions_for_apartment", return_value=[]) as lookup:
            first = molit_transactions.price_band_for_apartment("거래없는아파트", "성남시", "전용 59~60㎡")
            second = molit_transactions.price_band_for_apartment("거래없는아파트", "성남시", "전용 59~60㎡")

        self.assertIsNone(first)
        self.assertIsNone(second)
        self.assertEqual(lookup.call_count, 1)

    def test_area_options_group_nearby_exclusive_areas(self):
        transactions = [
            {"exclusiveArea": 59.82, "dealDate": "2026-07-01"},
            {"exclusiveArea": 59.98, "dealDate": "2026-06-01"},
            {"exclusiveArea": 84.92, "dealDate": "2026-07-02"},
        ]
        with mock.patch.object(
            molit_transactions,
            "transactions_for_apartment",
            return_value=transactions,
        ):
            options = molit_transactions.area_options_for_apartment(
                "테스트아파트",
                "성남시",
                lookback_months=24,
            )

        self.assertEqual([option["label"] for option in options], ["전용 59㎡", "전용 84㎡"])
        self.assertEqual(options[0]["transactionCount"], 2)
        self.assertEqual(options[0]["latestDealDate"], "2026-07-01")

    def test_presale_area_options_keep_older_unit_types_after_completion(self):
        entity = {
            "name": "리버센SK뷰롯데캐슬",
            "aliases": ["리버센"],
            "district": "중랑구",
            "legalDong": "중화동",
            "jibun": "462",
            "lawdCd": "11260",
            "status": "분양권",
        }
        source_row = {
            "대표단지명": "리버센SK뷰롯데캐슬",
            "자치구": "중랑구",
            "법정동": "중화동",
            "지번": "462",
            "필지고유번호": "1126010300104620000",
        }

        def fake_lookup(rows, name, area_label, lookback_months, transaction_kind):
            if transaction_kind == molit_transactions.TRANSACTION_KIND_PRESALE:
                return [
                    {"exclusiveArea": 70.98, "dealDate": "2025-09-22", "transactionKind": "presale"},
                    {"exclusiveArea": 84.54, "dealDate": "2025-07-27", "transactionKind": "presale"},
                ]
            return [
                {"exclusiveArea": 59.99, "dealDate": "2026-05-26", "transactionKind": "apartment"},
            ]

        with mock.patch.object(molit_transactions.real_estate_search, "APARTMENT_MASTER", [entity]), \
             mock.patch.object(
                 molit_transactions,
                 "source_rows_for_entity",
                 return_value=[source_row],
             ), \
             mock.patch.object(
                 molit_transactions,
                 "_transactions_for_apartment_kind",
                 side_effect=fake_lookup,
             ):
            options = molit_transactions.area_options_for_apartment(
                "리버센SK뷰롯데캐슬",
                "중랑구",
                lookback_months=24,
                entity=entity,
            )

        self.assertEqual(
            [option["label"] for option in options],
            ["전용 59㎡", "전용 70㎡", "전용 84㎡"],
        )

    def test_minimum_area_lookup_uses_actual_smallest_available_type(self):
        transactions = [
            {"dealAmountEok": 22.0, "exclusiveArea": 64.26, "floor": "8", "dealDate": "2026-06-24"},
            {"dealAmountEok": 24.6, "exclusiveArea": 84.92, "floor": "10", "dealDate": "2026-06-25"},
        ]
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(molit_transactions, "PRICE_BAND_CACHE_DIR", Path(directory)), \
             mock.patch.object(molit_transactions, "transactions_for_apartment", return_value=transactions):
            band = molit_transactions.price_band_for_apartment_min_area("단지", "송파구", 59)

        self.assertEqual(band["areaLabel"], "전용 64㎡")
        self.assertEqual(band["latestDealPriceEok"], 22.0)
        self.assertEqual(band["transactionCount"], 1)

    def test_minimum_area_band_excludes_latest_trade_for_valuation(self):
        transactions = [
            {"dealAmountEok": 15.0, "exclusiveArea": 84.65, "dealDate": "2026-09-10"},
            {"dealAmountEok": 9.0, "exclusiveArea": 84.65, "dealDate": "2026-08-10"},
            {"dealAmountEok": 9.2, "exclusiveArea": 84.65, "dealDate": "2026-07-10"},
            {"dealAmountEok": 9.4, "exclusiveArea": 84.65, "dealDate": "2026-06-10"},
        ]

        band = molit_transactions._minimum_area_price_band_payload(
            "테스트아파트", "서울 강남구", 84, 12, transactions,
        )

        self.assertEqual(band["latestDealPriceEok"], 15.0)
        self.assertEqual(band["valuationEstimateSampleCount"], 3)
        self.assertEqual(band["valuationEstimateMidPriceEok"], 9.2)
        self.assertIn("가장 최근 거래를 제외한", band["valuationEstimateMethod"])

    def test_incheon_reorganized_districts_read_their_new_codes(self):
        # 2026-07 개편 뒤 국토부 API는 중구·동구·서구 거래를 새 코드로만 돌려준다.
        self.assertEqual(molit_transactions.related_lawd_codes("28110"), ("28110", "28125", "28155"))
        self.assertEqual(molit_transactions.related_lawd_codes("28140"), ("28140", "28125"))
        self.assertEqual(molit_transactions.related_lawd_codes("28260"), ("28260", "28275", "28290"))
        self.assertEqual(molit_transactions.related_lawd_codes("28185"), ("28185",))

    def test_successor_code_accepts_short_name_when_dong_and_lot_are_unchanged(self):
        # 인천 동구 → 제물포구: 구 코드만 바뀌고 법정동·지번은 그대로다.
        source = {
            "필지고유번호": "2814010300100060026",
            "대표단지명": "송현주공아파트",
            "법정동": "송현동",
            "지번": "6-26",
        }
        same_address = {
            "apartment": "송현주공", "legalDong": "송현동", "jibun": "6-26",
            "dealDate": "2026-07-24", "dealAmountEok": 0.98, "exclusiveArea": 36.0, "floor": "10",
        }
        other_lot = {**same_address, "jibun": "154", "dealDate": "2026-07-20"}
        with mock.patch.object(molit_transactions, "_deal_months", return_value=["202607"]):
            rows = molit_transactions._matching_transactions(
                [source], "송현주공아파트", "", 12,
                {("28125", "202607"): [same_address, other_lot]},
            )

        self.assertEqual([row["jibun"] for row in rows], ["6-26"])

    def test_latest_transaction_reads_trades_moved_to_a_successor_code(self):
        source_row = {
            "대표단지명": "청라테스트아파트",
            "자치구": "서구",
            "법정동": "청라동",
            "지번": "149-2",
            "필지고유번호": "2826011600101490002",
        }
        trade = {
            "apartment": "청라테스트아파트",
            "legalDong": "청라동",
            "jibun": "149-2",
            "exclusiveArea": 84.9,
            "floor": "12",
            "dealDate": "2026-04-15",
            "dealAmountEok": 7.9,
        }
        months = molit_transactions._deal_months(6)

        def fake_fetch_month(lawd_cd, deal_ymd):
            return [trade] if lawd_cd == "28275" and deal_ymd == months[2] else []

        with mock.patch.object(molit_transactions, "source_rows", return_value=[source_row]), \
             mock.patch.object(molit_transactions, "fetch_month", side_effect=fake_fetch_month):
            latest = molit_transactions.latest_transaction_for_apartment(
                "청라테스트아파트",
                "서구",
                "전용 84㎡",
                lookback_months=6,
                skip_months=2,
            )

        self.assertIsNotNone(latest)
        self.assertEqual(latest["latestDealPriceEok"], 7.9)

    def test_latest_transaction_skips_recent_months_and_returns_first_old_match(self):
        source_row = {
            "대표단지명": "오래된거래아파트",
            "자치구": "성남시",
            "법정동": "정자동",
            "지번": "1",
            "필지고유번호": "4113510100100010000",
        }

        def fake_fetch_month(lawd_cd, deal_ymd):
            if deal_ymd == months[2]:
                return [{
                    "apartment": "오래된거래아파트",
                    "legalDong": "정자동",
                    "jibun": "1",
                    "exclusiveArea": 59.98,
                    "floor": "9",
                    "dealDate": "2026-04-15",
                    "dealAmountEok": 7.7,
                }]
            return []

        months = molit_transactions._deal_months(6)
        with mock.patch.object(molit_transactions, "source_rows", return_value=[source_row]), \
             mock.patch.object(molit_transactions, "fetch_month", side_effect=fake_fetch_month) as fetch:
            latest = molit_transactions.latest_transaction_for_apartment(
                "오래된거래아파트",
                "성남시",
                "전용 59~60㎡",
                lookback_months=6,
                skip_months=2,
            )

        self.assertEqual(latest["latestDealDate"], "2026-04-15")
        self.assertEqual(latest["latestDealPriceEok"], 7.7)
        # 최근 월 묶음을 미리 가져온 뒤 같은 묶음에서 가장 첫 거래를 찾는다.
        # 캐시 여부에 따라 사전 조회 호출 수는 달라질 수 있다.
        self.assertGreaterEqual(fetch.call_count, 1)

    def test_direct_and_cancelled_deals_are_not_market_transactions(self):
        self.assertFalse(molit_transactions._is_market_transaction({"dealType": "직거래"}))
        self.assertFalse(molit_transactions._is_market_transaction({"dealType": "중개거래", "cancellationDate": "2026-07-10"}))
        self.assertTrue(molit_transactions._is_market_transaction({"dealType": "중개거래"}))


if __name__ == "__main__":
    unittest.main()

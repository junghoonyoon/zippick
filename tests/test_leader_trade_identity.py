"""Regression cases for physical identity in regional rankings and sale lookups."""
from unittest import mock

import pytest

import apartment_leaders as leaders
import molit_transactions as trades
import real_estate_search as search


def imun():
    return [search.CATALOGUE_BY_ID[f"zippick:1123011000:imun-ipark-xi:{i}"] for i in (1, 2, 3)]


def sale(name, dong, lot, *, day=1, kind="apartment", price=100000, **fields):
    return {
        "apartment": name, "legalDong": dong, "jibun": lot,
        "transactionKind": kind, "dealDate": f"2026-05-{day:02}",
        "dealAmountManwon": price, "dealAmountEok": price / 10000,
        "exclusiveArea": 84.95, "floor": "9", **fields,
    }


def test_numbered_presale_has_one_physical_home_and_one_feed(monkeypatch):
    first, second, third = imun()
    valid = sale("이문아이파크자이2단지", "이문동", "142-1", kind="presale")
    invalid = [
        {"apartment": "이문아이파크자이"}, {"apartment": first["name"]},
        {"apartment": third["name"]}, {"apartment": valid["apartment"] + "별관"},
        {"legalDong": "전농동"}, {"jibun": "142-2"}, {"buildingDong": "101동"},
        {"dealType": "직거래"}, {"cancellationType": "O"}, {"isCanceled": True},
    ]
    # Change the date so transaction de-duplication cannot hide a wrong match.
    monthly = [valid] + [{**valid, **fields, "dealDate": f"2026-05-{i:02}"}
                         for i, fields in enumerate(invalid, 2)]
    monkeypatch.setattr(trades, "_deal_months", lambda _: ["202605"])
    monkeypatch.setattr(trades, "_read_cached_month_memory", lambda code, month, transaction_kind:
                        monthly if transaction_kind == "presale" else [{**valid, "transactionKind": "apartment"}])
    pairs = leaders._load_transactions([first, second, third], "2026-05", True)
    assert [len(items) for _, items in pairs] == [0, 1, 0]
    match = pairs[1][1][0]
    assert match["transactionAddressCorrection"]["apartmentId"] == second["apartmentId"]
    assert match["dealDate"] == valid["dealDate"] and match["transactionKind"] == "presale"
    assert "transactionScope" not in match
    assert [row["지번"] for row in trades.source_rows_for_entity(second)] == ["149-8"]
    band = trades.cached_market_bundle_for_apartment(second["name"], entity=second)["band"]
    assert band["transactionCount"] == 1 and not band.get("transactionScope")
    assert trades.cached_month_coverage_for_apartment(second["name"], entity=second)["cachedMonthCount"] == 2
    monkeypatch.setattr(trades, "prefetch_months", lambda *a, **kw: None)
    monkeypatch.setattr(trades, "fetch_month", lambda code, month, transaction_kind="apartment":
                        monthly if transaction_kind == "presale" else [])
    latest = trades.latest_transaction_for_apartment(second["name"], entity=second, skip_months=0)
    assert latest["latestDealDate"] == valid["dealDate"]
    assert latest["latestDealPriceEok"] == valid["dealAmountEok"]


def test_scope_is_ranked_once_without_borrowing_member_identity_or_prices():
    first, second, _ = imun()
    common = [sale("이문 아이파크 자이", "이문동", "149-8", day=d) for d in [1, 2]]
    own = [sale(second["name"], "이문동", "142-1", day=d, price=150000, kind="presale") for d in [3, 4]]
    result = leaders.calculate_rankings_from_pairs(
        "서울특별시", "동대문구", [(first, common), (second, common + own)],
        reference_month="2026-05", station_lookup=lambda _: {},
    )
    separate, shared = result["rankings"]["price"]
    assert separate["apartmentId"] == second["apartmentId"]
    assert separate["leaderPrice6m"] == 150000
    assert shared["leaderPrice6m"] == 100000
    assert separate["rankingTransactionCount"] == shared["rankingTransactionCount"] == 2
    assert shared["apartmentName"] == "이문아이파크자이 1·2단지 통합 거래"
    assert not shared["apartmentId"] and not shared["latitude"] and not shared["address"]
    assert result["leaderPriceEligibleComplexCount"] == 2
    assert not trades.is_shared_trade(trades.transaction_scope_for_entity(first),
                                      {**common[0], "buildingDong": "101동"})


@pytest.mark.parametrize("source_id,target_code,name,dong,lot", [
    ("28110120439043", "28155", "운서SKVIEWSkycity", "운서동", "3104-1"),
    ("28110120432569", "28155", "운서SKVIEWskycityⅡ", "운남동", "1598-1"),
    ("28260120135287", "28275", "호반베르디움", "청라동", "168-1"),
    ("41590100255215", "41595", "서동탄역우남퍼스트빌아파트", "능동", "1041"),
    ("41590100255216", "41595", "서동탄역우남퍼스트빌아파트", "능동", "1039"),
])
def test_new_district_code_does_not_override_a_different_address(
    monkeypatch, source_id, target_code, name, dong, lot,
):
    entity = search.CATALOGUE_BY_ID[source_id]
    rows = trades.source_rows_for_entity(entity)
    assert rows
    wrong = sale(name, dong, lot)
    own = sale(entity["name"], entity["legalDong"], entity["jibun"], day=2)
    monkeypatch.setattr(trades, "_deal_months", lambda _: ["202605"])
    matched = trades._matching_transactions(rows, entity["name"], "", 1, {(target_code, "202605"): [wrong, own]})
    assert matched == [own]


def test_official_dong_rename_preserves_correct_lot_only(monkeypatch):
    entity = search.CATALOGUE_BY_ID["41590120339935"]
    rows = trades.source_rows_for_entity(entity)
    good = sale(entity["name"], "여울동", "1044")
    monkeypatch.setattr(trades, "_deal_months", lambda _: ["202605"])
    matched = trades._matching_transactions(rows, entity["name"], "", 1, {
        ("41597", "202605"): [{**good, "jibun": "1045", "dealDate": "2026-05-02"}, good],
        ("41595", "202605"): [{**good, "dealDate": "2026-05-03"}],
    })
    assert matched == [good]


def test_sale_alias_exception_needs_exact_name_address_and_kind():
    row = {"대표단지명": "테스트1단지", "법정동": "가동", "지번": "가-",
           "거래명": "테스트 2단지|테스트 2단지(가)", "단지고유번호": "zippick:molit:11111:test"}
    good = sale("테스트2단지", "가동", "가-")
    assert trades._matches_transaction(row, good, row["대표단지명"])
    for changed in ({"지번": "100"}, {"법정동": "나동"}, {"거래명": ""}):
        assert not trades._matches_transaction({**row, **changed}, good, row["대표단지명"])
    for changed in ({"apartment": "테스트"}, {"apartment": "테스트2단지2차"},
                    {"transactionKind": "rent"}, {"apartment": "테스트1단지"}):
        assert not trades._matches_transaction(row, {**good, **changed}, row["대표단지명"])
    base = {"대표단지명": "풍경채어바니티", "법정동": "가동", "지번": "가-"}
    assert not trades._matches_transaction(base, sale("풍경채어바니티2차", "가동", "가-"), base["대표단지명"])


def test_prefetch_covers_reviewed_feeds_once_and_respects_completed_status(monkeypatch):
    monkeypatch.setattr(trades, "_deal_months", lambda _: ["202605"])
    monkeypatch.setattr(trades, "enabled", lambda _: True)
    monkeypatch.setattr(trades, "transaction_kind_for_apartment", lambda *_: "presale")
    calls = {}
    monkeypatch.setattr(trades, "prefetch_months", lambda pairs, transaction_kind:
                        calls.setdefault(transaction_kind, []).extend(pairs))
    completed = {"name": "타지역", "lawdCd": "11305", "status": "사용승인"}
    leaders._prefetch_region_months([*imun(), completed], 1, False)
    assert sorted(calls["apartment"]) == [("11230", "202605"), ("11305", "202605")]
    assert calls["presale"] == [("11230", "202605")]


def test_short_request_cannot_truncate_later_leaders_or_reuse_old_data(tmp_path, monkeypatch):
    monkeypatch.setattr(leaders, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(leaders.shared_data, "data_revision", lambda: "first")
    monkeypatch.setattr(leaders.kakao_station_distances, "cache_revision", lambda: "fixed")
    def rank(*args, limit, **kwargs):
        return {"rankings": {"price": [{"rank": i + 1} for i in range(limit)]}}
    with mock.patch.object(leaders, "calculate_rankings", side_effect=rank) as calculate:
        for size in (5, 20, 50):
            result = leaders.get_leaders("서울특별시", "테스트구", reference_month="2026-05", limit=size)
            assert [item["rank"] for item in result["items"]] == list(range(1, size + 1))
        assert calculate.call_count == 1
        monkeypatch.setattr(leaders.shared_data, "data_revision", lambda: "next")
        leaders.get_leaders("서울특별시", "테스트구", reference_month="2026-05")
        assert calculate.call_count == 2


@pytest.mark.parametrize("source_id,village,lot", [
    ("41461120070211", "양지리", "907"),
    ("41461120443880", "양지리", "925"),
    ("41220120449591", "학현리", "580"),
])
def test_corrected_numeric_lot_keeps_the_legal_village(monkeypatch, source_id, village, lot):
    entity = search.CATALOGUE_BY_ID[source_id]
    rows = trades.source_rows_for_entity(entity)
    assert [(trades._source_legal_dong(row), trades._source_jibun(row)) for row in rows] == [(village, lot)]
    good = sale(entity["name"], village, lot)
    monkeypatch.setattr(trades, "_deal_months", lambda _: ["202605"])
    matched = trades._matching_transactions(rows, entity["name"], "", 1, {
        (entity["lawdCd"], "202605"): [good, {**good, "legalDong": "다른리", "dealDate": "2026-05-02"}],
    })
    assert matched == [good]


def test_lookup_error_is_not_a_cached_zero_trade_ranking(monkeypatch):
    def failed(*args, **kwargs):
        raise OSError("failed lookup")
    monkeypatch.setattr(trades, "transactions_for_apartment_cached", failed)
    with pytest.raises(OSError, match="failed lookup"):
        leaders._load_transactions(imun(), "2026-11", True)


def test_marker_preserves_exact_latest_trade_and_true_average():
    rows = [
        sale("단지", "가동", "1", price=150000, dealDate="2026-02-05"),
        sale("단지", "가동", "1", price=185000, dealDate="2026-11-01", floor="5"),
        sale("단지", "가동", "1", price=109000, dealDate="2026-11-12", exclusiveArea=59.9),
        sale("단지", "가동", "1", price=220000, dealDate="2026-08-05"),
        sale("단지", "가동", "1", price=250000, dealDate="2026-12-05"),
    ]
    item = leaders._base_metrics({"name": "단지"}, rows, "2026-11", "70-89", station_lookup=lambda _: {})
    assert item["leaderPrice6m"] == 202500
    assert item["averagePrice12m"] == 185000
    assert item["previousDealPriceEok"] == 22
    assert (item["latestDealDate"], item["latestDealPriceEok"], item["latestDealFloor"],
            item["latestDealArea"]) == ("2026-11-01", 18.5, "5", 84.95)


def test_manseok_shared_lot_needs_a_verified_building():
    homes = [search.CATALOGUE_BY_ID[x] for x in ("28140100005460", "28140100218616")]
    def assigned(number):
        item = sale("만석비치타운 주공아파트", "만석동", "122", buildingDong=number, exclusiveArea=59.9)
        return [home["apartmentId"] for home in homes
                for row in trades.source_rows_for_entity(home)
                if trades._matches_transaction(row, item, home["name"], True, "28125")]
    assert assigned("106동") == ["28140100005460"]
    assert assigned("101동") == ["28140100218616"]
    assert assigned("") == assigned("999동") == []

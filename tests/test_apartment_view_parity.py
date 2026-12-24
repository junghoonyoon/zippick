"""Selected-unit regressions from the full production inventory."""
import datetime
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import budget_candidates as budget
import molit_transactions as sales
import presale_catalogue
import real_estate_search as search
import search_server as server


def test_area_option_retains_original_precision(monkeypatch):
    monkeypatch.setattr(sales, "transactions_for_apartment", lambda *a, **kw: [
        {"exclusiveArea": 98.4045, "dealDate": "2026-10-30"},
    ])
    result = sales.area_options_for_apartment("검증단지", entity={"status": ""})
    assert result[0]["value"] == "98.4045"
    assert sales._matches_area({"exclusiveArea": 99.4014}, result[0]["value"])
    assert sales.area_value(114.2802) == "114.2802"
    assert sales.area_value(59) == "59"


def test_quick_price_uses_same_thin_and_old_windows_without_other_area(monkeypatch):
    def trade(age, price):
        month = sales._deal_months(age+1)[-1]
        return {"exclusiveArea": 59.97, "dealDate": f"{month[:4]}-{month[4:]}-01",
                "dealAmountEok": price, "floor": "5"}
    deals = [trade(1, 9), trade(8, 7)]
    def lookup(name, **kwargs):
        return [t for t in deals if sales._matches_area(t, kwargs["area_label"])]
    monkeypatch.setattr(sales, "transactions_for_apartment_cached", lookup)
    monkeypatch.setattr(sales, "cached_month_coverage_for_apartment", lambda *a, **kw: {"complete": True})
    def bundle(label):
        return sales.cached_market_bundle_for_apartment("테스트", area_label=label, min_area=40,
                                                        lookback_months=36)["band"]
    assert bundle("59.97")["averagePriceEok"] == 8
    assert bundle("59.97")["lookbackMonths"] == 12
    assert bundle("40") is None
    deals[:] = [trade(20, 6)]
    assert bundle("59.97")["lookbackMonths"] == 36
    assert bundle("59.97")["latestDealPriceEok"] == 6


def test_presale_without_lot_rejects_partial_names_and_other_dongs():
    row = {"대표단지명": "계양 롯데캐슬", "상태": "입주예정", "법정동": "효성동"}
    deal = {"legalDong": "효성동", "apartment": "롯데", "jibun": "248-1"}
    assert not sales._matches_transaction(row, deal, row["대표단지명"])
    deal["apartment"] = row["대표단지명"]
    assert sales._matches_transaction(row, deal, row["대표단지명"])
    assert not sales._matches_transaction(row, dict(deal, legalDong="다른동"), row["대표단지명"])
    assert not sales._matches_transaction(dict(row, 법정동=""), deal, row["대표단지명"])
    assert presale_catalogue._address_proves({"address": "계양구 효성동123-30번지 일원"}, "효성동", "123-30")
    assert not presale_catalogue._address_proves({"address": "계양구 효성동123-301번지 일원"}, "효성동", "123-30")


def test_tenure_only_filters_discovery(monkeypatch):
    entity = search.CATALOGUE_BY_ID["11680120180009"]
    assert budget._is_rental_apartment(entity, entity)
    monkeypatch.setattr(budget, "_load_price_bands", lambda: [])
    monkeypatch.setattr(budget, "_apply_live_price", lambda row, **kw: row.update(
        priceIdentityVerified=True, priceSource="molit", latestDealPriceEok=16.9, latestDealDate="2026-11-07"))
    monkeypatch.setattr(budget, "_finalize_candidate_rows", lambda *a, **kw: None)
    result = budget.apartment_candidate_result(entity["name"], region=entity["district"], area="59.86",
                                                apartment_id=entity["apartmentId"], min_households=0, max_building_age=0)
    assert result["apartmentId"] == entity["apartmentId"]
    assert result["latestDealPriceEok"] == 16.9
    assert result["buildingAge"] == datetime.date.today().year - int(entity["approvedAt"][:4])


def test_sheet_does_not_restore_stale_year_or_trade(monkeypatch):
    entity = {"name": "확인단지", "apartmentId": "A", "district": "강남구", "legalDong": "대치동", "jibun": "1"}
    monkeypatch.setattr(budget, "_price_lookup_entity", lambda row: entity)
    monkeypatch.setattr(sales, "configured", lambda *a: True)
    monkeypatch.setattr(sales, "cached_month_coverage_for_apartment", lambda *a, **kw: {"complete": True})
    monkeypatch.setattr(budget, "_apply_live_price", lambda row, **kw: row)
    monkeypatch.setattr(budget, "attach_price_comparison", lambda *a: None)
    monkeypatch.setattr(server.momentum_signals, "attach_signals", lambda rows: None)
    args = dict(entity, region="강남구", buildYear=1980, buildingAge=46, areaLabel="59.96",
                latestDealPriceEok=12, latestDealDate="2025-04-01", latestDealFloor="8")
    result, status = server._apartment_location_score(args, prepared={})
    assert status == 200
    row = result["candidate"]
    assert not row["buildYear"] and not row["buildingAge"]
    assert row["latestTradeStatus"] == "no_selected_area_trade"
    assert row["latestDealPriceEok"] is None and row["latestDealFloor"] is None
    assert row["locationScore"]["score"] is None
    monkeypatch.setattr(sales, "cached_month_coverage_for_apartment", lambda *a, **kw: {"complete": False})
    assert server._apartment_location_score(args, prepared={})[1] == 503


def test_first_direct_card_collects_same_evidence_as_report_before_score(monkeypatch):
    entity = search.CATALOGUE_BY_ID["11680120180009"]
    events = []
    station = {}
    def collect(entities, **kwargs):
        assert entities == [entity]
        events.append("station")
        station.update(stationDistanceLowerBound=2000)
    def schools(site, allow_remote_lookup):
        events.append(("school", allow_remote_lookup))
        return {"score": 93 if allow_remote_lookup else None}
    def scored(rows, resolve):
        events.append(("score", rows[0]["educationEnvironment"]["score"]))
    monkeypatch.setattr(budget.shared_data, "mode", lambda: "primary")
    monkeypatch.setattr(budget, "_price_lookup_entity", lambda row: entity)
    monkeypatch.setattr(budget.kakao_station_distances, "configured", lambda: True)
    monkeypatch.setattr(budget.kakao_station_distances, "cached_station", lambda e: station)
    monkeypatch.setattr(budget.kakao_station_distances, "cached_coordinates", lambda e: None)
    monkeypatch.setattr(budget.kakao_station_distances, "enrich_entities", collect)
    monkeypatch.setattr(budget.education_environment, "education_environment_for_entity", schools)
    monkeypatch.setattr(budget.location_scores, "attach_scores", scored)
    monkeypatch.setattr(budget, "_decision_support", lambda *a: {})
    def run(selected):
        row = dict(name=entity["name"], region=entity["district"], priceSource="molit",
                   latestDealPriceEok=16.9, priceIdentityVerified=True)
        budget._finalize_candidate_rows([row], budget_eok=0, selected_apartment=selected,
                                        fast_mode=True, defer_report_data=True)
        return row
    run(False)
    assert events == [("school", False), ("score", None)]
    events.clear()
    assert run(True)["stationDistanceLowerBound"] == 2000
    assert events == ["station", ("school", True), ("score", 93)]
    events.clear()
    run(True)
    assert events == [("school", True), ("score", 93)]
    station.clear()
    events.clear()
    monkeypatch.setattr(budget.shared_data, "mode", lambda: "replica")
    run(True)
    assert events == [("school", False), ("score", None)]

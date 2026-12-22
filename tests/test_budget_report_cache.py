"""Behavior checks for indexed lookups and public report reuse."""
import json
from collections import OrderedDict

import budget_report_cache as cache
import molit_transactions as sales
import shared_data


def test_index_preserves_sale_order_boundaries_and_invalidates(monkeypatch):
    monkeypatch.setenv("ZIPPICK_DATA_MODE", "isolated")
    monkeypatch.setattr(sales, "_SALE_INDEX", None)
    calls = []
    revision = ["a"]
    monkeypatch.setattr(shared_data, "market_revision", lambda: revision[0])
    def offers(months):
        calls.append(revision[0])
        for value in [24.72, 23.51, 23.52, 24.73, 20.1, 24.05, 23.9]:
            yield value, "12345", {"dealAmountEok":value}
    monkeypatch.setattr(sales, "_sale_leads", offers)
    def matches():
        return [item["dealAmountEok"] for _, item in sales.cached_sales_in_price_range(23.52, 24.72)]
    assert matches() == matches() == [24.72, 23.52, 24.05, 23.9]
    assert calls == ["a"]
    revision[0] = "b"
    assert len(matches()) == 4 and calls == ["a","b"]


def test_market_revision_preserves_prices_only_for_building_changes(tmp_path):
    manifest = {"building_register_records.json":[5,1], "molit_transactions/11111_202612.json":[3,4]}
    def signature():
        revision = shared_data._manifest_revision(manifest)
        folder = tmp_path / "generations" / revision
        folder.mkdir(parents=True)
        (folder / "source-manifest.json").write_text(json.dumps(manifest))
        return shared_data._market_revision(tmp_path, revision)
    current = signature()
    manifest["building_register_records.json"] = [8,2]
    assert signature() == current
    manifest["molit_transactions/11111_202612.json"] = [12,3]
    assert signature() != current


def test_lookup_checks_identity_area_source_and_never_reuses_finances(monkeypatch):
    monkeypatch.setenv("ZIPPICK_DATA_MODE", "isolated")
    monkeypatch.setattr(cache, "_REPORTS", OrderedDict())
    monkeypatch.setattr(cache, "_HINTS", OrderedDict())
    row = dict(name="단지", region="구", legalDong="동", jibun="1", apartmentId="123",
               areaLabel="전용 59㎡", latestDealPriceEok=12, households=800, cash=2)
    cache.remember([row, {**row, "cash":9}])
    key, = cache._HINTS
    assert "cash" not in cache._FIELDS
    monkeypatch.setattr(shared_data,"data_revision",lambda:"next")
    monkeypatch.setattr(cache.budget_candidates, "_price_lookup_entity", lambda r:row)
    monkeypatch.setattr(cache.price_data_collection,"request",lambda e,**kw:{"status":"ready","sourceRevision":"next"})
    cache._REPORTS[key] = ("market","old","m",{"name":"단지"},None, [], (), {})
    monkeypatch.setattr(cache.apartment_reconstruction, "parcel_inputs", lambda e: ["new"])
    calls = []
    def refresh(report, entity):
        calls.append(entity["apartmentId"])
        report["reconstructionConditions"] = {"status":"ready"}
    def lookup(candidate, version="market"):
        return cache.lookup(candidate,version,"next","m",refresh)
    assert not lookup({**row,"areaLabel":"전용 84㎡"})
    assert not lookup({**row,"jibun":"2"})
    assert not lookup({**row,"apartmentId":"456"})
    assert not lookup(row, "new-market")
    assert lookup(row)["report"]["reconstructionConditions"]["status"] == "ready"
    assert "cash" not in lookup(row)["report"]
    assert calls == ["123"]
    monkeypatch.setattr(cache.price_data_collection,"request",lambda e,**kw:{"status":"collecting"})
    assert not lookup(row)


def test_peer_month_reads_are_shared_but_not_across_comparisons(monkeypatch):
    import report_price_comparison as peers
    calls = []
    monkeypatch.setattr(sales, "source_rows_for_entity", lambda *args: [{"lawdCd": "12345"}])
    monkeypatch.setattr(sales, "_row_lawd_cd", lambda r: r["lawdCd"])
    monkeypatch.setattr(sales, "_deal_months", lambda n: ["202601", "202602"])
    monkeypatch.setattr(sales, "_transaction_kinds_for_apartment", lambda *args: ["apartment"])
    monkeypatch.setattr(sales, "_read_cached_month_memory", lambda c, m, **kw: calls.append((c,m)) or [])
    def compare(*args):
        for name in ("A", "B"):
            peers._transactions({"name":name}, "전용 59㎡")
    monkeypatch.setattr(peers, "_compare", compare)
    peers.compare({}, {}, [], "59")
    assert calls == [("12345","202601"), ("12345","202602")]
    peers.compare({}, {}, [], "84")
    assert len(calls) == 4


def test_chart_provider_backoff_and_recovery(monkeypatch):
    import rone_estimates as charts
    from urllib.error import HTTPError
    now = [1.]
    attempts = []
    def fail(*a,**kw):
        attempts.append(now[0])
        raise HTTPError("https://example.invalid",503,"unavailable",{},None)
    monkeypatch.setattr(charts, "_retry_at", 0.)
    monkeypatch.setattr(charts, "_read_cache", lambda p: None)
    monkeypatch.setattr(charts, "urlopen", fail)
    monkeypatch.setattr(charts.time, "monotonic", lambda: now[0])
    for name in ("단지1","단지2"):
        assert charts.estimate(name,"가구")[1] == 503
    assert len(attempts) == 1
    now[0] += 61
    assert charts.estimate("단지3","가구")[1] == 503
    assert len(attempts) == 2


def test_budget_report_bundle_does_not_prepare_chart_series(monkeypatch):
    import search_server as server

    row = {"name": "단지A", "region": "테스트구", "legalDong": "테스트동", "jibun": "1",
           "apartmentId": "a", "latestDealPriceEok": 24.1,
           "latestDealDate": "2026-12-01", "latestDealExclusiveArea": 59.74,
           "signals": {"score": 75}}
    report = {**row, "priceComparison": {"status": "ready"}}
    bundle = {"report": report, "leaderContext": {
        "signals": {"score": 75, "leaderName": "동대장", "districtLeaderName": "구대장"}}}
    payload = {"allCandidates": [row], "candidates": [row], "candidateScoreDataReady": True}
    chart_calls = []
    monkeypatch.setattr(server.budget_report_cache, "remember", lambda rows: None)
    monkeypatch.setattr(server.budget_report_cache, "revision", lambda: "market")
    monkeypatch.setattr(server.budget_report_cache, "lookup", lambda *args: bundle)
    monkeypatch.setattr(server.shared_data, "data_revision", lambda: "source")
    monkeypatch.setattr(server.apartment_reconstruction, "revision", lambda **kwargs: "model")
    monkeypatch.setattr(server, "_budget_cache_key", lambda _: "version")
    monkeypatch.setattr(server, "_apartment_location_score", lambda args, **kw: (
        {"candidate": {**args, "locationScore": {"score": 83}}}, 200))
    monkeypatch.setattr(server.rone_estimates, "_read_cache", lambda *args: chart_calls.append("cache"))
    monkeypatch.setattr(server.rone_estimates, "estimate", lambda *args, **kw: chart_calls.append("estimate"))
    monkeypatch.setattr(server, "_molit_affordability_estimate", lambda *args, **kw: chart_calls.append("trades"))
    server._bundle_budget_reports(payload)
    assert payload["preparedCount"] == 1
    assert row["preparedApartment"]["score"]["locationScore"]["score"] == 83
    assert row["preparedApartment"]["score"]["signals"]["score"] == 75
    assert "budgetCharts" not in payload
    assert chart_calls == []

    # Even the early verified-result step must not start a chart worker.
    monkeypatch.setattr(server, "BUDGET_JOBS", {"job": {"done": False}})
    monkeypatch.setattr(server.shared_data, "mode", lambda: "replica")
    monkeypatch.setattr(server.rone_estimates, "temporarily_unavailable", lambda: False)
    class UnexpectedChartWorker:
        def __init__(self, *args, **kwargs):
            chart_calls.append("worker")
        def start(self):
            return None
    monkeypatch.setattr(server.threading, "Thread", UnexpectedChartWorker)
    server._update_budget_job_verified_result("job", payload)
    assert chart_calls == []
    assert server.BUDGET_JOBS["job"]["verifiedResult"]["verifiedResultReady"] is True


def test_recent_building_never_crosses_trade_parcel_or_refresh(monkeypatch):
    monkeypatch.setattr(cache, "_RECENT", OrderedDict())
    version = ["current"]
    monkeypatch.setattr(shared_data, "data_revision", lambda: version[0])
    monkeypatch.setattr(cache.apartment_reconstruction, "revision", lambda: "v1")
    trade = dict(apartmentId="1", legalDong="동", jibun="1", latestDealDate="2026-06-01",
                 latestDealExclusiveArea=59.7, latestDealPriceEok=9.0, priceIdentityVerified=True)
    report = {**trade, "reconstructionConditions": {"status":"ready"}, "cash":9}
    cache.remember_building(report, "current", "v1")
    assert "cash" not in cache.recent_building(trade)
    for field, value in dict(apartmentId="2", jibun="2", latestDealExclusiveArea=84.9, latestDealPriceEok=9.1).items():
        assert cache.recent_building({**trade,field:value}) is None
    version[0] = "new"
    assert cache.recent_building(trade) is None


def test_indexed_neighbors_keep_cross_border_and_unknown_location(monkeypatch):
    import report_price_comparison as peers
    target = dict(district="갑구",legalDong="동",jibun="1",households=800,approvedAt="2000",
                  latitude=37.51999,longitude=127.01999)
    across = {**target, "district":"을구", "latitude":37.52001, "longitude":127.02001}
    missing = {**target, "jibun":"3", "latitude":None,"longitude":None}
    far = {**target, "jibun":"4", "latitude":36.5}
    monkeypatch.setattr(peers.kakao_station_distances, "_load_cache", lambda:{"records":{},"geocodes":{}})
    master = [target,across,missing,far]
    monkeypatch.setattr(peers.real_estate_search, "APARTMENT_MASTER", master)
    expected = peers._candidates(target,peers.PEER_TIERS[0])
    assert [r for r,distance in expected] == [missing,across]
    monkeypatch.setattr(peers.real_estate_search, "APARTMENT_MASTER", master + [far]*210)
    assert peers._candidates(target,peers.PEER_TIERS[0]) == expected


def test_numbered_complex_skips_other_parcels_without_changing_trades(monkeypatch):
    row = {"법정동코드":"11111", "법정동":"시험동", "지번":"2", "대표단지명":"시험2단지"}
    trade = {"apartment":"시험2단지", "dealAmountManwon":12000, "legalDong":"시험동", "dealDate":"2026-12-01", "exclusiveArea":59.8}
    items = [dict(trade, jibun=str(i)) for i in range(1, 5)]
    monkeypatch.setattr(sales, "_deal_months", lambda _: ["202612"])
    original = sales._matches_transaction
    expected = [t for t in items if original(row, t, "시험2단지")]
    seen = []

    def check(*args, **kw):
        seen.append(args[1]["jibun"])
        return original(*args, **kw)

    monkeypatch.setattr(sales, "_matches_transaction", check)
    assert sales._matching_transactions([row], "시험2단지", "", 1, {("11111","202612"):items}) == expected == [items[1]]
    assert seen == ["2"]


def test_fallback_keeps_unidentified_rows_and_reindexes_replaced_catalogue():
    rows = [{"단지고유번호":x} for x in ("a", "b", "", "a")]
    assert list(sales._source_identity_rows(rows, "a")) == [rows[0], rows[2], rows[3]]
    assert list(sales._source_identity_rows(rows, "")) == rows
    assert list(sales._source_identity_rows(rows[1:2], "a")) == []

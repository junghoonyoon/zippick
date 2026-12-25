"""Shared reads and background price comparisons must preserve source and area."""
import json
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

import budget_candidates as budget
import budget_report_cache as reports
import molit_transactions as sales
import report_price_comparison as peers


def _concurrent(read):
    barrier = threading.Barrier(4)

    def run(index):
        barrier.wait(timeout=5)
        return read(index)

    with ThreadPoolExecutor(max_workers=4) as workers:
        return list(workers.map(run, range(4)))


def test_same_month_is_read_once_and_replaced_without_mixing_generations(tmp_path, monkeypatch):
    monkeypatch.setattr(sales, "TRANSACTION_CACHE_DIR", tmp_path)
    path = tmp_path / "12345_202601.json"

    def publish(name, timestamp):
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"lawdCd": "12345", "dealYmd": "202601", "fetchedAt": timestamp,
                                   "items": [{"apartment": name, "legalDong": "가동", "jibun": "1"}]}))
        tmp.replace(path)

    calls = []
    read = sales._read_month_entry

    def slow_read(*args):
        calls.append(args)
        time.sleep(.02)
        return read(*args)

    monkeypatch.setattr(sales, "_read_month_entry", slow_read)
    publish("이전", 1)
    rows = _concurrent(lambda _: sales._read_cached_month_memory("12345", "202601", allow_stale=True))
    old = rows[0]
    assert all(r is old for r in rows)
    assert sales._read_cached_month_memory("12345", "202601") is None
    assert len(calls) == 1
    publish("현재", time.time())
    new = sales._read_cached_month_memory("12345", "202601")
    assert len(calls) == 2 and new is not old
    index = sales._month_index(old)
    for items, name in [(old, "이전"), (new, "현재"), (old, "이전")]:
        assert sales._items_for_exact_names("12345", "202601", items, [name]) == items
        assert sales._items_for_source_row("12345", "202601", items, {"법정동": "가동", "지번": "1"}) == items
    assert sales._month_index(old) is index
    path.write_text("broken")
    assert sales._read_cached_month_memory("12345", "202601", allow_stale=True) is None


@pytest.fixture
def comparison(monkeypatch):
    version = ["source1"]
    monkeypatch.setattr(budget, "_COMPARISONS", OrderedDict())
    monkeypatch.setattr(budget, "_COMPARISON_STATS", dict.fromkeys(budget.comparison_stats(), 0))
    monkeypatch.setattr(budget, "shared_data", SimpleNamespace(mode=lambda: "replica", market_revision=lambda: version[0]))
    monkeypatch.setattr(budget.kakao_station_distances, "cache_revision", lambda: "stations")
    monkeypatch.setattr(sales, "catalogue_revision", lambda: "catalog")
    entity = dict(name="단지", apartmentId="123", legalDong="가동", jibun="1", district="강북구")
    calls = []

    def compare(row, target, other, area, *, cached_only):
        calls.append((area, cached_only, target["apartmentId"], version[0]))
        time.sleep(.01)
        return {"status": "ready", "areaLabel": area, "peers": [{"price": len(calls)}]}

    monkeypatch.setattr(peers, "compare", compare)
    return entity, calls, version


def test_overlapping_budgets_do_not_share_personal_data_or_mutable_results(comparison):
    entity, calls, _ = comparison

    def run(index):
        row = {"cash": index}
        budget.attach_price_comparison(row, entity, "84.67")
        return row

    rows = _concurrent(run)
    assert len(calls) == 1 and [r["cash"] for r in rows] == list(range(4))
    rows[0]["priceComparison"]["peers"][0]["price"] = 0
    assert run(4)["priceComparison"]["peers"][0]["price"] == 1
    assert all(row["priceComparison"]["peers"][0]["price"] == 1 for row in rows[1:])


def test_prepared_comparisons_follow_area_identity_and_revision(comparison, monkeypatch, tmp_path):
    entity, calls, version = comparison
    row = {**entity, "region": "강북구", "latestDealPriceEok": 10, "tradeAreaScope": {"label": "59.98"},
           "cash": 1234}
    (tmp_path / "recent.json").write_text(json.dumps({"payload": {"allCandidates": [row]}}))
    monkeypatch.setattr(reports, "_BUSY_UNTIL", 0)
    monkeypatch.setattr(budget, "_price_lookup_entity", lambda r: entity)
    keys = reports._recent_areas(tmp_path)
    assert len(keys) == 1 and 1234 not in keys[0]
    reports._warm_comparisons(keys)
    for area in ("59.98", "84.67", "59.98"):
        budget.attach_price_comparison(row, entity, area)
        assert row["priceComparison"]["areaLabel"] == area
    assert [c[:2] for c in calls] == [("59.98", True), ("84.67", False)]
    assert reports.state()["comparisonPrewarmHits"] == 2
    version[0] = "source2"
    budget.attach_price_comparison(row, entity, "59.98")
    budget.attach_price_comparison(row, {**entity, "apartmentId": "456"}, "59.98")
    assert [c[2:] for c in calls[-2:]] == [("123", "source2"), ("456", "source2")]


def test_transient_errors_and_source_changes_do_not_publish(comparison, monkeypatch):
    entity, calls, version = comparison
    compare = peers.compare

    def changing(*args, **kwargs):
        result = compare(*args, **kwargs)
        if len(calls) == 1:
            raise OSError
        if len(calls) == 2:
            version[0] = "changed"
        return result

    monkeypatch.setattr(peers, "compare", changing)
    row = {}
    budget.attach_price_comparison(row, entity, "84")
    assert row["priceComparison"]["status"] == "error"
    budget.attach_price_comparison(row, entity, "84")
    assert not budget._COMPARISONS
    budget.attach_price_comparison(row, entity, "84")
    assert len(calls) == 3 and len(budget._COMPARISONS) == 1


def test_warmup_defers_external_coordinates(monkeypatch):
    entities = [dict(name=name, legalDong="가동", district="강북구", jibun=name, households=1000,
                     approvedAt="2018-01-01") for name in ("가", "나", "다")]
    monkeypatch.setattr(peers.real_estate_search, "APARTMENT_MASTER", entities)
    monkeypatch.setattr(peers, "_entity_coordinates", lambda e: None)
    monkeypatch.setattr(peers, "_resolve_report_coordinates", lambda e: pytest.fail("unexpected geocoding"))
    trades = [{"dealDate": "2026-09-01", "dealAmountEok": 10}] * 4
    monkeypatch.setattr(peers, "_transactions", lambda e, a: trades)
    result = peers.compare({}, entities[0], [], "84", today=peers.datetime.date(2026, 10, 1), cached_only=True)
    assert result["status"] == "deferred"

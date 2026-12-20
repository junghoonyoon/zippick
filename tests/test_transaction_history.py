import gzip
import importlib.util
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import time
from unittest.mock import Mock

import pytest

import apartment_leaders as leaders
import molit_transactions as sales
import shared_data
import transaction_history as history

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "transaction-history.py"
spec = importlib.util.spec_from_file_location("history_tool", SCRIPT)
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


def trade(**changes):
    return {**dict(apartment="이문아이파크자이", legalDong="이문동", jibun="149-8",
                   exclusiveArea=84.95, dealDate="2026-08-18", floor="15", dealType="중개거래",
                   dealAmountManwon=206000, dealAmountEok=20.6, transactionKind="presale"), **changes}


@pytest.fixture
def source(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIPPICK_DATA_MODE", "isolated")
    monkeypatch.setattr(shared_data.config, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(sales, "TRANSACTION_CACHE_DIR", shared_data.cache_path("molit_transactions"))
    monkeypatch.setattr(sales, "enabled", lambda kind: True)
    monkeypatch.setattr(sales, "_disable_temporarily", lambda *a, **kw: None)
    return sales._cache_path("11230", "202608", "presale")


def save(rows):
    sales._write_cached_month("11230", "202608", rows, "presale")


def read():
    return sales._read_cached_month_memory("11230", "202608", "presale")


def events(path):
    seq = tool.versions(path, json.loads(path.read_bytes()), [], {})
    return [event for (a, _), (b, _) in zip(seq, seq[1:])
            for event in history.changes(a["items"], b["items"])]


def test_old_presale_is_preserved_but_never_returned_to_rankings(source):
    other = trade(dealDate="2026-08-10", dealAmountManwon=170000, dealAmountEok=17)
    save([trade(), other])
    assert len(read()) == 2
    before = shared_data.data_revision()
    save([other])
    assert shared_data.data_revision() != before
    assert read() == [other]
    assert events(source) == [("source_missing", trade(), None)]
    assert "206000" not in source.read_text()
    assert list(source.parent.glob("*.json")) == [source]
    previous = trade(dealDate="2026-05-09", floor="22", dealAmountManwon=183000, dealAmountEok=18.3)
    pair = (dict(name="이문아이파크자이", province="서울특별시", district="동대문구",
                 legalDong="이문동", jibun="149-8"), read()+[previous])
    winner, = leaders.calculate_rankings_from_pairs(
        "서울특별시", "동대문구", [pair], "70-89", "2026-11")["rankings"]["price"]
    assert winner["leaderPriceFallback"] and winner["leaderPrice"] == 176500
    assert winner["latestDealPriceEok"] == 17
    first_observed = json.loads(source.read_bytes())["itemsSince"]
    save([other])
    assert json.loads(source.read_bytes())["itemsSince"] == first_observed
    assert len(events(source)) == 1
    save([other, trade()])
    assert events(source)[-1] == ("added", None, trade())
    assert len(read()) == 2


@pytest.mark.parametrize("flag", [dict(cancellationDate="26.10.01"), dict(cancellationType="O"),
                                  dict(isCanceled=True)])
def test_cancellation_and_resale_are_not_conflated(flag):
    old, cancel = trade(), trade(**flag)
    assert list(history.changes([old], [cancel])) == [("cancelled", old, cancel)]
    assert not sales._is_market_transaction(cancel)
    assert list(history.changes([old], [cancel, old])) == [("cancelled", None, cancel)]
    assert not list(history.changes([cancel, old], [old, cancel]))


def test_changes_need_exact_evidence_and_preserve_multiplicity():
    old = trade()
    revised = trade(dealAmountManwon=201000, dealAmountEok=20.1)
    assert list(history.changes([old], [revised])) == [("correction_candidate", old, revised)]
    for change in [dict(jibun="150-1"), dict(apartment="이문아이파크자이 3단지")]:
        assert list(history.changes([old], [trade(**change)]))[0][0] == "correction_candidate"
    renumbered = trade(apartment="이문아이파크자이2단지", jibun="142-1")
    assert list(history.changes([old], [renumbered])) == [("correction_candidate", old, renumbered)]
    unrelated = trade(apartment="다른단지", jibun="150-1")
    assert list(history.changes([old], [unrelated])) == [
        ("ambiguous_change", old, None), ("added", None, unrelated)]
    for change in [dict(floor="16"), dict(exclusiveArea=84.92), dict(legalDong="다른동")]:
        assert [s for s, *_ in history.changes([old], [trade(**change)])] == ["source_missing", "added"]
    assert list(history.changes([old, old], [old])) == [("source_missing", old, None)]
    assert list(history.changes([old], [trade(buildingDong="103")]))[0][0] == "building_metadata"
    # A changed building number needs review, never treat it as metadata enrichment.
    original, changed = trade(buildingDong="102"), trade(buildingDong="103")
    assert list(history.changes([original], [changed])) == [("correction_candidate", original, changed)]
    assert list(history.changes([original, original], [changed]))[0][0] == "ambiguous_change"


def api_response(total, items=""):
    return (f"<response><header><resultCode>000</resultCode></header><body>"
            f"<totalCount>{total}</totalCount><items>{items}</items></body></response>")


@pytest.mark.parametrize("response", [api_response(1), "bad xml", api_response(1,
    "<item><aptNm>X</aptNm><dealYear>2026</dealYear><dealMonth>7</dealMonth><dealDay>1</dealDay>"
    "<dealAmount>10000</dealAmount><excluUseAr>84</excluUseAr></item>")])
def test_failed_or_wrong_month_cannot_record_disappearance(source, monkeypatch, response):
    save([trade()])
    monkeypatch.setattr(sales, "_month_cache_ttl", lambda month: -1)
    monkeypatch.setattr(sales, "_official_api_xml", Mock(return_value=response))
    assert sales.fetch_month("11230", "202608", "presale") == [trade()]
    assert events(source) == []
    monkeypatch.setattr(sales, "_official_api_xml", Mock(return_value=api_response(0)))
    assert sales.fetch_month("11230", "202608", "presale") == []
    assert events(source) == [("source_missing", trade(), None)]
    assert json.loads(source.read_bytes())["items"] == []


def test_archive_failure_prevents_replacement(source, monkeypatch):
    save([trade()])
    monkeypatch.setattr(history, "archive", Mock(side_effect=OSError("disk full")))
    with pytest.raises(OSError):
        save([])
    assert read() == [trade()]


def test_concurrent_writes_and_restart_preserve_every_observation(source):
    save([trade()])
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda i: save([trade(floor=str(i))]), range(4)))
    sales._MONTH_MEMORY_CACHE.clear()
    seq = tool.versions(source, json.loads(source.read_bytes()), [], {})
    assert len(seq) == 5
    assert {d["items"][0]["floor"] for d, _ in seq} == {"15", "0", "1", "2", "3"}
    assert read() == seq[-1][0]["items"]


def test_confirmation_needs_specific_evidence_and_cannot_change_prices(source):
    save([trade()])
    revised = trade(dealAmountManwon=200000, dealAmountEok=20)
    save([revised])
    before = source.read_bytes()

    def inspect():
        seq = tool.versions(source, json.loads(source.read_bytes()), [], {})
        return tool.inspect(source, seq, None, None)

    assert inspect()["correction_candidate"] == 1
    snapshot, = history.folder(source).glob("*.json.gz")
    old = history.read_snapshot(snapshot)
    key = tool.event_id(source.name, old["fetchedAt"], trade(), revised)
    with pytest.raises(ValueError):
        tool.confirm(source, key, "")
    with pytest.raises(ValueError):
        tool.confirm(source, "0"*64, "TEST-REF")
    tool.confirm(source, key, "TEST-REF")
    assert inspect()["corrected"] == 1
    assert source.read_bytes() == before and read() == [revised]


def test_history_import_is_repeatable_and_read_only_for_current_month(source, monkeypatch):
    import io
    import sys
    save([])
    original = source.read_bytes()
    old = dict(json.loads(original), fetchedAt=time.time()-100, items=[trade()])

    def run(name, payload):
        line = json.dumps([name, "unpublished", payload])
        fake = io.TextIOWrapper(io.BytesIO(gzip.compress(line.encode())))
        monkeypatch.setattr(sys, "stdin", fake)
        tool.restore(source.parent)

    run(source.name, old)
    run(source.name, old)
    assert events(source) == [("source_missing", trade(), None)]
    with pytest.raises(ValueError):
        run("../"+source.name, old)
    with pytest.raises(ValueError):
        run(source.name, dict(old, complete=False))
    assert source.read_bytes() == original and read() == []
    monkeypatch.setenv("ZIPPICK_DATA_MODE", "replica")
    with pytest.raises(shared_data.SharedDataError):
        run(source.name, old)


def test_deletion_and_reappearance_are_distinct_and_cancelled_rows_stay_out(source):
    save([trade()])
    save([])
    save([trade()])
    save([trade(cancellationType="O")])
    seq = tool.versions(source, json.loads(source.read_bytes()), [], {})
    counts = tool.inspect(source, seq, None, None)
    assert counts["source_missing"] == counts["reappeared"] == counts["cancelled"] == 1
    assert not any(sales._is_market_transaction(row) for row in read())


def test_missing_occurrences_are_separate_from_latest_state(source):
    old = trade()
    cancelled = trade(cancellationType="O")
    save([old, old, cancelled])
    save([old, cancelled])

    def latest():
        seq = tool.versions(source, json.loads(source.read_bytes()), [], {})
        return tool.inspect(source, seq, None, None)

    assert latest()["sameTermsReported"] == 1
    save([cancelled])
    assert latest()["onlyCancelled"] == 2
    save([])
    assert latest()["absentNow"] == 2
    assert not read()


def test_check_correction_uses_latest_complete_version_only(source):
    before = trade()
    after = trade(dealAmountManwon=201000, dealAmountEok=20.1)
    for rows, state in [
        ([after], "current"), ([dict(after, buildingDong="101")], "current"),
        ([], "not_current"), ([dict(after, floor="17")], "not_current"),
        ([dict(after, cancellationType="O")], "cancelled"),
        ([before], "original_only"), ([before, after], "ambiguous"),
        ([after, after], "ambiguous"),
    ]:
        assert history.correction_state(before, after, rows)["latestState"] == state
    save([before])
    save([after])
    snap, = history.folder(source).glob("*.json.gz")
    key = tool.event_id(source.name, history.read_snapshot(snap)["fetchedAt"], before, after)
    save([])
    with pytest.raises(ValueError, match="no longer"):
        tool.confirm(source, key, "review")
    assert read() == [] and not list(history.folder(source).glob("*.review"))


def test_official_recheck_no_stale_fallback_and_no_added_history_rows(source, monkeypatch):
    save([trade()])
    assert read() == [trade()]
    monkeypatch.setattr(sales, "_official_api_xml", Mock(return_value=api_response(1)))
    with pytest.raises(sales.OfficialTransactionError):
        sales.verify_sale_month(source.name)
    assert read() == [trade()]
    download = Mock(return_value=api_response(0))
    monkeypatch.setattr(sales, "_official_api_xml", download)
    assert tool.verify_months([source.name, source.name]) == 0
    assert download.call_count == 1
    assert read() == [] and events(source) == [("source_missing", trade(), None)]
    assert not sales.verify_sale_month(source.name)
    assert len(events(source)) == 1
    monkeypatch.setenv("ZIPPICK_DATA_MODE", "replica")
    with pytest.raises(shared_data.SharedDataError):
        sales.verify_sale_month(source.name)


def test_verification_stops_on_quota_and_keeps_original(source, monkeypatch):
    save([trade()])
    failed = Mock(side_effect=sales.OfficialTransactionError("22"))
    monkeypatch.setattr(sales, "_official_api_xml", failed)
    assert tool.verify_months([source.name, "11230_202601.json"]) == 1
    assert failed.call_count == 1 and read() == [trade()]
    with pytest.raises(ValueError):
        tool.verify_months(["../"+source.name])

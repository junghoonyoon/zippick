"""The REB overlay must connect the same site to search and sales, exactly once."""
import csv
import json
from collections import Counter
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

import build_leader_register_links as builder
import molit_transactions as sales
import real_estate_search as search


def test_every_reviewed_id_has_one_catalogue_entry_and_one_sales_source():
    with builder.OUTPUT.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        assert reader.fieldnames == builder.FIELDS
        rows = list(reader)
    assert Counter(r["단지고유번호"] for r in rows) == Counter(builder.EXACT | builder.ALIASES.keys())
    counts = Counter(e.get("apartmentId") for e in search.APARTMENT_MASTER)
    for r in rows:
        identifier = r["단지고유번호"]
        assert counts[identifier] == 1, identifier
        entity = search.CATALOGUE_BY_ID[identifier]
        assert entity["legalDong"] == r["법정동"]
        assert entity["jibun"] == r["지번"]
        assert str(entity["households"]) == r["세대수"]
        (source,) = sales.source_rows_for_entity(entity)
        assert source["단지고유번호"] == identifier
        assert source["거래명"] == r["거래명"]
        for alias in r["거래명"].split("|"):
            item = {"apartment": alias, "legalDong": r["법정동"], "transactionKind": "apartment",
                    "jibun": sales._source_jibun(source)}
            assert sales._matches_transaction(source, item, entity["name"]), identifier
            assert not sales._matches_transaction(source, {**item, "legalDong": "가상동"}, entity["name"])
            assert not sales._matches_transaction(source, {**item, "jibun": "55555-99"}, entity["name"])


def test_sky_l65_uses_sub_lot_from_address_and_both_official_ids():
    entity = search.CATALOGUE_BY_ID["11230120447352"]
    assert (entity["legalDong"], entity["jibun"], entity["kaptCode"]) == ("전농동", "620-47", "A10023083")
    (row,) = sales.source_rows_for_entity(entity)
    item = {"apartment": "청량리역롯데캐슬 SKY-L65", "transactionKind": "apartment",
            "legalDong": "전농동", "jibun": "620"}
    assert not sales._matches_transaction(row, item, entity["name"])


def test_shared_provisional_lot_never_merges_other_projects():
    homes = ["41220120457938", "41220120458730"]
    entities = [search.CATALOGUE_BY_ID[x] for x in homes]
    sources = [sales.source_rows_for_entity(e)[0] for e in entities]
    for index, row in enumerate(sources):
        sale = {"apartment": row["거래명"], "transactionKind": "apartment",
                "legalDong": "현덕면 화양리", "jibun": "가-"}
        matches = [i for i, (src, e) in enumerate(zip(sources, entities))
                   if sales._matches_transaction(src, sale, e["name"])]
        assert matches == [index]


def test_old_registry_change_requires_matching_id_dong_and_households():
    row = {
        "단지고유번호": "11500120330992", "필지고유번호": "1150010500115890000",
        "주소": "서울특별시 강서구 마곡동 1589", "세대수": "603", "단지종류": "1",
        "단지명_공시가격": "마곡힐스테이트", "단지명_건축물대장": "마곡 힐스테이트",
        "단지명_도로명주소": "", "사용승인일": "2015-01-01",
    }
    old = {**row, "시도": "서울특별시", "자치구": "강서구", "필지고유번호": "1150010500107250001",
           "대표단지명": "마곡 힐스테이트", "지번": "725-1"}
    confirmed = {("11500", "마곡동", "1589"): {"마곡힐스테이트"}}
    updated = builder.link(row, old, confirmed)
    assert (updated["이전지번"], updated["지번"]) == ("725-1", "1589")
    for changed in ({"단지고유번호": "11500120330993"}, {"세대수": "604"},
                    {"필지고유번호": "1150010600107250001"}, {"자치구": "강남구"}):
        with pytest.raises(ValueError, match="불일치"):
            builder.link(row, {**old, **changed}, confirmed)
    with pytest.raises(ValueError, match="임대"):
        builder.link({**row, "단지명_도로명주소": "마곡힐스테이트(임대)"}, old, confirmed)
    with pytest.raises(ValueError, match="매매 없음"):
        builder.link(row, old, {("11500", "마곡동", "725-1"): {"마곡힐스테이트"}})


def test_generator_checks_all_months_and_filters_canceled_direct_and_presale(tmp_path):
    for month in range(6, 12):
        ym = f"2026{month:02}"
        sale = {"legalDong": "테스트동", "jibun": "1-3", "dealAmountManwon": 12345,
                "exclusiveArea": 59.4, "dealDate": f"2026-{month:02}-04", "transactionKind": "apartment"}
        items = [
            {**sale, "apartment": "휴먼시아"},
            {**sale, "apartment": "직거래단지", "dealType": "직거래"},
            {**sale, "apartment": "취소단지", "cancellationType": "O"},
            {**sale, "apartment": "취소단지2", "cancellationDate": sale["dealDate"]},
            {**sale, "apartment": "취소단지3", "isCanceled": True},
            {**sale, "apartment": "입주예정단지", "transactionKind": "presale"},
        ]
        month_data = {"complete": True, "lawdCd": "11230", "transactionKind": "apartment",
                      "dealYmd": ym, "items": items}
        path = tmp_path / f"11230_{ym}.json"
        path.write_text(json.dumps(month_data))
    assert builder.sales_for_sites(tmp_path, ["11230"]) == {("11230", "테스트동", "1-3"): {"휴먼시아"}}
    path.write_text(json.dumps({**month_data, "complete": False}))
    with pytest.raises(ValueError, match="매매 자료 확인"):
        builder.sales_for_sites(tmp_path, ["11230"])

"""Check the real catalogue, then exercise the matcher with isolated trades."""
from collections import Counter
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

import apartment_transaction_addresses as addresses
import leader_trade_links as links
import molit_transactions as sales
import real_estate_search as search


def test_project_ids_resolve_one_source_with_exact_name_and_address():
    projects = list(links.read_rows(links.PROJECTS))
    ids = {r["단지고유번호"] for r in projects}
    assert len(ids) == len(projects) == 87
    counts = Counter(e.get("apartmentId") for e in search.APARTMENT_MASTER)
    for row in projects:
        key = row["단지고유번호"]
        assert key.startswith(f'zippick:molit:{row["법정동코드"]}:')
        assert counts[key] == 1
        entity = search.CATALOGUE_BY_ID[key]
        assert (entity["province"], entity["district"], entity["legalDong"], entity["jibun"]) == links.location(row)
        (source,) = sales.source_rows_for_entity(entity)
        assert source["단지고유번호"] == key
        kind = "presale" if row["상태"] in sales.PRESALE_STATUSES else "apartment"
        trade = dict(apartment=row["거래명"].split("|")[0], legalDong=row["법정동"], jibun=row["지번"], transactionKind=kind)
        assert sales._matches_transaction(source, trade, entity["name"]), key
        for change in (dict(jibun="99999"), dict(legalDong="가상동"), dict(apartment=row["거래명"]+"3차")):
            assert not sales._matches_transaction(source, {**trade, **change}, entity["name"])


def test_presale_alias_does_not_change_map_lot_or_let_in_other_towns_or_sales():
    entity = search.CATALOGUE_BY_ID["zippick:molit:41220:8b299e1bb27cb9d9"]
    (row,) = sales.source_rows_for_entity(entity)
    assert entity["jibun"] == row["지번"] == "가-"
    assert not any("2차" in name for name in entity["aliases"])
    item = dict(apartment="평택화양 서희스타힐스 센트럴파크", legalDong="현덕면 화양리",
                jibun="산184-2", transactionKind="presale")
    def owners(trade):
        return [r["지번"] for r in addresses.trade_rows([row])
                if sales._matches_transaction(r, trade, entity["name"])]
    assert owners(item) == ["산184-2"]
    assert not owners({**item, "legalDong": "다른면 화양리"})
    assert not owners({**item, "transactionKind": "apartment"})
    assert not owners({**item, "apartment": item["apartment"] + " 2차"})


def test_incheon_provisional_lot_keeps_second_phase_separate():
    ids = ["28260120453486", "28260120455760"]
    item = dict(apartment="신검단중앙역풍경채어바니티2차", legalDong="불로동",
                jibun="가-", transactionKind="apartment")
    matches = [key for key in ids for entity in [search.CATALOGUE_BY_ID[key]]
               for row in sales.source_rows_for_entity(entity)
               if sales._matches_transaction(row, item, entity["name"], True, "28290")]
    assert matches == [ids[1]]


def test_verified_coordinates_need_matching_id_dong_and_parcel(monkeypatch):
    import living_area_context as context
    import datetime
    monkeypatch.setattr(links.datetime, "date", type("CheckDay", (datetime.date,), {
        "today": staticmethod(lambda: datetime.date(2026, 12, 20))}))
    key = "11230120447352"
    base = {k: v for k, v in search.CATALOGUE_BY_ID[key].items() if k not in ("latitude", "longitude")}
    links.attach_reviewed_points({key: base})
    assert (base["latitude"], base["longitude"]) == (37.5794114, 127.0453793)
    for wrong in (dict(kaptCode="A10020919"), dict(legalDong="이문동"), dict(jibun="620")):
        other = {k: v for k, v in {**base, **wrong}.items() if k not in ("latitude", "longitude")}
        links.attach_reviewed_points({key: other})
        assert "latitude" not in other


def test_current_filing_names_use_only_the_reviewed_id_lot_and_feed():
    for uid, name, dong, lot in (
        ("41135120423964", "힐스테이트판교엘포레4단지", "대장동", "634"),
        ("41135120427893", "힐스테이트판교엘포레6단지", "대장동", "595"),
        ("41590120374118", "동탄역자이", "영천동", "892"),
        ("41480120457746", "산내마을5단지디에트르센트럴", "목동동", "916"),
        ("zippick:molit:11620:65447cc20aa8e563", "서울대벤처타운역푸르지오", "신림동", "1748"),
        ("zippick:molit:41463:3d4a143ff5cdfd70", "동백호수공원두산위브더제니스", "동백동", "478-10"),
    ):
        entity = search.CATALOGUE_BY_ID[uid]
        source, = sales.source_rows_for_entity(entity)
        alias, = [r for r in source["transactionAliases"]
                  if r["transactionAddressCorrection"]["transactionKind"] == "apartment"]
        assert alias["단지고유번호"] == uid
        trade = dict(apartment=name, legalDong=dong, jibun=lot, transactionKind="apartment")
        assert sales._matches_transaction(alias, trade, entity["name"]), uid
        for change in (dict(jibun="694"), dict(legalDong="다른동"), dict(transactionKind="presale"),
                       dict(apartment=name + "2차")):
            assert not sales._matches_transaction(alias, {**trade, **change}, entity["name"])

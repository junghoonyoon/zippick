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
    assert len(ids) == len(projects) == 112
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
        ("11260100618565", "대성유니트", "신내동", "803"),
        ("11380120131731", "은평뉴타운 제각말 푸르지오(5-2단지)", "진관동", "155"),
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


def test_jangwi_filings_keep_phases_separate_even_on_the_same_site():
    projects = [r for r in links.read_rows(links.PROJECTS) if r["대표단지명"].startswith("장위자이레디언트")]
    assert len(projects) == 4
    for phase in ["1단지", "2단지", "3단지", "4단지", "5단지", ""]:
        name = f"장위자이레디언트({phase})" if phase else "장위자이 레디언트"
        item = dict(apartment=name, legalDong="장위동", jibun="62-1", transactionKind="presale")
        owners = []
        for project in projects:
            e = search.CATALOGUE_BY_ID[project["단지고유번호"]]
            if any(sales._matches_transaction(r, item, e["name"]) for r in sales.source_rows_for_entity(e)):
                owners.append(e["name"])
        assert owners == ([name] if phase in ("1단지", "2단지", "3단지", "4단지") else [])


def test_numeric_sales_use_the_original_register_and_exact_address():
    for uid, lot, label in [("11530100604293", "752-19", "(752-19)"),
                            ("11530100604512", "806-62", "(806-62)"),
                            ("11530112048466", "807-41", "807-41"),
                            ("41310100449152", "625", "(625-0)")]:
        e = search.CATALOGUE_BY_ID[uid]
        assert e["name"] == e["legalDong"] + " " + lot
        source, = sales.source_rows_for_entity(e)
        item = dict(apartment=label, legalDong=e["legalDong"], jibun=lot, transactionKind="apartment")
        assert sales._matches_transaction(source, item, e["name"])
        for bad in [dict(apartment=label + "동"), dict(jibun=lot + "-1"), dict(legalDong="다른동")]:
            assert not sales._matches_transaction(source, {**item, **bad}, e["name"])


def test_incheon_planned_projects_have_queryable_codes():
    for name, code in (("인천가정2 B2블록 공공분양", "28275"), ("검단아테라자이", "28290")):
        home, = [e for e in search.APARTMENT_MASTER if e["name"] == name]
        source, = sales.source_rows_for_entity(home)
        assert sales._row_lawd_cd(source) == home["lawdCd"] == code


def test_juan_renamed_filing_stays_on_the_same_registered_parcel():
    entity = search.CATALOGUE_BY_ID["zippick:molit:28177:16091d6365281e7a"]
    source, = sales.source_rows_for_entity(entity)
    for name in ("주안극동스타클래스더로얄", "주안극동클래스더로얄"):
        trade = dict(apartment=name, legalDong="주안동", jibun="1696", transactionKind="apartment")
        assert sales._matches_transaction(source, trade, entity["name"])
        assert not sales._matches_transaction(source, dict(trade, jibun="1697"), entity["name"])

"""Search labels must never become physical identities or overwrite saved links."""
from collections import defaultdict
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

import apartment_identity as identity
import apartment_leaders as leaders
import budget_candidates as budget
import kakao_station_distances as stations
import molit_transactions as sales
import naver_complex as naver
import real_estate_search as search
import search_server as server


@pytest.mark.parametrize("query", [
    "목련 3단지", "목련우성3단지", "목련마을3단지", "경기도 안양시 동안구 호계동 목련3단지",
    "평촌 목련3단지", "안영시 호계동 목련 3단지",
])
def test_hogye_number_survives_every_lookup(query):
    item = search.suggest_apartments(query)[0]
    assert (item["displayName"], item["apartmentId"], item["jibun"], item["households"]) == (
        "목련3단지", "41173100006743", "1052-3", 902)
    entity = budget._price_lookup_entity(item)
    assert entity is budget._find_entity("목련3단지", "안양동안구")
    assert entity["name"] == "목련아파트"
    assert stations.entity_id(entity) == "da34f948be46c308"
    assert budget._candidate_display_name(item, entity) == item["displayName"]
    with patch.object(naver, "resolve", side_effect=AssertionError("unexpected live lookup")):
        naver.attach_static_links([item])
        assert item["naverComplexNo"] == "3022"
        naver.attach_links([item])
    assert item["naverDirectUrl"] == naver.complex_url("3022")
    assert item["naverPropertyUrl"] == naver.search_url("안양시 호계동 목련3단지 시세")
    assert item["displayName"] == item["naverComplexName"] == "목련3단지"


def test_separate_registers_share_only_the_reviewed_naver_page():
    items = search.suggest_apartments("호계동 목련")
    naver.attach_static_links(items)
    assert {r["displayName"]: r["naverComplexNo"] for r in items} == {
        "목련1단지": "1457", "목련2단지": "3015", "목련3단지": "3022",
        "목련5단지": "3023", "목련6단지": "1456", "목련7단지": "1459",
        "목련8단지경남": "3016", "목련8단지동아": "3016", "목련9단지": "1458"}
    assert len(items) == len({r["apartmentId"] for r in items}) == 9
    entities = [budget._price_lookup_entity(r) for r in items]
    assert len({leaders._entity_id(e) for e in entities}) == 9
    assert len({server._market_snapshot_key(r) for r in items}) == 9
    for item in items:
        assert item["naverDirectUrl"] == naver.complex_url(item["naverComplexNo"])
        assert item["naverPropertyUrl"] == naver.search_url(f"안양시 호계동 {item['naverComplexName']} 시세")
        if item["jibun"] == "1053-4":
            assert item["households"] == 258 and item["naverMappingNote"]
    assert not search.suggest_apartments("호계동 목련4단지")


def test_conflicting_identity_or_stale_link_never_crosses_to_a_sibling():
    row = search.suggest_apartments("호계동 목련3단지")[0]
    for change in (dict(jibun="1052-5"), dict(apartmentId="41173100050273"), dict(households=683),
                   dict(displayName="목련5단지"), dict(complexNo="3023"), dict(naverComplexNo="3023"),
                   dict(name="목련5단지"), dict(cortarNo="4117310500"), dict(region="노원구")):
        stale = {**row, "naverPropertyUrl": naver.complex_url("3023"), **change}
        naver.attach_links([stale])
        assert not stale["naverComplexNo"] and not stale["naverPropertyUrl"]
    assert budget._price_lookup_entity({**row, "name": "목련5단지"}) is None


@pytest.mark.parametrize("code, correct, wrong, building", [
    ("41173100006743", "목련우성", "목련우성5", ""),
    ("41173100006743", "목련우성", "목련우성5단지", ""),
    ("41173100006738", "목련경남", "목련동아", ""),
    ("41285100008007", "강촌마을(미도파)", "강촌마을(영남)", ""),
    ("41115100005882", "화서주공5단지", "화서주공4단지", ""),
    ("28177120095493", "월드스테이트(112~123)", "월드스테이트(201~205)", ""),
    ("11440120412603", "공덕SK리더스뷰", "공덕SK리더스뷰", "102"),
    ("41281100007862", "햇빛마을", "일신건영아파트(햇빛마을)", ""),
    ("11680100001444", "성원대치2단지아파트", "SH대치1단지아파트", ""),
    ("41281100007849", "샘터마을2", "샘터마을1단지", ""),
    ("11350120008119", "비콘드림힐3", "비콘드림힐2", ""),
])
def test_same_parcel_and_similar_names_do_not_mix_sales(code, correct, wrong, building):
    e = search.CATALOGUE_BY_ID[code]
    row, = sales.source_rows_for_entity(e)
    item = dict(apartment=correct, legalDong=e["legalDong"], jibun=e["jibun"], buildingDong=building)
    assert sales._matches_transaction(row, item, e["name"])
    assert not sales._matches_transaction(row, {**item, "apartment": wrong, "buildingDong": "202"}, e["name"])
    if building:
        assert not sales._matches_transaction(row, {**item, "buildingDong": ""}, e["name"])


def test_catalogue_roundtrip_and_existing_link_compatibility():
    groups = defaultdict(list)
    affected = []
    for e in search.CATALOGUE_BY_ID.values():
        groups[e["province"], e["district"], e["legalDong"], search.compact(e["name"])].append(e)
        if not e.get("displayName"):
            continue
        affected.append(e)
        for name in (identity.lookup_name(e), e["displayName"]):
            target = {**e, "region": e["district"], "name": name}
            assert budget._price_lookup_entity(target) is e, e["apartmentId"]
        assert {r["단지고유번호"] for r in sales.source_rows_for_entity(e)} == {e["apartmentId"]}
        old = naver.resolve_static(e["name"], e["legalDong"], e["jibun"], region=e["district"])
        row = {**e, "region": e["district"], "displayNameSource": "catalogue"}
        naver.attach_static_links([row])
        if old:
            if old["complexNo"] == "13214" and e["jibun"] == "284":
                assert not row.get("naverComplexNo")
            else:
                assert row["naverComplexNo"] == old["complexNo"]
        elif not e.get("catalogueNaver"):
            assert not row.get("naverComplexNo")
    assert affected
    for siblings in groups.values():
        if len(siblings) > 1:
            assert len({search.compact(e.get("displayName") or e["name"]) for e in siblings}) == len(siblings)


def test_same_address_rental_building_is_separate():
    item = dict(apartment="마포그랑자이", legalDong="대흥동", jibun="806")
    for code, building in (("11440120401223", "110"), ("11440120402973", "103")):
        entity = search.CATALOGUE_BY_ID[code]
        source, = sales.source_rows_for_entity(entity)
        for number in ("110", "103", ""):
            assert sales._matches_transaction(source, {**item, "buildingDong": number}, entity["name"]) == (number == building)


@pytest.mark.parametrize("code,first,last", [
    ("41281100007808", 901, 906), ("41281100007811", 907, 912),
    ("41281100007812", 913, 918), ("41281100007807", 919, 924),
])
def test_reb_building_ranges_are_exclusive(code, first, last):
    name = f"별빛마을9단지({first}동에서{last}동)" if first != 919 else "별빛마을9단지(기산)"
    entities = [e for e in search.CATALOGUE_BY_ID.values() if e["legalDong"] == "화정동" and e["jibun"] == "948"]
    assert len(entities) == 4
    for building in ("", str(first), f"{last}동", str(last + 1)):
        trade = dict(apartment=name, legalDong="화정동", jibun="948", buildingDong=building)
        actual = [e["apartmentId"] for e in entities if any(
            sales._matches_transaction(row, trade, e["name"]) for row in sales.source_rows_for_entity(e))]
        assert actual == ([] if building == str(last + 1) else [code])


@pytest.mark.parametrize("code,name,area", [
    ("41281100007810", "별빛마을7단지", 85.0), ("41281100007813", "별빛마을7단지", 84.95),
    ("11440120412603", "공덕SK리더스뷰", 84.94), ("11440120401223", "마포그랑자이", 96.97),
])
def test_reviewed_missing_building_is_bound_to_one_sale_register(code, name, area):
    entity = search.CATALOGUE_BY_ID[code]
    sources = [(e, sales.source_rows_for_entity(e)) for e in search.CATALOGUE_BY_ID.values()
               if e["legalDong"] == entity["legalDong"] and e["jibun"] == entity["jibun"]]
    assert len(sources) == 2
    item = dict(apartment=name, legalDong=entity["legalDong"], jibun=entity["jibun"], buildingDong="",
                transactionKind="apartment", dealAmountManwon=70000, exclusiveArea=area,
                dealType="중개거래", dealDate="2026-09-14")
    def matches(**changes):
        return [e["apartmentId"] for e, rows in sources
                if any(sales._matches_transaction(row, {**item, **changes}, e["name"]) for row in rows)]
    assert matches() == [code]
    assert not matches(buildingDong="999")
    assert not matches(transactionKind="rent")
    assert not matches(dealDate="2027-01-01")
    assert not matches(exclusiveArea=area + 0.001)
    assert not matches(jibun="999")
    assert not matches(apartment=name + "2")
    assert not sales._is_market_transaction({**item, "cancellationType": "O"})
    assert not sales._is_market_transaction({**item, "dealType": "직거래"})

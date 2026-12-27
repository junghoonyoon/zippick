"""Exercise newly arriving district files, cancelled deals and catalogue replacement."""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import apartment_leaders as leaders
import molit_transactions as sales
import presale_catalogue as sites
import real_estate_search as search
import shared_data


def trade(day=1, **changes):
    ym = sales._deal_months(2)[1]
    return {**dict(transactionKind="presale", apartment="새마을 별빛 1단지", legalDong="산곡동",
                   jibun="87-903", dealAmountManwon=60000+day, dealAmountEok=(60000+day)/10000,
                   floor="9", dealType="중개거래", exclusiveArea=59.97,
                   dealDate=f"{ym[:4]}-{ym[4:]}-{day:02}"), **changes}


def registered(**changes):
    return {**dict(name="기존단지", status="", lawdCd="28237", legalDong="산곡동", jibun="55",
                   province="인천광역시", district="부평구", city="인천시", aliases=[]), **changes}


@pytest.fixture
def mirror(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIPPICK_DATA_MODE", "isolated")
    monkeypatch.setattr(shared_data.config, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(sales, "TRANSACTION_CACHE_DIR", shared_data.cache_path("molit_transactions"))
    for field, value in (("_version", None), ("_months", {}), ("_indexes", None)):
        monkeypatch.setattr(sites, field, value)
    master = [registered()]
    for name in ("_registered_master", "_published_master", "APARTMENT_MASTER"):
        monkeypatch.setattr(search, name, master)
    monkeypatch.setattr(search, "CATALOGUE_BY_ID", {})
    monkeypatch.setattr(sales, "_PRESALE_ENTITY_INDEX", None)
    monkeypatch.setattr(sales, "_PRESALE_ENTITY_INDEX_SIGNATURE", None)
    return lambda rows: sales._write_cached_month("28237", sales._deal_months(2)[1], rows, "presale")


def test_new_month_updates_search_and_ranking_without_restart(mirror):
    assert len(leaders.matching_entities("인천광역시", "부평구")) == 1
    mirror([trade(), trade(2), trade(3, exclusiveArea=84.99), trade(4, isCanceled=True),
            trade(5, dealType="직거래"), trade(6, cancellationType="O")])
    entity, = search.suggest_apartments("새마을 별빛 1단지")
    uid = entity["apartmentId"]
    assert uid.startswith("zippick:presale:28237:")
    site = search.CATALOGUE_BY_ID[uid]
    assert site in leaders.matching_entities("인천광역시", "부평구")
    assert not sales.source_rows_for_entity(dict(site, jibun="87-904"))
    def prices(bucket):
        rows = sales.transactions_for_apartment_cached(site["name"], entity=site)
        return leaders.calculate_rankings_from_pairs("인천광역시", "부평구", [(site, rows)],
                bucket, trade()["dealDate"][:7])["rankings"]["price"]
    first, = prices("50-69")
    assert first["apartmentId"] == uid and first["leaderPrice6m"] == 60001.5
    assert not prices("70-89")
    mirror([trade(), trade(2, isCanceled=True)])
    assert not sites.refresh()
    assert not prices("50-69")
    mirror([trade(isCanceled=True)])
    assert sites.refresh() and uid not in search.CATALOGUE_BY_ID
    assert not sales.source_rows_for_entity(site)


@pytest.mark.parametrize("registered_dong,parcel,address,actual_dong,lot", [
    ("산곡1동", "87-903", "", "산곡동", "87-903"),
    ("곤지암읍", "636", "곤지암읍 곤지암리636번지", "곤지암읍 곤지암리", "636"),
    ("연희동", "", "연희동 166-10번지", "연희동", "166-10"),
    ("송정동", "31", "송정동 산31번지", "송정동", "산31"),
])
def test_matching_evidence_corrects_only_one_site(mirror, registered_dong, parcel, address, actual_dong, lot):
    old = registered(name=trade()["apartment"], status="입주예정", legalDong=registered_dong,
                     jibun=parcel, address=address, households=700)
    search._registered_master.append(old)
    mirror([trade(legalDong=actual_dong, jibun=lot)])
    assert sites.refresh()
    a, b = search.APARTMENT_MASTER
    assert (b["legalDong"], b["jibun"], b["households"]) == (actual_dong, lot, 700)
    assert old["legalDong"] == registered_dong
    row, = sales.source_rows_for_entity(b)
    assert sales._matches_transaction(row, trade(legalDong=actual_dong, jibun=lot), b["name"])
    assert not sales._matches_transaction(row, trade(legalDong=actual_dong, jibun=lot, apartment="새마을 별빛 2단지"), b["name"])


def test_never_infer_move_by_name_or_split_existing_feed(mirror):
    search._registered_master.extend([registered(name=trade()["apartment"], jibun="56"),
        registered(name="입주예정별빛", status="분양권", legalDong="", jibun="")])
    mirror([trade(), trade(2, apartment="입주예정별빛더스카이"), trade(3, apartment="공공임대아파트"),
            trade(4, apartment="지번미정", jibun="가-"), trade(5, apartment="임의이름", jibun="55")])
    assert not sites.refresh()
    assert not search.CATALOGUE_BY_ID


def test_29_unique_groups_and_verified_presale_only_aliases():
    keys = json.loads((Path(__file__).parent / 'fixtures/leader_presale_review_202611.json').read_text())
    assert len(set(map(tuple, keys))) == len(keys) == 29
    assert len({tuple(k[:-1]) for k in keys}) == 23
    for uid, lot, name in [
        ("zippick:molit:41500:14ccced30f30b15a", "79-4", "힐스테이트 이천역 1단지"),
        ("zippick:molit:28290:54b83cea889a4d77", "BL-AA10-1", "e편한세상 검단 웰카운티"),
    ]:
        e = search.CATALOGUE_BY_ID[uid]
        row, = sales.source_rows_for_entity(e)
        alias, = row["transactionAliases"]
        item = trade(legalDong=e["legalDong"], jibun=lot, apartment=name)
        assert sales._matches_transaction(alias, item, e["name"])
        assert not sales._matches_transaction(alias, dict(item, transactionKind="apartment"), e["name"])
        assert not sales._matches_transaction(alias, dict(item, apartment=name+" 2차"), e["name"])


def test_same_request_includes_first_presale_discovered_during_prefetch(mirror, monkeypatch):
    def prefetch(entities, months, cache_only):
        assert len(entities) == 1
        mirror([trade(), trade(2)])
    monkeypatch.setattr(leaders, "_prefetch_region_months", prefetch)
    result = leaders.calculate_rankings("인천광역시", "부평구", "50-69", trade()["dealDate"][:7])
    first, = result["rankings"]["price"]
    assert first["apartmentName"] == trade()["apartment"] and first["leaderPrice6m"] == 60001.5


def test_conflicting_identities_and_broken_month_do_not_replace_valid_snapshot(mirror):
    mirror([trade(), trade(2, jibun="88-3"), trade(3, apartment="새마을 별빛 2단지")])
    assert sites.refresh()
    entities = [e for e in search.APARTMENT_MASTER if e.get("presaleName")]
    assert len({e["apartmentId"] for e in entities}) == 3
    for e in entities:
        rows = sales.transactions_for_apartment_cached(e["name"], entity=e)
        assert [(v["apartment"], v["jibun"]) for v in rows] == [(e["name"], e["jibun"])]
    path = sales._cache_path("28237", sales._deal_months(2)[1], "presale")
    path.write_text('{"items":')
    shared_data.bump_data_revision()
    assert not sites.refresh()
    assert all(search.CATALOGUE_BY_ID[e["apartmentId"]] is e for e in entities)


def test_presale_only_in_twelfth_complete_month_enters_then_returns_to_six(mirror):
    month = sales._deal_months(13)[-1]
    old = [trade(i, dealDate=f"{month[:4]}-{month[4:]}-{i:02}") for i in (1, 2)]
    sales._write_cached_month("28237", month, old, "presale")
    entity, = search.suggest_apartments(trade()["apartment"])
    site = search.CATALOGUE_BY_ID[entity["apartmentId"]]

    def winner():
        reference = trade()["dealDate"][:7]
        pairs = leaders._load_transactions([site], reference, cache_only=True)
        return leaders.calculate_rankings_from_pairs(
            "인천광역시", "부평구", pairs, "50-69", reference)["rankings"]["price"][0]

    annual = winner()
    assert annual["leaderPriceFallback"] and annual["leaderPrice"] == 60001.5
    mirror([trade(3), trade(4)])
    sites.refresh()
    recent = winner()
    assert not recent["leaderPriceFallback"] and recent["leaderPrice"] == 60003.5
    assert recent["leaderPriceTransactionCount12m"] == 4

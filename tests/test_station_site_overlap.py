import json
from pathlib import Path
import re
import subprocess

import pytest
from shapely.geometry import Point, box
from shapely.strtree import STRtree

import build_station_site_overlap as batch
import build_exit_site_overlap as exits
import station_site_overlap as overlap


def test_overlapping_platform_ranges_are_counted_once_and_half_is_checked_before_rounding():
    index = STRtree([box(0, 0, 5, 10), box(1, 0, 5, 10)])
    for width, percent, qualifies in [
        (9.99, 50.05, True),
        (10, 50, True),
        (10.000001, 49.99, False),
    ]:
        actual = batch.measure(box(0, 0, width, 10), index, ["상계", "상계"])
        assert actual["percent"] == percent
        assert actual["atLeastHalf"] is qualifies
        assert actual["stationNames"] == ["상계"]
    assert batch.measure(box(10, 0, 20, 10), index, ["상계", "상계"]) is None


def test_exit_coverage_uses_the_union_and_distinguishes_exactly_half():
    index = STRtree([box(0, 0, 5, 10), box(1, 0, 5, 10)])
    sources = [{exits.OSM_SOURCE}, {exits.WALK_SOURCE}]
    half = exits.measure(box(0, 0, 10, 10), index, sources)
    assert (half["percent"], half["overHalf"], half["overlapSqm"]) == (50, False, 50)
    assert set(half["sourceUrls"]) == {exits.OSM_SOURCE, exits.WALK_SOURCE}
    assert exits.measure(box(0, 0, 9.999999, 10), index, sources)["overHalf"] is True
    assert exits.measure(box(5, 0, 10, 10), index, sources) is None


def test_seoul_exit_nodes_are_checked_against_the_railway(tmp_path):
    data = tmp_path / "underground.csv"
    data.write_text('노드링크 유형,노드 WKT,노드 유형 코드,지하철역명\n'
                    'NODE,POINT(127 37),1,상계\n'
                    'NODE,POINT(127 37),1,다른역\n'
                    'NODE,POINT(127.01 37),1,상계\n'
                    'NODE,POINT(127 37),3,상계\n', encoding="cp949")
    project = lambda x, y: ((x - 127) * 100_000, (y - 37) * 100_000)
    index = STRtree([Point(0, 0)])
    assert list(exits.seoul_points(data, exits.UNDERGROUND_SOURCE, index, ["상계"], project)) == [
        ((127, 37), exits.UNDERGROUND_SOURCE)]


def test_missing_attached_lot_keeps_result_at_representative_parcel_level():
    land = {"main": (box(0, 0, 10, 10), "2026-11-08"),
            "attached": (box(10, 0, 15, 10), "2026-11-08")}
    proof = {"parcels": {"main": 100, "attached": 50}, "sourceUrl": "https://example.go.kr/registered"}
    site, info = batch.choose_site(["main"], proof, land)
    assert (site.area, info["scope"], info["parcelCount"]) == (150, "whole_site", 2)
    site, info = batch.choose_site(["main"], proof, {"main": land["main"]})
    assert (site.area, info["scope"], info["parcelCount"]) == (100, "representative_parcel", 1)
    site, info = batch.choose_site(["main"], {**proof, "parcels":{"main":140}}, land)
    assert (site.area, info["scope"]) == (100, "representative_parcel")


def test_public_complex_outline_can_match_a_verified_name_alias_only_when_unique():
    parcel_geo = {"type": "Polygon", "coordinates": [[[127, 37], [127.0001, 37],
                                                               [127.0001, 37.0001], [127, 37.0001], [127, 37]]]}
    parcel = exits.sites.projected(parcel_geo, "EPSG:4326")
    features = [
        {"name": "옛단지이름아파트", "kind": "way", "osmId": 17,
         "geometry": {"type": "Polygon", "coordinates": [[[126.99999, 36.99999], [127.00011, 36.99999],
                                                                     [127.00011, 37.00011], [126.99999, 37.00011],
                                                                     [126.99999, 36.99999]]]}},
    ]
    boundaries = (STRtree([exits.sites.projected(row["geometry"], "EPSG:4326") for row in features]), features)
    entity = {"name": "현재 단지", "aliases": ["옛단지이름"]}
    mapped = exits.mapped_site(parcel, entity, boundaries)
    assert mapped and mapped[1:] == ("https://www.openstreetmap.org/way/17", ("way", 17))
    two = [*features, {**features[0], "name": "현재단지", "osmId": 18}]
    ambiguous = (STRtree([exits.sites.projected(row["geometry"], "EPSG:4326") for row in two]), two)
    assert exits.mapped_site(parcel, entity, ambiguous) is None
    assert exits.exit_result_quality({"status": "measured_exit", "scope": "whole_site"}) > exits.exit_result_quality(
        {"status": "measured_exit", "scope": "representative_parcel"})
    assert exits.exit_result_quality({"status": "estimated_no_overlap", "scope": "whole_site"}) > exits.exit_result_quality(
        {"status": "exit_coverage_unverified"})


def test_same_name_or_old_cached_models_cannot_use_another_parcel(monkeypatch):
    entity = {"apartmentId": "11", "province": "서울특별시", "district": "노원구", "legalDong": "상계동",
              "jibun": "173-1", "name": "벽산"}
    monkeypatch.setattr(overlap, "_load", lambda _: ("ready", {
        "records": {overlap.key_for(entity): {"status": "measured", "scope": "whole_site", "percent": 100}},
        "platformAsOf": "2026-12-24",
    }))
    assert overlap.for_apartment(entity)["percent"] == 100
    assert overlap.for_apartment(entity)["affectsScore"] is False
    assert overlap.for_apartment({**entity, "jibun": "172"})["status"] == "not_collected"
    assert overlap.for_apartment({**entity, "aggregate": True})["status"] == "ambiguous_site"


def test_report_shows_whole_site_threshold_without_using_representative_lot_as_the_whole():
    code = (Path(__file__).resolve().parents[1] / "앱화면/real-estate-search.html").read_text()
    js = re.search(r"^    function zippickStationSiteOverlapHtml\([^\n]+\) \{.*?^    \}", code, re.M | re.S).group()
    result = subprocess.run(["node"], input=js + """
        const assert = require("node:assert/strict");
        const esc = String, zippickReconstructionSourceIsOfficial = () => true;
        const base = {status:"measured",scope:"whole_site",percent:100,siteAreaSqm:40819,overlapSqm:40819,atLeastHalf:true};
        assert.match(zippickStationSiteOverlapHtml(base),/단지 대지의 약 100%.*승강장 250m/);
        assert.match(zippickStationSiteOverlapHtml(base),/면적의 절반 이상이에요/);
        assert.match(zippickStationSiteOverlapHtml({...base, scope:"representative_parcel"}),/절반 이상인지 판단하려면 부속 필지/);
        assert.doesNotMatch(zippickStationSiteOverlapHtml({...base, scope:"representative_parcel"}),/면적의 절반 이상이에요/);
        assert.match(zippickStationSiteOverlapHtml({...base,percent:42,atLeastHalf:false}),/절반 미만/);
        assert.doesNotMatch(zippickStationSiteOverlapHtml({status:"platform_unmapped_nearby"}),/0%|절반 미만/);
        const exit = {status:"measured_exit", percent:56.02, overHalf:true, scope:"representative_parcel"};
        assert.match(zippickStationSiteOverlapHtml({status:"no_overlap_in_map", exitReference:exit}),/출구 250m 참고값.*대표 필지.*56.02%.*절반을 넘어요.*단지 전체는/);
        assert.match(zippickStationSiteOverlapHtml({status:"no_overlap_in_map", exitReference:{status:"estimated_no_overlap",percent:0,scope:"whole_site"}}),/0% 추정/);
        assert.doesNotMatch(zippickStationSiteOverlapHtml({status:"no_overlap_in_map", exitReference:{status:"exit_coverage_unverified"}}),/0%/);
        const manual = {scope:"mapped_site", boundaryMethod:"manual_zippick_map", mapCheckedExits:"흑석역 1~4번",
            sourceUrls:["https://map.kakao.com/"], status:"measured_exit", percent:40.9, overHalf:false};
        const render = exitReference => zippickStationSiteOverlapHtml({status:"no_overlap_in_map", exitReference});
        assert.match(render(manual),/지도상 단지 외곽의 약 41%. 절반 미만/);
        assert.match(render(manual),/집픽 지도에서 단지 외곽을 직접 그려.*흑석역 1~4번/);
        assert.match(render({...manual,percent:0}),/0.5% 미만/);
        const zero = render({...manual,status:"estimated_no_overlap",percent:0});
        assert.match(zero,/0% 추정/);
        assert.doesNotMatch(zero,/750m/);
    """, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr

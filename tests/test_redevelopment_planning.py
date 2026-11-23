import copy
import datetime as dt
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

import redevelopment_planning as planning
import redevelopment_planning_import as importer

pytest.importorskip("shapely")
pytest.importorskip("pyproj")

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/redevelopment_planning_manifest.json"
DAY = dt.date(2026, 11, 22)
SOURCE = "https://www.eum.go.kr/web/gs/gv/gvGosiList.jsp"
CURRENT = {"zoning": "제2종 일반주거지역", "zones": ["제2종 일반주거지역"], "scope": "whole_site"}


@pytest.fixture
def manifest():
    return json.loads(FIXTURE.read_text())


def box(west, south, east, north):
    return {"type": "Polygon", "coordinates": [[
        [west, south], [east, south], [east, north], [west, north], [west, south],
    ]]}


def document(key="notice", **extra):
    return {"id": key, "title": "테스트 고시", "issuingAuthority": "테스트 지자체",
            "documentType": "district_unit_plan", "noticeNumber": f"테스트 고시 {key}",
            "sourceUrl": SOURCE, "reviewStatus": "verified", "announcedAt": "2026-10-01",
            "fetchedAt": "2026-10-02", "effectiveFrom": "2026-10-03", **extra}


def rule(key, kind, *, notice="notice", **extra):
    return {"id": key, "planningAreaId": "synthetic-plan", "documentId": notice,
            "ruleType": kind, "lifecycle": "verified", "legalStatus": "current_effective",
            "appliesTo": "whole_area", "conditions": [], "reviewer": "검증자",
            "verifiedAt": "2026-11-10", "effectiveFrom": "2026-10-03",
            "evidence": {"sourceUrl": SOURCE, "noticeNumber": f"테스트 고시 {notice}", "page": 4}, **extra}


def assess(manifest, *, day=DAY, current=CURRENT, status="ready"):
    snapshot = importer.compile_snapshot(manifest)
    return planning.evaluate(manifest["complexes"][0], current, snapshot, day=day, data_status=status)


def add_upper(manifest, **extra):
    manifest["documents"] = [document()]
    manifest["rules"] = [rule("upper", "far", farKind="upper", farPercent=280, **extra)]


def test_missing_plan_and_overlay_do_not_change_current_or_add_capacity(manifest):
    entity = manifest["complexes"][0]
    missing = planning.evaluate(entity, CURRENT, {}, day=DAY, data_status="not_collected")
    overlay = assess(manifest)
    assert missing["planning"]["status"] == "current_only"
    assert overlay["planning"]["status"] == "overlay_detected"
    assert overlay["current"] == missing["current"] == CURRENT
    assert overlay["planning"]["matchedAreas"][0]["intersectionRatio"] == 1
    assert overlay["planning"]["potentialZoning"] is None
    assert all(value is None for value in overlay["planning"]["far"].values())


def test_uplift_requires_verified_exact_scope_and_a_matching_current_zone(manifest):
    manifest["documents"] = [document()]
    manifest["rules"] = [rule("upgrade", "zoning_upgrade", legalStatus="future_conditional",
                              fromZone="제2종일반주거지역", toZone="제3종 일반주거지역",
                              conditions=[{"type": "rebuild", "description": "재건축 조건 충족"}])]
    result = assess(manifest)
    assert result["current"] == CURRENT
    out = result["planning"]
    assert out["status"] == "conditional_upgrade_verified"
    assert out["potentialZoning"]["status"] == "conditional"
    assert out["potentialZoning"]["to"] == "제3종 일반주거지역"
    assert out["sources"][0]["page"] == 4
    assert out["needsReview"] and not out["affectsOverallScore"]
    representative = {**CURRENT, "scope": "representative_parcel"}
    assert assess(manifest, current=representative)["planning"]["potentialZoning"] is None


def test_fars_restrictions_and_conditions_stay_separate(manifest):
    add_upper(manifest)
    manifest["documents"].append(document("approval", documentType="maintenance_plan"))
    conditional = {"type": "public", "description": "공공시설 제공", "verified": False}
    manifest["rules"] += [
        rule("max", "far", farKind="conditional_max", farPercent=330, legalStatus="future_conditional",
             conditions=[conditional]),
        rule("approved", "far", notice="approval", appliesTo="building_complex", approvalConfirmed=True,
             complexId=manifest["complexes"][0]["apartmentId"], farKind="approved", farPercent=271),
        rule("height", "height_limit", heightLimitMeters=65),
        rule("contribution", "public_contribution", contributionPercent=8,
             legalStatus="future_conditional", conditions=[conditional]),
    ]
    out = assess(manifest)["planning"]
    assert out["status"] == "approved_plan_verified"
    assert {k: out["far"][k] for k in ("upper", "conditionalMax", "approved")} == {
        "upper": 280, "conditionalMax": 330, "approved": 271,
    }
    assert out["farEvidence"]["approved"]["status"] == "approved"
    assert out["farEvidence"]["conditionalMax"]["status"] == "conditional"
    assert {r["type"]: r["value"] for r in out["restrictions"]} == {"height_limit": 65, "public_contribution": 8}
    assert out["needsReview"]
    manifest["rules"][2].pop("approvalConfirmed")
    with pytest.raises(ValueError, match="invalid rule value"):
        assess(manifest)


@pytest.mark.parametrize("method", ["polygon", "parcel_union", "point_based_estimate"])
def test_partial_and_point_coverage_cannot_publish_rule(manifest, method):
    add_upper(manifest)
    manifest["areas"][0]["geometry"] = box(126.869, 37.461, 126.871, 37.465)
    site = manifest["complexes"][0]
    site["matchMethod"] = method
    if method == "point_based_estimate":
        site["geometry"] = {"type": "Point", "coordinates": [126.8705, 37.463]}
    if method == "parcel_union":
        site["parcels"] = [{"geometry": box(126.870, 37.462, 126.871, 37.464)},
                           {"geometry": box(126.871, 37.462, 126.872, 37.464)}]
    out = assess(manifest)["planning"]
    assert out["status"] == "overlay_detected"
    assert out["matchedAreas"][0]["matchStatus"] == ("needs_review" if method == "point_based_estimate" else "partial")
    assert out["far"]["upper"] is None


def test_multiple_full_special_subareas_require_review(manifest):
    add_upper(manifest)
    for key in ("special-1", "special-2"):
        manifest["areas"].append({**manifest["areas"][0], "id": key, "type": "special_planning_zone",
                                  "parentAreaId": "synthetic-plan"})
    out = assess(manifest)["planning"]
    assert out["multipleSpecialAreas"]
    assert out["status"] == "overlay_detected" and out["needsReview"]
    assert out["far"]["upper"] is None


def test_partial_amendment_replaces_only_the_explicit_effective_rule(manifest):
    add_upper(manifest)
    manifest["rules"].append(rule("base", "far", farKind="base", farPercent=210))
    manifest["documents"].append(document("changed", supersedesDocumentId="notice", effectiveFrom="2026-11-23"))
    amendment = rule("amended", "far", notice="changed", farKind="upper", farPercent=260,
                     effectiveFrom="2026-11-23", replacesRuleIds=["upper"])
    manifest["rules"].append(amendment)
    assert assess(manifest)["planning"]["far"]["upper"] == 280
    tomorrow = dt.date(2026, 11, 23)
    assert assess(manifest, day=tomorrow)["planning"]["far"] == {
        "base": 210, "permitted": None, "upper": 260, "conditionalMax": None, "approved": None,
    }
    amendment["replacesRuleIds"] = ["base"]
    with pytest.raises(ValueError, match="invalid partial amendment"):
        assess(manifest, day=tomorrow)


def test_conflicting_rules_with_valid_scope_do_not_pick_highest(manifest):
    add_upper(manifest)
    manifest["areas"].append({**manifest["areas"][0], "id": "inner", "type": "special_planning_zone",
                              "parentAreaId": "synthetic-plan"})
    manifest["documents"].append(document("other"))
    manifest["rules"].append(rule("other", "far", notice="other", farKind="upper", farPercent=310,
                                  planningAreaId="inner", appliesTo="subarea", scopeId="inner"))
    out = assess(manifest)["planning"]
    assert out["status"] == "conflict"
    assert out["far"]["upper"] is None and out["needsReview"]
    assert len(out["conflicts"][0]["sources"]) == 2


def test_spatial_touch_wrong_crs_and_invalid_polygon(manifest):
    area = manifest["areas"][0]
    area["geometry"] = box(126.872, 37.462, 126.873, 37.464)
    assert assess(manifest)["planning"]["matchedAreas"] == []
    area["crs"] = "EPSG:5179"
    with pytest.raises(ValueError, match="check CRS"):
        assess(manifest)
    area["crs"] = "EPSG:4326"
    area["geometry"] = {"type": "Polygon", "coordinates": [[
        [126.870, 37.462], [126.872, 37.464], [126.870, 37.464], [126.872, 37.462], [126.870, 37.462],
    ]]}
    with pytest.raises(ValueError, match="invalid geometry"):
        assess(manifest)


def test_current_only_and_proposed_expired_or_future_not_confirmed(manifest):
    add_upper(manifest, effectiveTo="2026-11-22")
    assert assess(manifest)["planning"]["far"]["upper"] is None
    manifest["rules"][0].update(effectiveTo=None, effectiveFrom="2026-11-23")
    assert assess(manifest)["planning"]["far"]["upper"] is None
    manifest["areas"][0]["status"] = "proposed"
    assert assess(manifest)["planning"]["status"] == "proposed_only"
    manifest["areas"][0]["status"] = "designated"
    assert assess(manifest, status="stale")["planning"]["far"]["upper"] is None


def test_draft_candidates_are_invisible_until_validated_human_review(manifest):
    manifest["documents"] = [document()]
    candidate = rule("upper", "far", farKind="upper", farPercent=280)
    importer.stage_candidates(manifest, [candidate])
    assert manifest["rules"][0]["lifecycle"] == "draft"
    assert "reviewer" not in manifest["rules"][0]
    assert not importer.compile_snapshot(manifest)["planningRules"]
    assert assess(manifest)["planning"]["far"]["upper"] is None
    manifest["rules"][0]["evidence"].pop("page")
    with pytest.raises(ValueError, match="insufficient verified evidence"):
        importer.review_rule(copy.deepcopy(manifest), "upper", decision="verified", reviewer="검증자",
                             review_date=DAY.isoformat(), reason="원문 검증")
    manifest["rules"][0]["evidence"]["section"] = "원문 4절"
    importer.review_rule(manifest, "upper", decision="verified", reviewer="검증자",
                         review_date=DAY.isoformat(), reason="원문과 도면 대조")
    assert manifest["reviewLog"][0]["decision"] == "verified"
    assert assess(manifest)["planning"]["far"]["upper"] == 280


def test_snapshot_refresh_is_idempotent_identity_bound_and_recovers(manifest, tmp_path, monkeypatch):
    path = tmp_path / planning.FILE
    monkeypatch.setattr(planning.shared_data, "cache_path", lambda name: tmp_path / name)
    monkeypatch.setenv("ZIPPICK_DATA_MODE", "isolated")
    entity = manifest["complexes"][0]
    add_upper(manifest)
    first = importer.compile_snapshot(manifest)
    assert importer.install_snapshot(path, first) == 1
    assert importer.install_snapshot(path, first) == 0
    assert planning.for_apartment(entity, CURRENT, day=DAY)["planning"]["far"]["upper"] == 280
    assert planning.for_apartment({**entity, "jibun": "199"}, CURRENT, day=DAY)["planning"]["far"]["upper"] is None
    manifest["rules"][0]["farPercent"] = 260
    assert importer.install_snapshot(path, importer.compile_snapshot(manifest)) == 1
    assert planning.for_apartment(entity, CURRENT, day=DAY)["planning"]["far"]["upper"] == 260
    path.write_text("unreadable")
    assert planning.for_apartment(entity, CURRENT, day=DAY)["planning"]["dataStatus"] == "unavailable"
    monkeypatch.delenv(planning.FLAG, raising=False)
    model = {"version": "reconstruction-conditions-v1", "feasibility": {"points": 3}}
    assert planning.with_planning(model, entity, day=DAY) is model


def test_batch_example_and_no_failed_build_overwrite(tmp_path):
    out = tmp_path / planning.FILE
    command = [sys.executable, "-m", "redevelopment_planning_import", "build"]
    env = {**os.environ, "PYTHONPATH": str(ROOT / "pipeline"), "ZIPPICK_DATA_MODE": "isolated"}
    subprocess.run([*command, str(FIXTURE), "--output", str(out)], env=env, check=True)
    before = out.read_bytes()
    bad = tmp_path / "bad.json"
    bad.write_text('{"asOf":"2026-11-22","areas":[],"complexes":[]}')
    completed = subprocess.run([*command, str(bad), "--output", str(out)], env=env, capture_output=True)
    assert completed.returncode == 2
    assert out.read_bytes() == before


@pytest.mark.skipif(not shutil.which("node"), reason="Node required")
def test_report_html_keeps_current_and_legacy_view_and_escapes_source_text(manifest):
    html = (ROOT / "앱화면/real-estate-search.html").read_text()
    function = re.search(r"    function zippickPlanningHtml\(.*?(?=    function refreshZippickReconstructionSection)",
                         html, re.S).group()
    add_upper(manifest)
    manifest["areas"][0]["name"] = "<b>검증용 구역</b>"
    planning_data = assess(manifest)
    regulatory = {"observed": {"floorAreaRatio": 195.23, "buildingCoverageRatio": 14.39}}
    model = {"aiReview": {"regulatoryComparison": regulatory}}
    planning_data = planning.apply_to_report(model, planning_data)["redevelopmentPlanning"]
    script = r'''
const assert = require("node:assert/strict");
const esc = value => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;");
const zippickDevelopmentHtml = () => '<section class="zpr-section">기존 정보</section>';
const zippickReconstructionModel = item => item.reconstructionConditions;
const zippickDevelopmentRatingView = () => null;
''' + function + "\nconst data=" + json.dumps(planning_data, ensure_ascii=False) + r''';
assert.equal(zippickDevelopmentWithPlanningHtml({}), zippickDevelopmentHtml());
const rendered = zippickDevelopmentWithPlanningHtml({reconstructionConditions: {
    apartmentId: data.complexId, redevelopmentPlanning: data,
}});
assert.match(rendered, /기존 정보.*용도지역 및 재건축 계획/s);
assert.match(rendered, /현재 용도지역.*제2종 일반주거지역/s);
assert.match(rendered, /<table class="zpr-table zpr-rebuild-summary"[^>]*aria-label="재건축 주요 수치"/);
assert.match(rendered, /<th scope="row">상한 용적률<\/th>.*280%/s);
assert.match(rendered, /<details[^>]*><summary>공식 고시 및 적용 조건/);
const item = {reconstructionConditions:{apartmentId:data.complexId, redevelopmentPlanning:data}};
const integrated = zippickPlanningHtml(data, {observed:{floorAreaRatio:195.23, buildingCoverageRatio:14.39}});
const section = zippickDevelopmentWithPlanningHtml(item, `<section>${integrated}</section>`);
assert.equal((section.match(/aria-label="재건축 주요 수치"/g) || []).length, 1);
assert.match(section, /현재 용적률.*195.23%.*건폐율.*14.39%/s);
assert.match(section, /재건축 사업성이 좋은 편이에요.*195\.23%에서 280%로 오르면.*바닥 면적 100㎡당 약 143\.4㎡.*용적률 84\.77%p 증가/s);
assert.match(section, /재건축 사업성 · 참고 별점 5점 만점에 5점/);
assert.match(section, /zpr-planning-far-badge">상한 280% · 테스트 고시 notice/);
const combined = zippickPlanningHtml(data, {}, "", {state:"ready", projectType:"reconstruction", points:3.5});
assert.match(combined, /재건축 종합 · 참고 별점 5점 만점에 4.25점/);
assert.match(combined, /추진 단계 3.5점과 사업성 5점의 평균/);
const remodeling = zippickPlanningHtml(data, {}, "", {state:"ready", projectType:"remodeling", points:3});
assert.match(remodeling, /재건축 사업성 · 참고 별점 5점 만점에 5점/);
const weak = {...data, planning:{...data.planning, farAssessment:{
    basis:"upper", targetFar:280, currentFar:300, differencePp:-20, stars:1}}};
assert.match(zippickPlanningHtml(weak), /사업성이 아쉬워요.*고시 기준\(280%\)이 현재 용적률\(300%\)보다 20%p 낮아요/s);
assert.match(rendered, /&lt;b>검증용 구역/);
assert.doesNotMatch(rendered, /<b>검증용 구역|정비계획 확정 용적률|3종/);
assert.equal(zippickDevelopmentWithPlanningHtml({reconstructionConditions: {
    apartmentId: "wrong-id", redevelopmentPlanning: data,
}}), zippickDevelopmentHtml());
'''
    subprocess.run(["node"], input=script, text=True, check=True)


def test_expired_amendment_does_not_revive_replaced_rule(manifest):
    add_upper(manifest)
    manifest["documents"].append(document("replacement", supersedesDocumentId="notice", effectiveFrom="2026-11-20"))
    manifest["rules"].append(rule("amendment", "far", notice="replacement", farKind="upper", farPercent=250,
                                  effectiveFrom="2026-11-20", effectiveTo=DAY.isoformat(), replacesRuleIds=["upper"]))
    assert assess(manifest)["planning"]["far"]["upper"] is None


def test_shapefile_conversion_uses_prj_and_does_not_assert_legal_status(tmp_path):
    shapefile = pytest.importorskip("shapefile")
    from pyproj import CRS, Transformer

    origin = tmp_path / "areas.shp"
    project = Transformer.from_crs("EPSG:4326", "EPSG:5174", always_xy=True)
    coordinates = box(126.869, 37.461, 126.873, 37.465)["coordinates"][0]
    projected = [project.transform(*point) for point in reversed(coordinates)]
    with shapefile.Writer(str(origin)) as writer:
        writer.field("BND_ID", "C")
        writer.field("BND_NAME", "C")
        writer.field("SGG", "C")
        writer.poly([projected])
        writer.record("X1", "테스트 구역", "41210")
    origin.with_suffix(".prj").write_text(CRS.from_epsg(5174).to_wkt())
    area, = importer.convert_shapefile(origin, id_field="BND_ID", name_field="BND_NAME",
                                        jurisdiction_field="SGG", area_type="district_unit_plan",
                                        source_url=SOURCE, as_of=DAY.isoformat(), encoding="utf-8")
    assert area["status"] == "unknown" and area["originalCrs"] == "EPSG:5174"
    assert set(area["sourceFileHashes"]) == {"shp", "shx", "dbf", "prj"}
    assert area["geometry"]["coordinates"][0][0] == pytest.approx(projected_to_wgs84(projected[0]))


def projected_to_wgs84(point):
    from pyproj import Transformer

    return Transformer.from_crs("EPSG:5174", "EPSG:4326", always_xy=True).transform(*point)


def test_flag_on_withholds_legacy_scores_and_reads_snapshot(manifest, tmp_path, monkeypatch):
    import renewal_regulatory_assessment as legacy

    site = manifest["complexes"][0]
    model = {"apartmentId": site["apartmentId"], "identity": planning.identity(site),
             "feasibility": {"points": 3}, "planningReference": {"zoneName": CURRENT["zoning"]},
             "aiReview": {"regulatoryComparison": {
                 "parcel": {"pnu": "4121010300100010000", "zones": CURRENT["zones"],
                            "wholeSiteZoningVerified": True}, "points": 2,
             }}}
    monkeypatch.setenv(planning.FLAG, "1")
    monkeypatch.setenv("ZIPPICK_DATA_MODE", "isolated")
    monkeypatch.setattr(planning.shared_data, "cache_path", lambda name: tmp_path / name)
    monkeypatch.setattr(legacy, "dataset", lambda: {})
    monkeypatch.setattr(legacy, "_reference", lambda *args: {
        "pnu": "4121010300100010000", "sourceUrl": SOURCE, "checkedAt": DAY.isoformat(),
    })
    importer.install_snapshot(tmp_path / planning.FILE, importer.compile_snapshot(manifest))
    outcome = planning.with_planning(model, site, day=DAY)
    assert outcome["feasibility"]["status"] == "needsReview"
    assert outcome["aiReview"]["regulatoryComparison"]["points"] is None
    assert model["feasibility"]["points"] == 3
    assert outcome["redevelopmentPlanning"]["planning"]["status"] == "overlay_detected"
    assert outcome["redevelopmentPlanning"]["current"]["zoning"] == CURRENT["zoning"]
    monkeypatch.setenv("ZIPPICK_DATA_MODE", "primary")
    assert planning.with_planning(model, site, day=DAY)["redevelopmentPlanning"]["planning"]["dataStatus"] == "unavailable"


def test_http_refresh_adds_planning_only_while_enabled(manifest, tmp_path, monkeypatch):
    from urllib.parse import urlencode
    from urllib.request import urlopen
    import threading

    import search_server

    site = manifest["complexes"][0]
    model = {"apartmentId": site["apartmentId"], "identity": planning.identity(site),
             "status": "ready", "feasibility": {"points": 3}}
    monkeypatch.setenv("ZIPPICK_DATA_MODE", "isolated")
    monkeypatch.setattr(planning.shared_data, "cache_path", lambda name: tmp_path / name)
    monkeypatch.setattr(search_server.budget_candidates, "_find_entities", lambda *args: [site])
    monkeypatch.setattr(search_server.reconstruction_refresh, "refresh", lambda *args: model)
    monkeypatch.setattr(search_server, "_reconstruction_funding", lambda *args: {})
    importer.install_snapshot(tmp_path / planning.FILE, importer.compile_snapshot(manifest))
    try:
        server = search_server.SearchServer(("127.0.0.1", 0), search_server.Handler)
    except PermissionError:
        pytest.skip("local HTTP listener requires loopback binding")
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    query = urlencode({"apartment_id": site["apartmentId"], "name": "테스트 단지", "region": "광명시"})
    url = f"http://127.0.0.1:{server.server_port}/api/apartment-reconstruction?{query}"
    try:
        monkeypatch.delenv(planning.FLAG, raising=False)
        with urlopen(url, timeout=5) as response:
            assert json.load(response)["reconstructionConditions"] == model
        monkeypatch.setenv(planning.FLAG, "1")
        with urlopen(url, timeout=5) as response:
            result = json.load(response)["reconstructionConditions"]
        assert result.pop("redevelopmentPlanning")["planning"]["status"] == "overlay_detected"
        assert result["feasibility"]["status"] == "needsReview"
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


def test_haan4_official_parcel_scope_preserves_current_zoning_and_conditional_limits():
    manifest = json.loads((ROOT / "data/redevelopment_planning/haan4.json").read_text())
    snapshot = importer.compile_snapshot(manifest)
    site = manifest["complexes"][0]
    result = planning.evaluate(site, None, snapshot, day=DAY)
    assert result["current"]["zoning"] == "제2종 일반주거지역"
    assert result["current"]["pnu"] == "4121010300106510000"
    assert result["current"]["coverageRatio"] > 0.99999
    out = result["planning"]
    assert out["status"] == "conditional_upgrade_verified"
    assert [area["matchStatus"] for area in out["matchedAreas"]] == ["confirmed", "confirmed"]
    assert all(area["measuredIntersectionRatio"] > 0.99999 for area in out["matchedAreas"])
    assert out["far"] == {"base": 220, "permitted": 250, "upper": 280, "conditionalMax": 330, "approved": None}
    assert all(evidence["status"] == "conditional" and evidence["ceiling"] for evidence in out["farEvidence"].values())
    assert {rule["noticeNumber"] for rule in out["sources"]} == {"광명시 고시 제2024-82호", "광명시 고시 제2025-122호"}
    assert out["project"]["scope"] == "integrated"
    assert out["project"]["plannedHouseholds"] == 4119
    assert [event["date"] for event in out["project"]["stageHistory"]] == ["2024-03-18", "2024-07"]
    assert out["potentialZoning"]["to"] == "제3종 일반주거지역"
    assert not out["affectsOverallScore"]
    assert "8%" in " ".join(condition["description"] for condition in out["conditions"])

    without_document = copy.deepcopy(manifest)
    del without_document["areas"][1]["documentedWholeParcels"]
    assert assess(without_document, current=None)["planning"]["status"] == "overlay_detected"
    conflict = planning.evaluate(site, {**CURRENT, "zones": ["제3종일반주거지역"]}, snapshot, day=DAY)
    assert conflict["planning"]["status"] == "conflict"
    assert conflict["planning"]["potentialZoning"] is None
    assert conflict["planning"]["far"]["conditionalMax"] is None
    assert conflict["planning"]["project"]["scope"] == "integrated"
    assert planning.evaluate({**site, "jibun": "651-1"}, None, snapshot, day=DAY)["current"] is None


def test_haan4_report_and_funding_reject_legacy_ordinance_and_solo_allocation(monkeypatch, tmp_path):
    import apartment_reconstruction
    import reconstruction_funding
    import search_server

    manifest = json.loads((ROOT / "data/redevelopment_planning/haan4.json").read_text())
    entity = manifest["complexes"][0]
    snapshot = importer.compile_snapshot(manifest)
    monkeypatch.setenv(planning.FLAG, "1")
    monkeypatch.setenv("ZIPPICK_DATA_MODE", "isolated")
    monkeypatch.setattr(planning.shared_data, "cache_path", lambda name: tmp_path / name)
    importer.install_snapshot(tmp_path / planning.FILE, snapshot)
    old = {"identity": planning.identity(entity), "apartmentId": entity["apartmentId"],
           "feasibility": {"status": "assessed", "rating": {"points": 5}},
           "reconstructionSupply": {"plannedHouseholds": 1588, "generalSaleHouseholds": 149},
           "aiReview": {"rating": {"stars": 3}, "regulatoryComparison": {
               "siteAssessment": {"stars": 5}, "capacityReview": {"basisKind": "apartment_ordinance", "targetFar": 240}}}}
    monkeypatch.setattr(apartment_reconstruction, "analyze", lambda subject: old)
    monkeypatch.setattr(planning.dt, "date", type("AsOf", (dt.date,), {"today": classmethod(lambda cls: DAY)}))
    row = apartment_reconstruction.attach({}, entity)
    model = row["reconstructionConditions"]
    decision = model["redevelopmentPlanning"]["planning"]
    assert decision["decisionTrace"]["legacyBasisKind"] == "apartment_ordinance"
    assert decision["decisionTrace"]["reviewReason"] == "approved_project_far_unconfirmed"
    assert not decision["decisionTrace"]["fallbackUsed"]
    assert len(decision["decisionTrace"]["matchedAreaIds"]) == 2
    assert "haan34-integrated-project" in decision["decisionTrace"]["appliedRuleIds"]
    assert decision["scenarios"] == []
    assert model["projectPlan"]["plannedHouseholds"] == 4119
    assert "reconstructionSupply" not in model
    assert model["aiReview"]["regulatoryComparison"]["capacityReview"] is None
    assert model["aiReview"]["regulatoryComparison"]["siteAssessment"] is None
    assert model["aiReview"]["rating"]["stars"] is None
    monkeypatch.setattr(reconstruction_funding, "local_price", lambda _: pytest.fail("no solo estimate"))
    funding = search_server._reconstruction_funding(row, entity, lookup_trade=True)
    assert funding["reasonCode"] == "integrated_project_scope"
    assert all(funding[key] is None for key in ("stars", "targetFar", "plannedHouseholds", "generalSaleHouseholds"))
    assert not funding["affectsOverallScore"]

    other = {**entity, "apartmentId": "unmatched"}
    unknown = planning.apply_to_report(old, planning.evaluate(other, None, snapshot, day=DAY))
    plan = unknown["redevelopmentPlanning"]["planning"]
    assert plan["needsReview"] and plan["decisionTrace"]["reviewReason"] == "no_verified_area_match"
    assert plan["scenarios"][0]["assumedFar"] == 240
    assert unknown["aiReview"]["regulatoryComparison"]["capacityReview"] is None


def test_real_registry_requires_original_document_hash():
    manifest = json.loads((ROOT / "data/redevelopment_planning/haan4.json").read_text())
    del manifest["documents"][1]["fileHash"]
    with pytest.raises(ValueError, match="invalid planning rules"):
        importer.compile_snapshot(manifest)


def test_haan4_refresh_http_publishes_only_project_scoped_facts(tmp_path, monkeypatch):
    from urllib.parse import urlencode
    from urllib.request import urlopen
    import threading
    import search_server

    manifest = json.loads((ROOT / "data/redevelopment_planning/haan4.json").read_text())
    entity = manifest["complexes"][0]
    model = {"identity": planning.identity(entity), "apartmentId": entity["apartmentId"], "status": "ready",
             "aiReview": {"regulatoryComparison": {"capacityReview": {"basisKind": "apartment_ordinance", "targetFar": 240}}}}
    monkeypatch.setenv(planning.FLAG, "1")
    monkeypatch.setenv("ZIPPICK_DATA_MODE", "isolated")
    monkeypatch.setattr(planning.shared_data, "cache_path", lambda name: tmp_path / name)
    monkeypatch.setattr(planning.dt, "date", type("AsOf", (dt.date,), {"today": classmethod(lambda cls: DAY)}))
    monkeypatch.setattr(search_server.budget_candidates, "_find_entities", lambda *args: [entity])
    monkeypatch.setattr(search_server.reconstruction_refresh, "refresh", lambda subject: model)
    importer.install_snapshot(tmp_path / planning.FILE, importer.compile_snapshot(manifest))
    try:
        server = search_server.SearchServer(("127.0.0.1", 0), search_server.Handler)
    except PermissionError:
        pytest.skip("local HTTP listener requires loopback binding")
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        query = urlencode({"apartment_id": entity["apartmentId"], "name": "주공4", "region": "광명시",
                           "legal_dong": entity["legalDong"], "jibun": entity["jibun"]})
        with urlopen(f"http://127.0.0.1:{server.server_port}/api/apartment-reconstruction?{query}", timeout=10) as response:
            body = json.load(response)
        decision = body["reconstructionConditions"]["redevelopmentPlanning"]["planning"]
        assert decision["project"]["plannedHouseholds"] == 4119
        assert len(decision["decisionTrace"]["appliedRuleIds"]) == 6
        assert decision["decisionTrace"]["fallbackUsed"] is False
        assert decision["needsReview"] is True
        assert body["reconstructionFunding"]["reasonCode"] == "integrated_project_scope"
        assert body["reconstructionFunding"]["stars"] is None
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)

@pytest.mark.parametrize("conditional_max,upper,current,estimated,key,stars", [
    (330, 280, 195.23, False, "conditionalMax", 5),
    (None, 280, 250, False, "upper", 3),
    (None, 280, 300, False, "upper", 1),
    (None, 280, 280, False, "upper", 1),
    (330, 280, 195.23, True, "conditionalMax", None),
    (None, 280, None, False, "upper", None),
    (None, None, 195.23, False, None, None),
])
def test_business_rating_uses_verified_table_limit(conditional_max, upper, current, estimated, key, stars):
    evidence = {"sources": [{"verified": True}], "scope": "representative_parcel"}
    plan = {"dataStatus": "ready", "status": "verified_plan_rules",
            "far": {"conditionalMax": conditional_max, "upper": upper, "base": 220, "approved": 300},
            "farEvidence": {"conditionalMax": evidence, "upper": evidence}}
    regulatory = {"observed": {"floorAreaRatio": current},
                  "ratioEvidence": {"floorAreaRatio": {"estimated": estimated}}}
    result = planning.planning_far_assessment(plan, regulatory, {}, {})
    if key is None:
        assert result is None
    else:
        assert result["basis"] == key and result["stars"] == stars
        assert result["scope"] == "representative_parcel"
        assert result["affectsOverallScore"] is False
        assert result["targetFar"] == plan["far"][key]


def test_business_rating_uses_verified_coverage_and_ignores_unverified_limits(monkeypatch):
    import renewal_regulatory_assessment as regulatory

    monkeypatch.setattr(regulatory, "density_peer_comparison", lambda *args: {
        "thresholds": {"buildingCoverageRatio": (15, 25)}, "summary": "비교 단지",
    })
    plan = {"dataStatus": "ready", "status": "verified_plan_rules", "far": {"conditionalMax": 330, "upper": 280},
            "farEvidence": {"upper": {"sources": [{"verified": True}], "scope": "whole_site"}}}
    observed = {"floorAreaRatio": 200, "buildingCoverageRatio": 30}
    comparison = {"observed": observed}
    result = planning.planning_far_assessment(plan, comparison, {}, {})
    assert result["basis"] == "upper" and result["stars"] == 3
    assert result["peerSummary"] == "비교 단지"
    comparison["ratioEvidence"] = {"buildingCoverageRatio": {"estimated": True}}
    assert planning.planning_far_assessment(plan, comparison, {}, {})["stars"] == 5
    plan["status"] = "conflict"
    assert planning.planning_far_assessment(plan, comparison, {}, {}) is None

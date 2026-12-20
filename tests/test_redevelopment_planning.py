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


@pytest.mark.parametrize(("host", "port", "mode", "setting", "expected"), [
    ("127.0.0.1", 8766, "replica", None, True),
    ("localhost", 8766, "replica", "0", False),
    ("127.0.0.1", 8766, "primary", None, False),
    ("127.0.0.1", 8766, "isolated", None, False),
    ("127.0.0.1", 18770, "replica", None, False),
    ("0.0.0.0", 8766, "replica", None, False),
    ("127.0.0.1", 18770, "replica", "1", True),
])
def test_local_main_planning_startup_default(monkeypatch, host, port, mode, setting, expected):
    import search_server as server

    monkeypatch.setattr(server, "HOST", host)
    monkeypatch.setattr(server, "PORT", port)
    monkeypatch.setenv("ZIPPICK_DATA_MODE", mode)
    # Register the original environment value for restoration, including if absent.
    monkeypatch.setenv(planning.FLAG, setting or "")
    if setting is None:
        monkeypatch.delenv(planning.FLAG)
    server.configure_local_planning()
    assert planning.enabled() is expected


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
    result = planning.with_planning(model, entity, day=DAY)
    assert "redevelopmentPlanning" not in result
    assert result["statutoryAssessment"]["legalMaximum"] is True
    assert result["feasibility"] == model["feasibility"]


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
    function = re.search(r"    function zippickReconstructionPlanningData\(.*?(?=    function refreshZippickReconstructionSection)",
                         html, re.S).group()
    current_far_functions = "\n".join(
        re.search(r"    function " + name + r"\(.*?(?=    function )", html, re.S).group()
        for name in ("zippickCurrentFarDisplay", "zippickReconstructionSourceIsOfficial")
    )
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
''' + current_far_functions + function + "\nconst data=" + json.dumps(planning_data, ensure_ascii=False) + r''';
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
const headroom = (current, target, points=3) => zippickFarHeadroomCard({
    current, target, points, currentLabel:"현재 용적률", targetLabel:"법령상 최대 용적률", coverage:17.9});
const sample = headroom(230,300);
assert.match(sample, /재건축 잠재력은 보통이에요/);
assert.match(sample, /zpr-section-stars[^>]*--zpr-rating-fill:60%">★★★★★<\/span>\s*<span>3\.0\/5<\/span>/);
assert.match(sample, /3\.0\/5.*230%.*용적률 300%로 재건축하면.*30\.4% 늘어요.*\+70%p.*17\.9%/s);
for (const [target, expected] of [[75,1], [100,1], [109.999,1], [110,2], [124.999,2],
    [125,3], [149.999,3], [150,4], [199.999,4], [200,5]]) {
    assert.ok(headroom(100,target,expected).includes('data-zpr-far-points="'+expected+'"'));
}
const excess = headroom(342.72,300,1);
assert.match(excess, /용적률 300%로 재건축하면.*연면적이 .*12\.5% 줄어요.*기준 초과 42\.72%p.*class="zpr-far-excess"/s);
assert.doesNotMatch(excess, /class="zpr-far-delta"/);
assert.match(sample, /class="zpr-far-delta"/);
assert.doesNotMatch(sample, /zpr-far-excess/);
assert.doesNotMatch(headroom(100,100), /class="zpr-far-delta"/);
assert.equal(headroom(null,300), "");
assert.equal(headroom(0,300), "");
assert.equal(headroom(230,null), "");
const integrated = zippickPlanningHtml(data, {observed:{floorAreaRatio:195.23, buildingCoverageRatio:14.39}});
const section = zippickDevelopmentWithPlanningHtml(item, `<section>${integrated}</section>`);
assert.equal((section.match(/aria-label="재건축 주요 수치"/g) || []).length, 1);
assert.match(section, /현재 용적률.*195.23%.*건폐율.*14.39%/s);
assert.equal((section.match(/재건축 잠재력은 보통이에요/g) || []).length,1);
assert.equal((section.match(/조합원 분담금은 공사비와 분양 수입/g) || []).length,1);
assert.doesNotMatch(section, /재건축 사업성 판단 근거|사업성 참고 별점 근거 보기/);
assert.match(section, /현재 용적률 195.23%, 비교 기준 280%, 차이 \+84.77%p/);
assert.doesNotMatch(section, /100㎡당|바닥 면적/);
assert.match(section, /재건축 사업성 5점 만점에 3점/);
assert.match(section, /zpr-planning-far-badge">상한 280% · 테스트 고시 notice/);
const combined = zippickPlanningHtml(data, {}, "", {state:"ready", projectType:"reconstruction", points:3.5});
assert.match(combined, /재건축 사업성 5점 만점에 3점/);
assert.doesNotMatch(combined, /사업성 .*점의 평균/);
const remodeling = zippickPlanningHtml(data, {}, "", {state:"ready", projectType:"remodeling", points:3});
assert.match(remodeling, /재건축 사업성 5점 만점에 3점/);
const weak = {...data, planning:{...data.planning, farAssessment:{
    basis:"upper", targetFar:280, currentFar:300, differencePp:-20, stars:1}}};
assert.match(zippickPlanningHtml(weak), /재건축 잠재력은 매우 낮아요.*현재 용적률 300%, 비교 기준 280%, 차이 −20%p/s);
const selected = {basis:"national_residential_maximum", targetFar:300, currentFar:348.44,
    differencePp:-48.44, stars:1, scope:"representative_parcel", ordinance:{far:250}, sourceLabel:"제85조"};
const maximum = {...data, planning:{...data.planning, farAssessment:{...selected}, far:{upper:280}, potentialZoning:null,
    zoningReferenceAssessment:selected}};
const maximumHtml = zippickPlanningHtml(maximum);
assert.match(maximumHtml, /재건축 사업성 5점 만점에 1점/);
assert.match(maximumHtml, /현재 용적률 348\.44%, 비교 기준 300%, 차이 −48\.44%p/);
assert.match(maximumHtml, /법령상 최대 용적률.*300% 이하/s);
assert.match(maximumHtml, /조례 일반 용적률.*250% 이하/s);
assert.match(maximumHtml, /<th scope="row">상한 용적률<\/th>.*280%/s);
assert.match(maximumHtml, /사업 확정 용적률<\/th><td><strong>확정 수치 확인 전/);
assert.match(maximumHtml, /기준 용적률<\/th><td><strong>확인한 자료에 수치가 없어요/);
const noPlan = {...maximum, planning:{...maximum.planning, sources:[], conflicts:[]}};
assert.match(zippickPlanningHtml(noPlan), /기준 용적률<\/th><td><strong>공식 기준 확인 전/);
for (const [state, label] of [["unavailable","계획 자료 조회 실패"], ["stale","최신 계획 자료 확인 필요"]]) {
    const missing = {...noPlan, planning:{...noPlan.planning, dataStatus:state}};
    const html = zippickPlanningHtml(missing, {sourceState:"connection_error"});
    assert.ok(html.includes(`사업 확정 용적률</th><td><strong>${label}`));
    assert.ok(html.includes("건폐율</th><td><strong>건축 자료 조회 실패"));
}
assert.match(zippickPlanningHtml({...noPlan, planning:{...noPlan.planning,status:"conflict"}}),
  /사업 확정 용적률<\/th><td><strong>계획 자료 대조 필요/);
const shared = {basis:"national_residential_maximum", status:"insufficient", currentFar:233.35,
    currentFarSource:{sourceLabel:"공동 대지 건축물대장"}, headline:"공동 대지에 서로 다른 용도지역이 적용돼요.",
    reason:"구역별 건축 범위를 확인해야 해요.", sharedSite:{name:"같은 대지 아파트", households:1000,
      buildingCoverage:18.25, parcelCount:2, verifiedParcels:[{}, {}]}};
const sharedHtml = zippickPlanningHtml(noPlan, {statutoryAssessment:shared,
    observed:{floorAreaRatio:320, buildingCoverageRatio:47}});
assert.match(sharedHtml, /재건축 사업성.*검토 필요/s);
assert.match(sharedHtml, /현재 용적률.*233\.35%.*건폐율.*18\.25%/s);
assert.match(sharedHtml, /대표·부속 필지.*용도지역 확인 2필지/s);
assert.doesNotMatch(sharedHtml, /320%|47%|data-zpr-business-rated|NaN/);
const plainSite = {current:{zoning:"제3종일반주거지역", sourceUrl:"https://www.eum.go.kr/"},
    planning:{status:"current_only", dataStatus:"ready", spatialStatus:"no_match", far:{}}};
const sharedRated = {...shared, status:"ready", currentFar:234.93, targetFar:300, differencePp:65.07, stars:5,
    headline:"공동 대지 기준으로 더 지을 여유가 있어요."};
const bareHtml = zippickPlanningHtml(plainSite, {statutoryAssessment:sharedRated});
assert.match(bareHtml, /재건축 잠재력은 매우 높아요.*현재 용적률 234\.93%, 비교 기준 300%, 차이 \+65\.07%p/s);
assert.match(bareHtml, /현재 용도지역 출처/);
assert.doesNotMatch(bareHtml, /더 지을 여유|공식 고시 및 적용 조건|사업 확정 용적률|계획 자료 미연결|상한 용적률/);
const preliminary = {...shared, preliminaryReview:{
    headline:"이 가정에서는 재건축으로 용적률을 더 늘리기 어려워요.",
    current:{label:"현재 용적률",low:270.96,high:270.96},
    target:{label:"용도지역별 상한 합산 참고 범위",low:258.58,high:264.78},
    differencePp:{low:-12.38,high:-6.18}, affectsOverallScore:false
}};
const preliminaryHtml = zippickPlanningHtml(plainSite,{statutoryAssessment:preliminary});
assert.match(preliminaryHtml, /data-zpr-business-scenario.*참고 시나리오.*늘리기 어려워요/s);
assert.match(preliminaryHtml, /현재 용적률 270\.96%.*258\.58~264\.78%.*현재보다 6\.18~12\.38%p 낮아요/s);
assert.doesNotMatch(preliminaryHtml, /data-zpr-business-rated|NaN/);
const uncertain = {...shared, preliminaryReview:{kind:"comparison",
    headline:"보수적으로 보면 재건축 사업성은 보통이에요.",
    verdict:{grade:"typical", method:"lowest_growth", currentFar:200,targetFar:230,growthPercent:{low:15,high:25}},
    current:{label:"추정한 현재 용적률",low:200,high:200}, target:{label:"비교 용적률",low:230,high:250},
    differencePp:{low:30,high:50},affectsOverallScore:false}};
const uncertainHtml = zippickPlanningHtml(plainSite,{statutoryAssessment:uncertain});
assert.match(uncertainHtml, /참고 시나리오.*보수적으로 보면 재건축 사업성은 보통이에요/s);
assert.match(uncertainHtml, /현재 면적 대비 \+15%~\+25%.*현재 용적률 200%, 비교 기준 230%/s);
assert.doesNotMatch(uncertainHtml, /data-zpr-business-rated|NaN/);
const jevReference = {...uncertain, preliminaryReview:{...uncertain.preliminaryReview,
    headline:"수집한 추정치로 보면 재건축 사업성은 좋아요.", verdict:{...uncertain.preliminaryReview.verdict,
    grade:"favorable", method:"jev", selected:"reported_estimate", currentFar:200,targetFar:250}}};
const jevHtml = zippickPlanningHtml(plainSite,{statutoryAssessment:jevReference});
assert.match(jevHtml, /참고 시나리오.*재건축 사업성은 좋아요.*Jev가 현재 용적률의 대표 추정치를 골랐어요.*비교 기준 250%/s);
assert.doesNotMatch(jevHtml, /data-zpr-business-rated|NaN/);
const standalone = {reconstructionConditions:{apartmentId:data.complexId, statutoryAssessment:{
    ...preliminary, preliminaryReview:{kind:"threshold", headline:"현재 용적률이 비교 기준보다 낮아야 늘릴 여지가 생겨요.",
    target:{label:"대표 필지 용도지역의 법령상 최대",low:300,high:300}, detail:"현재 용적률을 확인해야 해요."}}}};
const standaloneHtml = zippickDevelopmentWithPlanningHtml(standalone);
assert.match(standaloneHtml, /기존 정보.*재건축 사업성.*비교 기준.*늘릴 여지가 생겨요/s);
assert.match(standaloneHtml, /대표 필지 용도지역의 법령상 최대 300%/);
assert.doesNotMatch(standaloneHtml, /data-zpr-business-rated|NaN/);
assert.equal(zippickDevelopmentWithPlanningHtml(standalone, standaloneHtml), standaloneHtml);

const threshold = standalone.reconstructionConditions.statutoryAssessment.preliminaryReview;
Object.assign(threshold, {outcome:"current_missing", affectsOverallScore:false});
threshold.target.basis = "designated_zone_reference";
standalone.reconstructionConditions.statutoryAssessment.scope = "representative_parcel";
standalone.reconstructionConditions.status = "reference_partial";
const display = {value:344.09, kind:"reference", affectsScore:false, scope:"different_households",
    sourceLabel:"세대수가 다른 대장", sourceUrl:"https://www.data.go.kr/data/15134735/openapi.do",
    asOf:"2026-12-18", scopeNote:"대장은 1,992세대, 단지 목록은 1,424세대예요."};
const currentFar = {status:"unconfirmed", displayEvidence:display};
standalone.reconstructionConditions.currentFloorAreaRatio = currentFar;
const unscoredChart = zippickDevelopmentWithPlanningHtml(standalone);
assert.match(unscoredChart, /별점 보류.*data-zpr-far-reference.*344\.09%.*300%/s);
assert.match(unscoredChart, /대장 용적률 참고값.*대표 필지 상한 참고값/s);
assert.match(unscoredChart, /대장은 1,992세대, 단지 목록은 1,424세대/);
assert.doesNotMatch(unscoredChart, /data-zpr-far-points|data-zpr-business-rated|data-far-model|기준 초과|연면적이 .*줄어요/);
const combinedReference = zippickPlanningHtml(
    zippickReconstructionPlanningData(standalone.reconstructionConditions),
    {statutoryAssessment:standalone.reconstructionConditions.statutoryAssessment}, "",
    {text:"재건축 검토 중", timeline:""}, false, zippickCurrentFarDisplay(standalone.reconstructionConditions)
);
assert.match(combinedReference, /data-zpr-far-reference.*<summary>용적률 근거 보기/s);
assert.equal((combinedReference.match(/data-zpr-far-reference/g) || []).length, 1);
assert.doesNotMatch(combinedReference, /data-zpr-far-points|data-zpr-business-rated/);
for (const kind of ["planned", "reference", "estimated"]) {
    for (const status of ["reference_partial", "stale", "connection_error"]) {
        const model = {...standalone.reconstructionConditions, status,
            currentFloorAreaRatio:{...currentFar, displayEvidence:{...display, kind}}};
        assert.equal(zippickDevelopmentWithPlanningHtml({reconstructionConditions:model})
            .includes("data-zpr-far-reference"), kind !== "planned" && status === "reference_partial");
    }
}
threshold.target.high = 400;
assert.doesNotMatch(zippickDevelopmentWithPlanningHtml(standalone), /data-zpr-far-reference/);
for (const [basis, label, low, high] of [
    ["hypothetical_residential_zones", "1~3종 일반주거지역 가정", 200, 300],
    ["unmatched_area_scenario", "용도지역별 상한 합산 참고 범위", 298.88, 299.96],
]) {
    threshold.target = {basis, label, low, high};
    const rangeHtml = zippickDevelopmentWithPlanningHtml(standalone);
    const rangeChart = rangeHtml.match(/<div data-zpr-far-reference data-zpr-far-reference-range>[\s\S]*?<\/div>/)[0];
    assert.ok(rangeChart.includes(label));
    assert.ok(rangeChart.includes(`${low}%~${high}%`));
    assert.ok(rangeChart.includes("344.09%"));
    assert.match(rangeChart, /기준 하한.*기준 상한/s);
    assert.match(rangeHtml, /별점 보류/);
    assert.doesNotMatch(rangeHtml, /data-zpr-far-points|data-zpr-business-rated|data-far-model|기준 초과/);
}
standalone.reconstructionConditions.currentFloorAreaRatio = {status:"unconfirmed"};
assert.doesNotMatch(zippickDevelopmentWithPlanningHtml(standalone), /data-zpr-far-reference/);
const syntheticFallback = {...plainSite, planning:{...plainSite.planning,dataStatus:"not_collected"}};
assert.doesNotMatch(zippickPlanningHtml(syntheticFallback, {statutoryAssessment:sharedRated}),
    /계획구역 자료가 아직 연결되지|공식 고시 및 적용 조건|사업 확정 용적률/);
const flat = {...sharedRated, stars:3, currentFar:300, differencePp:0};
assert.match(zippickPlanningHtml(plainSite,{statutoryAssessment:flat}),
    /재건축 잠재력은 보통이에요.*용적률 .*로 재건축하면 같은 대지에서 용적률 산정 연면적이 지금과 같아요/s);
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
            unplanned = json.load(response)["reconstructionConditions"]
        assert "redevelopmentPlanning" not in unplanned
        assert unplanned["statutoryAssessment"]["legalMaximum"] is True
        assert unplanned["feasibility"] == model["feasibility"]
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


def test_haan8_official_special_zone_beats_general_zoning_reference_for_both_sections():
    folder = ROOT / "data/redevelopment_planning"
    manifest = json.loads((folder / "haan4.json").read_text())
    supplement = json.loads((folder / "haan8.json").read_text())
    manifest["asOf"] = supplement["asOf"]
    manifest["areas"][0]["documentedWholeParcels"].update(
        supplement["existingAreaParcelProofs"]["haan-district-unit-plan"]
    )
    for key in ("areas", "complexes", "documents", "rules", "reviewLog"):
        manifest[key].extend(supplement[key])
    snapshot = importer.compile_snapshot(manifest)
    day = dt.date.fromisoformat(supplement["asOf"])

    for site in supplement["complexes"]:
        data = planning.evaluate(site, None, snapshot, day=day)
        assert data["current"]["pnu"] == "4121010300102600000"
        assert data["current"]["scope"] == "representative_parcel"
        result = planning.apply_to_report({"aiReview": {"regulatoryComparison": {
            "observed": {"floorAreaRatio": 160.42},
            "parcel": {"zones": ["제2종일반주거지역"]},
        }}}, data, entity=site)
        out = result["redevelopmentPlanning"]["planning"]
        assert out["decisionTrace"]["matchedAreaIds"] == [
            "haan-district-unit-plan", "haan-8-special-planning-zone"
        ]
        assert all(area["matchStatus"] == "confirmed"
                   and area["measuredIntersectionRatio"] > 0.99999 for area in out["matchedAreas"])
        assert out["far"] == {"base": 220, "permitted": 250, "upper": 280, "conditionalMax": 330, "approved": None}
        assert out["farAssessment"]["basis"] == "conditionalMax"
        assert out["farAssessment"]["targetFar"] == 330
        assert out["farAssessment"]["scope"] == "representative_parcel"
        assert out["needsReview"] and out["project"] is None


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
    assert decision["farAssessment"]["basis"] == "conditionalMax"
    assert decision["farAssessment"]["targetFar"] == 330
    assert decision["zoningReferenceAssessment"] is None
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


@pytest.mark.parametrize(("zone", "ordinance_far", "maximum_far"), [
    ("제1종일반주거지역", 150, 200),
    ("제2종일반주거지역", 200, 250),
    ("제3종일반주거지역", 250, 300),
])
def test_missing_plan_keeps_regulatory_maximum_unrated(manifest, zone, ordinance_far, maximum_far):
    entity = {"apartmentId": "11380100000661", "province": "서울특별시", "district": "은평구",
              "legalDong": "증산동", "jibun": "244"}
    current = {"zoning": zone, "zones": [zone],
               "scope": "representative_parcel", "sourceUrl": SOURCE}
    regulatory = {
        "parcel": {"zones": [zone], "districtPlanName": ""},
        "observed": {"floorAreaRatio": 348.44, "buildingCoverageRatio": 25.22},
        "ordinanceReferences": [{"zoneName": zone, "generalFar": ordinance_far,
                                 "apartmentFar": ordinance_far, "farClause": "제48조",
                                 "sourceUrl": "https://www.law.go.kr/LSW/ordinInfoP.do?ordinSeq=2149501",
                                 "checkedAt": DAY.isoformat()}],
        "capacityReview": {"basisKind": "seoul_far_estimate", "targetFar": 300},
    }
    model = {"identity": entity, "projectPlan": {"status": "not_found"},
             "aiReview": {"regulatoryComparison": regulatory}}
    snapshot = importer.compile_snapshot(manifest)

    def report():
        return planning.apply_to_report(
            model, planning.evaluate(entity, current, snapshot, day=DAY), entity=entity)

    result = report()
    plan = result["redevelopmentPlanning"]["planning"]
    reference = plan["zoningReferenceAssessment"]
    assert reference["targetFar"] == maximum_far
    assert plan["farAssessment"] is None and plan["farReviewStatus"] == "needsReview"
    assert reference["ordinance"]["far"] == ordinance_far
    assert bool(reference.get("useRestriction")) == (zone == "제1종일반주거지역")
    assert reference["stars"] is None
    assert not reference["affectsOverallScore"] and not reference["approvedCapacity"]
    assert set(plan["far"].values()) == {None}
    assert plan["needsReview"]
    assert not plan["decisionTrace"]["fallbackUsed"]
    assert plan["decisionTrace"]["zoningReferenceBasis"] == "national_residential_maximum"
    assert result["feasibility"]["rating"] is None

    regulatory["parcel"]["districtPlanName"] = "별도 계획 확인 필요"
    assert report()["redevelopmentPlanning"]["planning"]["farAssessment"] is None
    regulatory["parcel"]["districtPlanName"] = ""
    model["projectPlan"]["status"] = "ready"
    assert report()["redevelopmentPlanning"]["planning"]["farAssessment"] is None
    model["projectPlan"]["status"] = "not_found"
    regulatory["ordinanceReferences"][0].pop("sourceUrl")
    reference = report()["redevelopmentPlanning"]["planning"]["zoningReferenceAssessment"]
    assert reference["targetFar"] == maximum_far and reference["ordinance"] is None


def test_verified_upper_used_when_conditional_max_is_absent(manifest):
    add_upper(manifest)
    model = {"aiReview": {"regulatoryComparison": {
        "parcel": {"zones": ["제2종일반주거지역"]},
        "observed": {"floorAreaRatio": 200},
    }}}
    result = planning.apply_to_report(model, assess(manifest))["redevelopmentPlanning"]["planning"]
    assert (result["farAssessment"]["basis"], result["farAssessment"]["targetFar"]) == ("upper", 280)
    assert result["far"]["upper"] == 280
    assert result["farAssessment"]["differencePp"] == 80
    assert result["decisionTrace"]["assessmentBasis"] == "upper"


def test_genuinely_absent_plan_uses_national_maximum_with_matching_site_ratios(manifest):
    manifest["areas"][0]["geometry"] = box(126.8, 37.4, 126.81, 37.41)
    manifest["complexes"][0]["coverageConfirmed"] = True
    model = {"projectPlan": {"status": "not_found"},
             "aiReview": {"regulatoryComparison": {"parcel": {}}},
             "profile": {"scope": "whole_registered_site", "householdScopeDiffers": True,
                         "floorAreaForRatioSqm": 125488.46, "landAreaSqm": 43239.8}}
    regulatory = model["aiReview"]["regulatoryComparison"]
    regulatory["parcel"]["zones"] = ["제3종일반주거지역"]
    regulatory["observed"] = {"floorAreaRatio": 290.22, "buildingCoverageRatio": 22.96}
    current = {**CURRENT, "zoning": "제3종일반주거지역", "zones": ["제3종일반주거지역"]}
    data = planning.evaluate(manifest["complexes"][0], current, importer.compile_snapshot(manifest), day=DAY)
    result = planning.apply_to_report(model, data)["redevelopmentPlanning"]["planning"]["farAssessment"]
    assert (result["targetFar"], result["differencePp"], result["stars"]) == (300, 9.78, 1)
    assert result["coverageVote"] is None
    model["profile"]["landAreaSqm"] = 42000
    result = planning.apply_to_report(model, data)["redevelopmentPlanning"]["planning"]["farAssessment"]
    assert result["stars"] is None



def test_haan_catalogue_uses_verified_parcel_limits_and_separates_designation():
    inputs = ROOT / "data/redevelopment_planning"
    manifest = importer.load_manifest(inputs / "haan4.json", [inputs / name for name in (
        "haan7.json", "haan8.json", "haan_remaining.json")])
    snapshot = importer.compile_snapshot(manifest)
    day = dt.date(2026, 11, 25)
    assert len(manifest["complexes"]) == 14
    for entity in manifest["complexes"]:
        decision = planning.evaluate(entity, CURRENT, snapshot, day=day)
        plan = planning.apply_to_report({}, decision)["redevelopmentPlanning"]["planning"]
        is_haan13 = entity["jibun"] == "200"
        key = "upper" if is_haan13 else "conditionalMax"
        target = 250 if is_haan13 else 330
        assert (plan["farAssessment"]["basis"], plan["farAssessment"]["targetFar"]) == (key, target)
        assert plan["farReviewStatus"] == "ready"
        assert plan["far"]["approved"] is None
        assert all(row["matchStatus"] == "confirmed" for row in plan["matchedAreas"])
        assert not plan["decisionTrace"]["fallbackUsed"]
        if entity["jibun"] in {"650", "651", "296", "295", "30", "27"}:
            assert plan["project"]["scope"] == "integrated"
        if is_haan13:
            assert plan["far"]["conditionalMax"] is None
            assert plan["farEvidence"]["upper"]["scope"] == "representative_parcel"


def test_catalogue_batch_records_parcel_only_evidence_and_missing_boundaries(manifest, monkeypatch):
    from redevelopment_planning import identity
    import redevelopment_planning_batch as batch

    source = manifest["complexes"][0]
    curated = identity(source)
    with_parcel = {**curated, "apartmentId": "catalogue-with-parcel", "jibun": "2"}
    no_parcel = {**curated, "apartmentId": "catalogue-no-parcel", "jibun": "3"}
    missing_identity = {**curated, "apartmentId": "catalogue-no-identity", "jibun": ""}
    local_pnu = "4121010300100020000"
    absent_pnu = "4121010300100030000"
    approved = {**manifest["areas"][0], "id": "unreviewed-gis", "status": "unknown"}
    boundary = {"pnu": local_pnu, "geometry": source["geometry"], "crs": source["crs"], "asOf": DAY.isoformat()}
    monkeypatch.setattr(batch, "candidate_pnus", lambda entities, day: {
        with_parcel["apartmentId"]: local_pnu, no_parcel["apartmentId"]: absent_pnu})
    monkeypatch.setattr(batch, "cadastral_parcels", lambda archives, pnus: {local_pnu: boundary})
    monkeypatch.setattr(batch, "plan_areas", lambda *args: ([approved], [("41", "district_unit_plan")], {}))
    add_upper(manifest)
    snapshot, audit = batch.build([curated, with_parcel, no_parcel, missing_identity], manifest,
                                  cadastre=[], plans=None)

    matched = snapshot["complexPlanningMatches"][with_parcel["apartmentId"]]
    assert matched["status"] == "needs_review"
    assert all(row["boundaryScope"] == "representative_parcel" for row in matched["matches"])
    assert "unreviewed-gis" not in snapshot["planningRules"]
    assert audit[with_parcel["apartmentId"]]["state"] == "plan_overlap_needs_review"
    assert audit[no_parcel["apartmentId"]]["state"] == "parcel_boundary_missing"
    assert audit[missing_identity["apartmentId"]]["state"] == "identity_unresolved"
    assert audit[curated["apartmentId"]]["verifiedRuleIds"] == ["upper"]
    for site in (with_parcel, no_parcel, missing_identity):
        decision = planning.evaluate(site, CURRENT, snapshot, day=DAY)
        plan = planning.apply_to_report({}, decision)["redevelopmentPlanning"]["planning"]
        assert plan["farAssessment"] is None and plan["farReviewStatus"] == "needsReview"
        assert not plan["decisionTrace"]["fallbackUsed"]


def test_notice_index_and_attachment_text_do_not_create_verified_rules(manifest):
    from redevelopment_notice_batch import review

    area = manifest["areas"][0]
    area["name"] = "광명예시지구단위계획구역"
    area["status"] = "unknown"
    subject = manifest["complexes"][0]
    identity = planning.identity(subject)
    cid = subject["apartmentId"]
    snapshot = importer.compile_snapshot(manifest)
    audit = {"complexes": {cid: {"identity": identity, "pnu": "4121010300100010000",
                                "state": "plan_overlap_needs_review", "matches": [area["id"]]}}}
    notice = {"number": "광명시 고시 제2026-12호", "date": "2026-11-20",
              "url": SOURCE, "title": "광명예시 지구단위계획 결정"}
    future = {**notice, "date": "2026-12-31", "url": SOURCE + "?future=1"}
    originals = {SOURCE: [{"text": f"{identity['legalDong']} {identity['jibun']}번지 320%", "sha256": "a"*64}]}
    result = review(snapshot, audit, [notice, future], {}, [], originals)
    row = result["rows"][cid]
    assert row["reason"] == "original_scope_needs_review"
    assert len(row["candidates"]) == 1
    assert row["candidates"][0]["originalCheck"] == "parcel_text_found"
    plan = planning.apply_to_report({}, planning.evaluate(subject, CURRENT, snapshot, day=DAY))["redevelopmentPlanning"]["planning"]
    assert plan["farReviewStatus"] == "needsReview" and plan["farAssessment"] is None
    assert plan["decisionTrace"]["reviewReason"] == "original_scope_needs_review"


def test_reviewed_approval_compares_published_existing_far_and_keeps_scope():
    manifest = importer.read(ROOT / "data/redevelopment_planning/notice_review_20261125.json")
    snapshot = importer.compile_snapshot(manifest)
    model = {"aiReview": {"regulatoryComparison": {"observed": {"floorAreaRatio": 150}}}}
    for subject in manifest["complexes"]:
        decision = planning.evaluate(subject, CURRENT, snapshot, day=dt.date(2026, 11, 25))
        plan = planning.apply_to_report(model, decision)["redevelopmentPlanning"]["planning"]
        assessment = plan["farAssessment"]
        assert assessment and not plan["decisionTrace"]["fallbackUsed"]
        if subject["jibun"] == "27":
            assert plan["far"]["approved"] == 322.6
            assert (assessment["scope"], assessment["currentFar"], assessment["differencePp"]) == ("project_only", 138, 184.6)
            assert assessment["currentFarSource"]["sourceLabel"] == "서울연구원 공개자료"
            assert assessment["stars"] is not None and not assessment["affectsOverallScore"]
            assert plan["decisionTrace"]["assessmentBasis"] == "approved"
        elif subject["jibun"] == "32":
            assert (assessment["basis"], assessment["targetFar"]) == ("upper", 504.54)
        else:
            assert assessment["basis"] == "conditionalMax"
            assert assessment["targetFar"] == (297.5 if subject["jibun"] == "150" else 300)
            assert assessment["stars"] is not None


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
    (330, 280, 195.23, False, "conditionalMax", 4),
    (None, 280, 250, False, "upper", 2),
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
    result = planning.planning_far_assessment(plan, regulatory, {}, {}, key or "upper")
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
    result = planning.planning_far_assessment(plan, comparison, {}, {}, "upper")
    assert result["basis"] == "upper" and result["stars"] == 3
    assert result["peerSummary"] == "비교 단지"
    comparison["ratioEvidence"] = {"buildingCoverageRatio": {"estimated": True}}
    assert planning.planning_far_assessment(plan, comparison, {}, {}, "upper")["stars"] == 3
    plan["status"] = "conflict"
    assert planning.planning_far_assessment(plan, comparison, {}, {}, "upper") is None

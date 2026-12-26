import csv
import datetime as dt
import json

import pytest

import private_ratio_reference as refs
from reconstruction_mixed_screening import _display_reference
from redevelopment_planning import identity as model_identity

DAY = dt.date(2026, 12, 17)
ENTITY = dict(apartmentId="11320100000408", province="서울특별시", district="도봉구",
              legalDong="방학동", jibun="271-1", name="신동아아파트", households=3169)
MODEL = {"status": "identity_unverified"}
FACT = {"status": "unconfirmed", "reason": "identity_unverified"}
ASSESS = {"reasonCode": "building_source_unavailable", "zones": ["제3종일반주거지역"]}


def test_catalogue_references():
    rows = json.loads(refs.FILE.read_text())
    assert len(rows) == len({tuple(r["key"]) for r in rows})
    for row in rows:
        for field in ("far", "coverage"):
            if field not in row:
                continue
            data = row[field]
            if data["kind"] == "planned" and not data.get("privatePlan"):
                assert field == "coverage" and all(map(refs.official_url, data["sourceUrls"]))
            else:
                providers = list(map(refs.provider, data["sourceUrls"]))
                assert providers and all(providers) and len(providers) == len(set(providers))
            assert 0 < data["value"] <= (1800 if field == "far" else 100)


def test_saved_web_far_catalogue_preserves_verified_coverage():
    with refs.WEB_FAR_FILE.open(encoding="utf-8-sig", newline="") as source:
        rows = list(csv.DictReader(source))

    # The first verified collection contained 68 complexes.
    assert len(rows) >= 68
    assert len(rows) == len({refs.identity(row) for row in rows})
    for row in rows:
        item = refs.saved_web_far(row, {"identity": model_identity(row)}, dt.date.today())
        assert item, row
        assert item["value"] == float(row["floorAreaRatio"])
        assert item["sourceUrl"] == row["sourceUrl"]
        assert item["asOf"] == row["checkedAt"]
        assert item["affectsScore"] is False


def test_private_reference_only_preliminary():
    item = refs.reference(ENTITY, MODEL, DAY, "far", FACT)
    assert item["value"] == 201 and len(item["sourceUrls"]) == 3
    fact = dict(FACT, displayEvidence=item)
    assert _display_reference(fact, MODEL, ASSESS, ENTITY, DAY)["displayOnly"]
    for reason in ("register_conflict", "official_sources_disagree"):
        assert not _display_reference(dict(fact, reason=reason), MODEL, ASSESS, ENTITY, DAY)
    assert not _display_reference(fact, MODEL, dict(ASSESS, sharedSite={"name":"공동"}), ENTITY, DAY)


@pytest.mark.parametrize("change", [dict(households=153), dict(jibun="272"), dict(aggregate=True),
                                    dict(name="신동아2단지"),dict(apartmentId="")])
def test_identity(change):
    assert not refs.reference(dict(ENTITY, **change), MODEL, DAY, "far", FACT)


@pytest.mark.parametrize("url", ["https://hogangnono.com.evil/apt/a/0", "https://aptgin.com/",
                                 "https://kbland.kr/se/c/1128?x=1", "http://hogangnono.com/apt/a/0"])
def test_bad_source(url):
    assert not refs.provider(url)


def test_stale():
    assert not refs.reference(ENTITY, MODEL, DAY + dt.timedelta(days=181), "far", FACT)
    assert not refs.reference(ENTITY, {"status":"stale"}, DAY, "far", FACT)


@pytest.mark.parametrize("prior_value", [None, 222.3])
def test_saved_web_far_is_read_without_expiry_and_keeps_exact_scope(tmp_path, monkeypatch, prior_value):
    import current_far_display
    from current_floor_area_ratio import resolve
    from test_report_loading import run_js

    entity = dict(ENTITY, apartmentId="fixture", name="별빛", jibun="777", households=120)
    path = tmp_path / "web_far_references.csv"
    fields = [*refs.IDENTITY_FIELDS, "floorAreaRatio", "sourceUrl", "checkedAt"]
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerow(dict(entity, floorAreaRatio="223.45", sourceUrl="https://kbland.kr/se/c/12345",
                             checkedAt="2025-12-17"))
    monkeypatch.setattr(refs, "WEB_FAR_FILE", path)
    model = dict(MODEL, identity=model_identity(entity), status="stale")
    if prior_value:
        prior = {"value": prior_value, "kind": "reference", "affectsScore": False,
                 "sourceUrl": "https://www.data.go.kr/data/15134735/openapi.do"}
        monkeypatch.setattr(current_far_display, "lookup", lambda *args: prior)
    fact = resolve(entity, model, DAY)
    evidence = fact.get("savedWebEvidence") or fact["displayEvidence"]
    if prior_value:
        assert fact["displayEvidence"] == prior
    assert fact["status"] == "unconfirmed"
    assert evidence["value"] == 223.45 and evidence["scope"] == "saved_web_complex"
    assert not evidence["affectsScore"]
    assert not refs.saved_web_far(dict(entity, households=121), model, DAY)
    assert not refs.saved_web_far(dict(entity, jibun="778"), model, DAY)
    assert not refs.saved_web_far(entity, model, dt.date(2025, 12, 16))
    assert not _display_reference(fact, model, ASSESS, entity, DAY)
    run_js(["zippickCurrentFarDisplay", "zippickReconstructionSourceIsOfficial"],
           "const esc=String; const model=" + json.dumps({**model, "currentFloorAreaRatio": fact}) + ";"
           + 'const r=zippickCurrentFarDisplay(model);'
           + 'assert.match(r.text,/223[.]45% · 참고값/);'
           + 'assert.match(r.source,/kbland[.]kr.*2025-12-17 확인/);')


def test_saved_ratio_survives_parcel_refresh_failure_but_comparison_needs_official_zoning():
    model = {**MODEL, "planningReferenceStatus": "stale"}
    item = refs.reference(ENTITY, model, DAY, "far", FACT)
    assert item["value"] == 201
    assert item["affectsScore"] is False
    assert refs.reference(dict(ENTITY, jibun="999"), model, DAY, "far", FACT) is None
    fact = dict(FACT, displayEvidence=item)
    assert not _display_reference(fact, model, ASSESS, ENTITY, DAY)
    zoning = {"sourceUrl": "https://www.eum.go.kr/parcel", "asOf": DAY.isoformat()}
    assert _display_reference(fact, model, dict(ASSESS, zoningSource=zoning), ENTITY, DAY)["displayOnly"]
    assert not _display_reference(fact, model, dict(ASSESS, zoningSource=dict(zoning, asOf="2025-01-01")), ENTITY, DAY)


def test_planned_coverage_requires_same_plan():
    row = next(r for r in json.loads(refs.FILE.read_text()) if r.get("coverage", {}).get("kind") == "planned")
    entity = dict(zip(("apartmentId","province","district","legalDong","jibun","name","households"),row["key"]))
    assert not refs.reference(entity, MODEL, DAY, "coverage", FACT)
    fact = dict(displayEvidence=dict(kind="planned", value=row["coverage"]["plannedFar"]))
    assert refs.reference(entity, MODEL, DAY, "coverage", fact)["affectsScore"] is False
    fact["displayEvidence"]["value"] += 1
    assert not refs.reference(entity, MODEL, DAY, "coverage", fact)

def test_private_plan_never_scores():
    row = next(r for r in json.loads(refs.FILE.read_text()) if r.get("far", {}).get("privatePlan"))
    entity = dict(zip(("apartmentId","province","district","legalDong","jibun","name","households"),row["key"]))
    far = refs.reference(entity, MODEL, DAY, "far", FACT)
    assert far["kind"] == "planned"
    assert not _display_reference(dict(FACT, displayEvidence=far), MODEL, ASSESS, entity, DAY)
    assert not refs.reference(entity, MODEL, DAY, "coverage", FACT)



def test_doksan_14_matched_ratios():
    entity = dict(apartmentId='11545100003489', province='서울특별시', district='금천구',
                  legalDong='독산동', jibun='1088', name='독산주공14단지', households=840)
    for field, value in [('far', 172), ('coverage', 12)]:
        data = refs.reference(entity, {'status':'partial'}, DAY, field, {'reason':'official_value_missing'})
        assert data['sourceLabel'] == '호갱노노' and data['value'] == value
        assert data['sourceUrl'] == 'https://hogangnono.com/apt/1mh24/0'
        assert data['affectsScore'] is False
        assert not refs.reference(dict(entity, name='주공13단지'), MODEL, DAY, field, FACT)


def test_corroborated_comparison_requires_real_matching_record():
    entity = dict(apartmentId="41410100000000", province="경기도", district="군포시",
                  legalDong="산본동", jibun="1088", name="한양목련", households=1040)
    row = next(r for r in json.loads(refs.FILE.read_text()) if r["key"][5] == "한양목련" and r["key"][3] == "산본동")
    entity["apartmentId"] = row["key"][0]
    fact = dict(FACT, reason="register_conflict")
    item = refs.reference(entity, MODEL, DAY, "far", fact)
    assert item["value"] == 218 and refs.corroborated(item, entity)
    assert _display_reference(dict(fact, displayEvidence=item), MODEL, ASSESS, entity, DAY)["displayOnly"]
    assert not _display_reference(dict(fact, displayEvidence=dict(item, value=219)), MODEL, ASSESS, entity, DAY)
    assert not refs.corroborated(dict(item, sourceUrls=[item["sourceUrl"]]), entity)
    assert not refs.corroborated(item, dict(entity, households=1000))



def test_reviewed_hogang_without_catalogue_id_requires_the_exact_named_lot():
    entity = dict(apartmentId="", province="경기도", district="광명시", legalDong="광명동",
                  jibun="88-14", name="광명센트럴아이파크", households=1957)
    far = refs.reference(entity, MODEL, DAY, "far", FACT)
    coverage = refs.reference(entity, MODEL, DAY, "coverage", FACT)
    assert far["value"] == 268 and coverage["value"] == 14
    assert far["affectsScore"] is coverage["affectsScore"] is False
    assert not refs.reviewed_hogang(far, dict(entity, jibun="88"))
    assert not refs.reference(dict(entity, households=1956), MODEL, DAY, "far", FACT)


def test_reviewed_conflicting_register_far_can_be_displayed_without_rating():
    row = next(r for r in json.loads(refs.FILE.read_text()) if r["key"][5] == "송도자이 더 스타")
    entity = dict(zip(("apartmentId", "province", "district", "legalDong", "jibun", "name", "households"), row["key"]))
    entity["households"] = int(entity["households"])
    fact = dict(FACT, reason="register_conflict")
    item = refs.reference(entity, MODEL, DAY, "far", fact)
    assert item["value"] == 182
    assert not _display_reference(dict(fact, displayEvidence=item), MODEL, ASSESS, entity, DAY)

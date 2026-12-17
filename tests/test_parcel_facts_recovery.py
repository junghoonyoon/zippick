import datetime as dt

import renewal_regulatory_assessment as rules
import renewal_ratio_supplement as ratios
from test_parcel_far_audit import DAY, ENTITY, calculate, reference


def test_archived_register_parcel_is_bound_to_verified_eum_and_identity(monkeypatch):
    entity = {**ENTITY, 'jibun':'24'}
    key = ratios.identity_key(entity)
    ref = {**reference(), 'license':'공공누리 출처표시'}
    link = {'identityKey':list(key), 'name':entity['name'], 'households':0,
            'archiveAcquiredAt':str(DAY), 'reference':ref,
            'register':{'mgmBldrgstPk':'verified', 'sigunguCd':'11560','bjdongCd':'12600',
                        'platGbCd':'0','bun':'0023','ji':'0000'}}
    monkeypatch.setattr(rules, '_register_parcel_links', lambda _: {key:link})
    assert rules._reference(entity, {}, {}, DAY)['kind'] == 'verified_register_parcel_link'
    assert rules._register_parcel_link({**entity,'households':500}, DAY) == {}
    assert rules._register_parcel_link(entity, DAY+dt.timedelta(days=181)) == {}
    ref['pnu']='1156012600100240000'
    assert rules._register_parcel_link(entity, DAY) == {}


def test_suwon_renewal_uses_verified_municipal_apartment_clauses(monkeypatch):
    monkeypatch.setattr(rules.parcel_zone_boundary, 'compare', lambda *args: {'status': 'boundary_missing'})
    entity = {**ENTITY, 'province':'경기도', 'city':'수원시'}
    for zone, expected in [('제2종일반주거지역',250), ('제3종일반주거지역',300)]:
        report, score = calculate(entity,reference(zones=(zone,)))
        assert report['targetFar'] == expected
        assert score['scoreBasis'] == 'municipal_reconstruction_reference'


def test_apartment_exceptions_and_general_ceiling_have_separate_meaning(monkeypatch):
    monkeypatch.setattr(rules.parcel_zone_boundary, 'compare', lambda *args: {'status': 'boundary_missing'})
    incheon, score = calculate({**ENTITY,'province':'인천광역시'}, reference(zones=('준주거지역',)))
    assert incheon['targetFar'] == 300 and '순수 주거용' in str(incheon['rows'])
    pyeongtaek, score = calculate({**ENTITY,'province':'경기도','city':'평택시'}, reference(zones=('준주거지역',)))
    assert pyeongtaek['targetFar'] == 300
    guri, score = calculate({**ENTITY,'province':'경기도','city':'구리시'}, reference(zones=('준주거지역',)))
    assert guri['targetFar'] == 500 and guri['basisKind'] == 'municipal_general_reference'
    assert score is None


def test_mixed_use_approval_is_visible_without_rating_incompatible_scope():
    e = {**ENTITY,'apartmentId':'11710100002363','district':'송파구','legalDong':'잠실동','jibun':'27'}
    review, score = calculate(e,reference('1171010100100270000', ('제3종일반주거지역','준주거지역')))
    assert review['targetFar'] == 322.6
    assert review['basisKind'] == 'approved_multiple_uses'
    assert '273,186.20' in str(review['rows'])
    assert score is None


def test_mixed_zone_review_requires_all_verified_registered_parcels(monkeypatch):
    e = {**ENTITY, 'apartmentId': '11320100000447', 'district': '도봉구', 'legalDong': '도봉동', 'jibun': '87'}
    ref = reference('1132010800100870000', ('준공업지역', '자연녹지지역'))
    review, score = calculate(e, ref)
    assert review['targetFar'] == 343.49 and review['basisKind'] == 'verified_mixed_zone_plan'
    assert len(review['sources']) == 5
    assert '28,616.50' in review['rows'][0]['text']
    assert score is None and 'differencePp' not in review

    import copy
    record = copy.deepcopy(rules._mixed_zone_notices(rules.stamp(rules.MIXED_ZONE_NOTICES_PATH))[e['apartmentId']])
    monkeypatch.setattr(rules, '_mixed_zone_notices', lambda _: {e['apartmentId']: record})
    record['siteProof']['parcels'].pop()
    fallback, score = calculate(e, ref)
    assert fallback['basisKind'] == 'parcel_zoning_review'
    assert score is None and 'targetFar' not in fallback


def test_verified_mixed_zone_review_defers_to_a_confirmed_same_area_approval():
    e = {**ENTITY, 'apartmentId': '11320100000447', 'district': '도봉구', 'legalDong': '도봉동', 'jibun': '87'}
    ref = reference('1132010800100870000', ('준공업지역', '자연녹지지역'))
    model = {'basis': {'kind': 'approved_plan', 'siteScopeVerified': True, 'floorAreaRatio': 340,
                       'landAreaSqm': 10000, 'checkedAt': str(DAY), 'sourceUrl': 'https://www.seoul.go.kr/test'}}
    review, score = calculate(e, ref, model=model)
    assert review['targetFar'] == 340 and score['scoreBasis'] == 'approved_plan'



def test_renumbered_catalogue_site_uses_the_verified_current_parcels(monkeypatch):
    from reconstruction_statutory import apply

    day = dt.date(2026, 12, 17)
    entity = dict(name="메이플자이", apartmentId="", province="서울특별시", district="서초구",
                  legalDong="잠원동", jibun="60-3", households=3307)
    identity = {key: entity[key] for key in rules.IDENTITY_KEYS}
    regulatory = {"catalogueSubject": entity, "parcel": {"pnu": "1165010600101670000",
                                                         "zones": ["제3종일반주거지역"]}}
    model = {"status": "identity_unverified", "apartmentId": "", "identity": identity,
             "aiReview": {"regulatoryComparison": regulatory}}
    assessment = apply(model, entity, day=day)["statutoryAssessment"]
    source = assessment["zoningSource"]
    assert source["pnu"] == "1165010600101670000"
    assert source["zones"] == ["제3종일반주거지역"]
    assert source["scope"] == "whole_site" and len(source["parcelSourceUrls"]) == 2
    assert assessment["targetFar"] == 300 and assessment["stars"] is None
    review = assessment["preliminaryReview"]
    assert review["preliminary"] and review["current"]["value"] == 299.99
    assert review["verdict"]["referencePoints"] == 1

    assert rules.planning_zoning_evidence({**entity, "households": 100}, model, day) is None
    assert rules.planning_zoning_evidence({**entity, "sectionIdentity": "2단지"}, model, day) is None
    mismatch = {**model, "identity": {**identity, "jibun": "61"}}
    assert rules.planning_zoning_evidence(entity, mismatch, day) is None

    records = rules._register_parcel_links(rules.stamp(rules.REGISTER_PARCEL_LINKS_PATH))
    key = ratios.identity_key(entity)
    monkeypatch.setattr(rules, "_register_parcel_links", lambda _: {key: {**records[key], "attachedParcels": []}})
    without_attachment = apply(model, entity, day=day)["statutoryAssessment"]
    assert without_attachment["zoningSource"]["scope"] == "representative_parcel"
    assert without_attachment["preliminaryReview"]["kind"] == "threshold"
    assert without_attachment["preliminaryReview"]["current"] is None



def test_catalogue_zoning_uses_exact_parcel_snapshot_without_promoting_the_scope():
    from reconstruction_statutory import apply

    day = dt.date(2026, 12, 17)
    entity = dict(name="디에이치 방배", apartmentId="", province="서울특별시", district="서초구",
                  legalDong="방배동", jibun="946-8", households=3064, status="분양권")
    identity = {key: entity[key] for key in rules.IDENTITY_KEYS}
    regulatory = {"catalogueSubject": entity, "parcel": {"pnu": "1165010100109460008",
                                                         "zones": ["제2종일반주거지역"]}}
    model = {"status": "identity_unverified", "apartmentId": "", "identity": identity,
             "aiReview": {"regulatoryComparison": regulatory}}
    result = apply(model, entity, day=day)["statutoryAssessment"]
    assert result["zoning"] == "제2종일반주거지역"
    assert result["scope"] == "representative_parcel"
    assert result["targetFar"] == 250
    assert result["preliminaryReview"]["kind"] == "threshold"
    assert result["preliminaryReview"]["current"] is None and result["stars"] is None

    assert not rules.planning_zoning_evidence({**entity, "name": "인근 단지"}, model, day)
    assert not rules.planning_zoning_evidence({**entity, "aggregate": True}, model, day)
    assert not rules.planning_zoning_evidence(entity, model, day + dt.timedelta(days=181))

    # The "2" in this supply catalogue row is the project block number.
    unreviewed_block = {**entity, "name": "힐스테이트 더웨이브시티", "province": "경기도",
                        "district": "시흥시", "legalDong": "정왕동", "jibun": "2"}
    assert not rules._parcel_snapshot(unreviewed_block, [], day)

def test_recent_planning_reference_keeps_reviewed_representative_scope():
    day = dt.date(2026, 12, 17)
    entity = dict(name="길성그랑프리텔", apartmentId="11500100050579", province="서울특별시", district="강서구",
                  legalDong="내발산동", jibun="730", cortarNo="1150010600", households=194)
    pnu = "1150010600107300000"
    source = {"pnu": pnu, "sourceUrl": f"https://www.eum.go.kr/web/ar/lu/luLandDet.jsp?pnu={pnu}",
              "checkedAt": day.isoformat(), "zoneNames": ["제2종일반주거지역"], "parcelAreaSqm": 3418.7}
    reference = rules._reference(entity, {"planningReference": source}, {}, day)
    assert reference["kind"] == "reviewed_representative_parcel"
    assert reference["parcelAreaSqm"] == source["parcelAreaSqm"]

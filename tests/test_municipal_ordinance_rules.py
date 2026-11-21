import datetime as dt
import apartment_reconstruction as r


def test_city_specific_apartment_rules_preserve_actual_differences():
    for city,district,far in [('부천시','부천원미구',280),('고양시','고양일산서구',250),('수원시','수원영통구',230),('김포시','김포시',250),('이천시','이천시',300)]:
        rules=r.ordinance_rules({'province':'경기도','city':city,'district':district})
        assert rules['zones']['제3종일반주거지역']['floorAreaRatio']==far
        assert rules['sourceUrl'].startswith('https://www.law.go.kr/')
        assert dt.date.fromisoformat(rules['checkedAt'])==dt.date(2026,11,18)
    assert r.ordinance_rules({'province':'경기도','city':'이천시','district':'이천시'})['zones']['제3종일반주거지역']['buildingCoverageRatio']==50


def test_other_city_province_and_unverified_apartment_exception_stay_unknown():
    for e in ({'province':'경기도','city':'부천시','district':'고양일산동구'},
              {'province':'경기도','city':'지원밖시','district':'지원밖시'},
              {'province':'다른도','city':'부천시','district':'부천시'}):
        assert not r.ordinance_rules(e)


def test_incheon_is_not_replaced_by_seoul_limits():
    rules=r.ordinance_rules({'province':'인천광역시','city':'인천시','district':'부평구'})
    assert rules['zones']['제3종일반주거지역']['floorAreaRatio']==300
    assert '2140009' in rules['sourceUrl']


def test_public_parcel_receives_only_its_city_reference(tmp_path,monkeypatch):
    import json,shared_data
    monkeypatch.setattr(shared_data,'cache_path',lambda n:tmp_path/n)
    (tmp_path/r.ORDINANCE_CHECK_FILE).write_text(json.dumps({'records':{}}))
    e={'apartmentId':'unit','province':'경기도','city':'고양시','district':'고양덕양구','legalDong':'성사동','jibun':'1','cortarNo':'4128110100'}
    ref={'scope':'representative_parcel','zoneCoverageVerified':False,'license':'공공누리 출처표시','pnu':r.parcel_pnu(e),'sourceUrl':'https://www.eum.go.kr/web/ar/lu/luLandDet.jsp?pnu='+r.parcel_pnu(e),'checkedAt':'2026-11-18','parcelAreaSqm':10000,'zoneNames':['제3종일반주거지역'],'districtPlans':[]}
    context={'identity':dict(e),'parcelReference':ref}
    result=r._parcel_reference(e,context,dt.date(2026,11,18))
    assert result['floorAreaRatio']==250 and result['zoneCoverageVerified'] is False
    assert result['ordinanceSourceUrl']==r.ordinance_rules(e)['sourceUrl']
    ref['zoneNames'].append('제2종일반주거지역')
    assert 'floorAreaRatio' not in r._parcel_reference(e,context,dt.date(2026,11,18))

import copy
import datetime as dt
import json
from pathlib import Path

import pytest
import apartment_development as development
import development_news_audit as audit
import news_catalysts as news


@pytest.mark.parametrize('title,expected',[
 ('창동 주공19단지, 재건축 추진위원회 승인',['추진위원회승인']),
 ('가락현대6차 사업시행계획인가',['사업시행인가']),
 ('개포6·7단지 관리처분인가 접수',[]),
 ('철산12단지 조합설립인가 신청',[]),
 ('상계6단지 정비구역 지정 공람',[]),
 ('도봉구 주공4·19단지 정비구역 지정 전 재건축추진위 승인',['추진위원회승인']),
 ('정비구역 지정 목표',[]),
])
def test_claims_separate_actual_report_from_application_or_future_goal(title,expected):
    assert audit.approval_claims(title)==expected


def test_reviewed_news_never_moves_to_same_name_neighbour_or_wrong_phase():
    review=next(r for r in audit.reviews().values() if '공덕 현대' in r['title'])
    subject=review['subjects'][0]
    article={'scope':'complex','url':review['articleUrl'],'title':review['title']}
    assert audit.own_news_allowed(subject,article)
    assert not audit.own_news_allowed({**subject,'apartmentId':'11440100000687','jibun':'188-108'},article)
    assert not audit.own_news_allowed({**subject,'jibun':'188-108'},article)
    assert audit.own_news_allowed(subject,{**article,'scope':'area'})
    phase=next(r for r in audit.reviews().values() if '방학' in r['title'])
    assert not audit.own_news_allowed({'apartmentId':'11320100050291','legalDong':'방학동','jibun':'531'},
                                    {'scope':'complex','url':phase['articleUrl']})


def test_news_cache_identity_includes_number_and_parcel():
    e={'name':'신동아아파트','region':'도봉구','legalDong':'방학동','approvedAt':'1992-09-26'}
    left={**e,'apartmentId':'one','jibun':'530'}
    assert news._cache_key(left)!=news._cache_key({**left,'apartmentId':'two','jibun':'531'})
    assert news._cache_key(left)==news._cache_key(copy.deepcopy(left))


def test_cached_bundle_revalidates_reviewed_wrong_subject_before_return(monkeypatch):
    review=next(r for r in audit.reviews().values() if '공덕 현대' in r['title'])
    row={'scope':'complex','title':review['title'],'url':review['articleUrl']}
    wrong={'apartmentId':'11440100000687','name':'현대아파트','region':'마포구',
           'legalDong':'공덕동','jibun':'188-108','buildingAge':38}
    cached={'catalyst':row,'news':[row,{**row,'scope':'area'}]}
    assert news._validated_news_bundle(wrong,cached)=={'catalyst':None,'news':[{**row,'scope':'area'}]}


def test_full_audit_records_unreviewed_and_broken_files_without_inventing_stages(tmp_path,monkeypatch):
    e={'apartmentId':'one','name':'검증1단지','province':'서울특별시','district':'도봉구','legalDong':'창동','jibun':'10'}
    article={'url':'https://example.com/approval','title':'검증1단지 추진위원회 승인'}
    (tmp_path/'news.json').write_text(json.dumps({'news':[article]}))
    (tmp_path/'broken.json').write_text('{')
    monkeypatch.setattr(audit,'reviews',lambda:{})
    monkeypatch.setattr(development,'index',lambda:{})
    monkeypatch.setattr(development,'for_apartment',lambda *a,**k:{'status':'not_found'})
    result=audit.audit([e],tmp_path,day=dt.date(2026,11,16))
    assert result['counts']['apartments']==1
    assert result['counts']['invalidFiles']==1
    assert result['findings'][0]['reason']=='approval_report_not_reviewed'
    assert result['apartments'][0]['officialStatus']=='not_found'
    monkeypatch.setattr(audit,'reviews',lambda:{audit.url_key(article['url']):{
        'status':'bound_to_subjects','subjects':[e]}})
    assert audit.audit([e],tmp_path)['findings'][0]['reason']=='reported_approval_official_stage_missing'


def test_actual_seven_recovered_or_updated_complexes_share_official_stages():
    entities=json.loads((Path(__file__).parent/'fixtures/approval_news_gaps_20261116.json').read_text())
    expected={'11710100002270':3.5,'11680100001455':4,'11680100256608':4,
              '41210100007499':3,'11350100002585':1,'11350100002586':1.5,'11350100002589':1.5}
    for entity in entities:
        own=development.for_apartment(entity,day=dt.date(2026,11,16))
        assert own['status']=='confirmed',entity['name']
        assert own['rating']['points']==expected[entity['apartmentId']],entity['name']
        assert own['rating']['sourceUrl'].startswith('https://')
        assert all(p['matchedSubjectApartmentId']==entity['apartmentId'] for p in own['projects'])

"""Audit collected approval reports without turning press headlines into approvals."""
from collections import Counter
import datetime as dt
from functools import lru_cache
import json
from pathlib import Path
import re
from urllib.parse import urlsplit, parse_qsl, urlencode

import apartment_development as development
import config

REVIEWS_PATH=config.ROOT/'data/apartment_development_news_reviews.json'
IDENTITY_FIELDS=('apartmentId','province','district','legalDong','jibun')
APPROVALS=(
 ('관리처분인가',r'관리처분(?:계획)?인가'),
 ('사업시행인가',r'사업시행(?:계획)?인가|사업계획승인'),
 ('조합설립인가',r'조합설립(?:인가|승인)'),
 ('추진위원회승인',r'추진(?:위원회|위)(?:구성)?승인'),
 ('정비구역지정',r'정비구역(?:재)?지정'),
 ('안전진단통과',r'(?:정밀)?(?:안전진단|재건축진단)(?:최종)?통과'),
 ('리모델링허가',r'리모델링허가'),
)


def url_key(value):
    parts=urlsplit(str(value or ''))
    query=[(k,v) for k,v in parse_qsl(parts.query) if not k.startswith('utm_') and k not in ('ref','OutUrl')]
    return parts.netloc.lower()+parts.path+('?' + urlencode(sorted(query)) if query else '')


def approval_claims(title):
    text=re.sub(r'\s+','',str(title or ''))
    claims=[]
    for stage,pattern in APPROVALS:
        for match in re.finditer(pattern,text):
            tail=text[match.end():]
            if re.match(r'(?:신청|접수|추진|예정|목표|준비|요청|앞두|임박|기대|공람|재공람|을위한|를위한|전(?:에|재건축|재개발))',tail):
                continue
            claims.append(stage)
    return list(dict.fromkeys(claims))


@lru_cache(maxsize=2)
def _reviews(path,stamp):
    return {url_key(r['articleUrl']):r for r in json.loads(Path(path).read_text())['reviews']}


def reviews():
    return _reviews(str(REVIEWS_PATH),REVIEWS_PATH.stat().st_mtime_ns) if REVIEWS_PATH.exists() else {}


def same_subject(apartment,bound):
    if apartment.get('apartmentId'):
        return all(str(apartment.get(k) or '')==str(bound.get(k) or '') for k in IDENTITY_FIELDS
                   if k=='apartmentId' or apartment.get(k))
    # A common name without a parcel cannot distinguish two complexes in one dong.
    return bool(apartment.get('jibun') and apartment.get('legalDong')
                and str(apartment['jibun'])==str(bound.get('jibun'))
                and apartment['legalDong']==bound.get('legalDong')
                and str(apartment.get('district') or apartment.get('region') or '').endswith(str(bound.get('district') or '')))


def own_news_allowed(apartment,article):
    """Reviewed article bindings only restrict subject links; never assign stages."""
    if not article or article.get('scope')=='area':
        return True
    checked=reviews().get(url_key(article.get('url')))
    if not checked:
        return True
    return checked['status']=='bound_to_subjects' and any(same_subject(apartment,e) for e in checked['subjects'])


def collect_articles(directory):
    files=list(Path(directory).glob('*.json'));articles={};errors=[]
    for path in files:
        try:
            body=json.loads(path.read_text())
            if not isinstance(body,dict) or not isinstance(body.get('news',[]),list):
                raise ValueError('invalid_news_cache')
            for row in [body.get('catalyst'),*(body.get('news') or [])]:
                if row is None:continue
                if not isinstance(row,dict) or not str(row.get('title') or '').strip():
                    raise ValueError('invalid_news_record')
                parts=urlsplit(str(row.get('url') or ''))
                if parts.scheme not in ('http','https') or not parts.netloc:
                    raise ValueError('invalid_news_url')
                key=url_key(row['url'])
                value={k:row.get(k) for k in ('url','title','publishedAt','scope','eventLabel')}
                # Title variations in old display caches share one article URL.
                articles.setdefault(key,value)
        except (ValueError,OSError,AttributeError,TypeError):
            errors.append({'file':path.name,'code':'invalid_news_cache'})
    return files,articles,errors


def audit(entities,directory,*,day=None):
    day=day or dt.date.today();files,articles,errors=collect_articles(directory)
    checked=reviews();registry=development.index();by_id={e['apartmentId']:e for e in entities}
    official={aid:development.for_apartment(e,day=day,registry=registry) for aid,e in by_id.items()}
    claims=[];missing=[];bindings=Counter();decisions=Counter()
    for key,article in articles.items():
        stages=approval_claims(article['title'])
        if not stages:continue
        review=checked.get(key)
        row={**article,'claimedStages':stages,'reviewStatus':review.get('status') if review else 'not_reviewed'}
        if not review:
            missing.append({**row,'reason':'approval_report_not_reviewed'})
        elif review['status']=='bound_to_subjects':
            row['subjects']=review['subjects']
            for bound in review['subjects']:
                entity=by_id.get(bound['apartmentId']);own=official.get(bound['apartmentId'])
                if not entity or not all(str(entity.get(k) or '')==str(bound.get(k) or '') for k in IDENTITY_FIELDS):
                    missing.append({**row,'reason':'reviewed_identity_changed','subject':bound})
                elif own['status']!='confirmed' or not own.get('rating',{}).get('sourceStage'):
                    missing.append({**row,'reason':'reported_approval_official_stage_missing','subject':bound})
                else:bindings[bound['apartmentId']]+=1
        elif review['status'] not in ('area_project','not_an_approval') or not review.get('reason'):
            missing.append({**row,'reason':'invalid_review'})
        decisions[row['reviewStatus']]+=1;claims.append(row)
    rows=[]
    for aid,e in by_id.items():
        own=official[aid]
        status='official_project' if own['status']=='confirmed' else 'approval_news_gap' if any(
            r.get('subject',{}).get('apartmentId')==aid for r in missing) else 'no_subject_approval_in_collected_news'
        rows.append({'apartmentId':aid,**{k:e.get(k) for k in ('name','province','district','legalDong','jibun')},
            'status':status,'reviewedApprovalArticles':bindings[aid],'officialStatus':own['status'],
            'officialStage':own.get('rating',{}).get('sourceStage'),'officialPoints':own.get('rating',{}).get('points')})
    return {'checkedAt':day.isoformat(),'scope':'검색 단지 전체와 저장된 공개 뉴스 전체를 대조했어요. 미수집 뉴스나 인터넷 전체에 승인 소식이 없다는 뜻은 아니에요.',
        'counts':{'apartments':len(rows),'newsCacheFiles':len(files),'uniqueCollectedArticles':len(articles),
            'approvalArticles':len(claims),'reviewStatuses':dict(decisions),'boundApartments':len(bindings),
            'missingReviewsOrStages':len(missing),'invalidFiles':len(errors),
            'apartmentStatuses':dict(Counter(r['status'] for r in rows))},
        'errors':errors,'findings':missing,'approvalArticles':claims,'apartments':rows}

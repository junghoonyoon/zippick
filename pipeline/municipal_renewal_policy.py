"""Jurisdiction-specific ordinance and officially published planning references.

A regional planning reference is never an approved apartment project or an
entitlement. Unknown applicability does not become a zero score or a national
maximum chosen for every city.
"""
import datetime as dt
import json
import math
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import shared_data

PLAN_FILE='municipal_reconstruction_plans.json'
VERSION='municipal-renewal-policy-v1'
MAX_AGE_DAYS=180


def key(entity):
    province=entity.get('province') or ''
    return province+'|'+str(entity.get('city') or '') if province=='경기도' else province


def fresh(value,day):
    try:return 0 <= (day-dt.date.fromisoformat(str(value or '')[:10])).days<=MAX_AGE_DAYS
    except ValueError:return False


def number(value):
    return value if isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value) and value>0 else None


def district_plan_name(raw):
    text = str(raw or '')
    depth = 0
    parts = []
    for index, character in enumerate(text):
        if character == '(':
            if depth == 0:
                start = index + 1
            depth += 1
        elif character == ')' and depth:
            depth -= 1
            if depth == 0:
                part = text[start:index].strip()
                if part and not re.fullmatch(r'\d{4}-\d{1,2}-\d{1,2}', part):
                    parts.append(part)
    return parts[0] if len(parts) == 1 and depth == 0 else text


def official(url):
    p=urlsplit(str(url or ''));return p.scheme=='https' and (p.hostname or '').endswith('.go.kr')


def verification(entity,rules,checks,day):
    """A city's current-version check must never be applied to another city."""
    check=checks.get(key(entity)) or {}
    if not check:
        return {'status':'reviewed' if fresh(rules.get('checkedAt'),day) and official(rules.get('sourceUrl')) else 'stale',
                'checkedAt':rules.get('checkedAt'),'effectiveAt':rules.get('effectiveAt')}
    expected=rules.get('verificationUrl') or ('https://www.law.go.kr/ordinInfoP.do?ordinId=2000719' if entity.get('province')=='서울특별시' else rules.get('sourceUrl'))
    valid=(check.get('status')=='verified' and not check.get('lastError') and fresh(check.get('checkedAt'),day)
           and check.get('effectiveAt')==rules.get('effectiveAt') and check.get('sourceUrl')==expected)
    return {'status':'reviewed' if valid else 'connection_error' if check.get('lastError') else
            'changed' if check.get('effectiveAt')!=rules.get('effectiveAt') or check.get('status')=='changed' else 'stale',
            'checkedAt':check.get('checkedAt'),'effectiveAt':check.get('effectiveAt'),'sourceUrl':expected}


def stamp(path):
    try:s=path.stat();return s.st_mtime_ns,s.st_size
    except OSError:return None


def revision():return VERSION,stamp(Path(__file__)),stamp(shared_data.cache_path(PLAN_FILE))


@lru_cache(maxsize=4)
def _plans(path,version):
    if version is None:return {}
    data=json.loads(Path(path).read_text())
    if not isinstance(data,dict) or not isinstance(data.get('records'),dict):raise ValueError('invalid regional planning source')
    return data['records']


def regional_plan(entity,reference,day,*,building=None):
    """Match a named official district plan; never use a city-wide average FAR."""
    name=reference.get('districtPlanName')
    if not name:return {'status':'not_matched'}
    if building is not None and '아파트' not in str(building.get('buildingUse') or ''):
        return {'status':'building_use_unverified'}
    path=shared_data.cache_path(PLAN_FILE)
    try:records=_plans(str(path),stamp(path))
    except (OSError,ValueError,TypeError):return {'status':'connection_error'}
    matches=[]
    for id,row in records.items():
        if (row.get('province')!=entity.get('province') or row.get('city')!=entity.get('city')
                or name not in (row.get('districtPlanNames') or [])):continue
        if (row.get('status')!='approved_master_plan' or row.get('lastError') or not fresh(row.get('checkedAt'),day)
                or not official(row.get('sourceUrl')) or row.get('targetScope') not in ('apartment_reference','zone_apartment_reference')
                or not (row.get('approvalDate') or row.get('approvalConfirmedAt'))
                or str(row.get('approvalDate') or row['approvalConfirmedAt'])>day.isoformat()):continue
        # Commercial/mixed residential uses and proposed zones cannot borrow a
        # town's ordinary apartment target. Identity and building facts stay separate.
        targets=row.get('apartmentFarByZone') or {}
        zone=reference.get('zoneName')
        target=number(targets.get(zone))
        if not target or target>2000:continue
        matches.append({'id':id,'status':'reference','name':row.get('name'),'target':target,
            'sourceUrl':row['sourceUrl'],'checkedAt':row['checkedAt'],'approvalDate':row.get('approvalDate'),
            'approvalConfirmedAt':row.get('approvalConfirmedAt'),
            'districtPlanName':name,'targetScope':row['targetScope'],'siteScopeVerified':False,
            'requirements':list(row.get('requirements') or []),'noticeNumber':row.get('noticeNumber'),
            'scopeNote':'같은 지구단위계획에 해당하는 아파트의 기본계획 참고값이에요. 개별 특별정비계획 승인 용적률은 아니에요.'})
    if len(matches)>1:return {'status':'conflict','reason':'같은 구역에 서로 다른 계획이 연결돼 기준을 고르지 않았어요.'}
    return matches[0] if matches else {'status':'not_matched'}


def project_capacity(model,identity,*,day=None):
    """A published project ratio is a site target only with the same whole area."""
    day=day or dt.date.today();plan=model.get('projectPlan') or {};facts=model.get('profile') or {}
    target=number(plan.get('plannedFloorAreaRatio'));area=number(plan.get('projectAreaSqm'))
    site=number(facts.get('landAreaSqm'))
    if (plan.get('status')!='ready' or '재건축' not in str(plan.get('projectType') or '')
            or facts.get('scope')!='whole_registered_site' or not fresh(plan.get('checkedAt'),day)
            or str(plan.get('apartmentId'))!=str(identity.get('apartmentId'))
            or plan.get('identityMatch')!='district_dong_parcel_and_name'
            or not official(plan.get('sourceUrl')) or not target or target>2000 or not area or not site
            or abs(area-site)>.01):return None
    return {'target':target,'kind':'verified_project_plan','basisLabel':'같은 사업구역의 공식 정비계획',
            'sourceUrl':plan['sourceUrl'],'requirements':['공식 정비계획의 공공기여·건축 조건 준수'],
            'siteScopeVerified':True}

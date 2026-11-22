"""Import verified municipal project panels by their actual project-site address."""
import argparse
import datetime as dt
import hashlib
import json
from pathlib import Path
import re

import apartment_development as development
import apartment_identity as identity
import persistent_json_store as store
import real_estate_search as search

SOURCE_ID='yongin-remodeling-sites'


def stage(event):
    if re.search(r'접수|신청|예정',event):
        return '사업계획승인 접수' if '사업계획승인' in event else event
    for word,label in [('이주','이주'),('착공','착공'),('사업계획승인','사업계획승인(리모델링 허가)'),
                       ('공동','건축심의'),('건축','건축심의'),('도시계획','도시계획심의'),('조합','조합설립인가')]:
        if word in event:
            return label
    return event


def merge(panels, entities, body):
    if len(panels)!=13:
        raise ValueError('partial municipal project list')
    records=[];unresolved=[]
    for panel in panels:
        text=panel['text']
        location=re.search(r'위치\s*[:：]\s*(\S+구)\s+(\S+동)\s*(\d+(?:-\d+)?)번지',text)
        approved=re.search(r'기존\s*사용검사일\s*[:：]\s*(\d{4})[.\s]+(\d{1,2})[.\s]+(\d{1,2})',text)
        households=re.search(r'세\s*대\s*수\s+([\d,]+)세대',text)
        if not location or not approved or not households:
            raise ValueError(('missing independent site identity',panel['name']))
        district='용인'+location[1];dong,lot=location[2],location[3]
        count=int(households[1].replace(',',''))
        approved_at=dt.date(*(int(v) for v in approved.groups())).isoformat()
        found=[e for e in entities if e.get('province')=='경기도' and e.get('district')==district
               and e.get('legalDong')==dong and identity.entity_parcel(e)==lot]
        found=[e for e in found if e.get('households')==count] or (
            found if len(found)>1 and sum(e.get('households') or 0 for e in found)==count else [])
        # A joint project must explicitly name its members in the second
        # official inventory. Summing unrelated co-located ids is not enough.
        if len(found)>1:
            joint=[r for r in body['projects'] if r.get('sourceId')=='gg-remodeling-202609'
                   and (r.get('inventoryFacts') or {}).get('households')==count
                   and any(k in development.compact(r['name']) for k in development.name_keys(panel['name'],location[1].removesuffix('구')))]
            if not joint or not all(any(development.compact(e['name']).replace('아파트','') in development.compact(r['name']) for r in joint) for e in found):
                found=[]
        history=[]
        for match in re.finditer(r"[’‘'](\d{2})[.\s]+(\d{1,2})[.\s]+(\d{1,2})[.\s]+([^\n]+)",text.split('추진경위',1)[1].split('추진단계',1)[0]):
            date=dt.date(2000+int(match[1]),int(match[2]),int(match[3])).isoformat()
            if date>dt.date.today().isoformat():
                raise ValueError('future milestone')
            history.append({'date':date,'event':match[4].strip(),'stageLabel':stage(match[4])})
        if not history:
            raise ValueError('missing stage history')
        last=history[-1]
        records.append({'id':SOURCE_ID+':'+hashlib.sha256(panel['name'].encode()).hexdigest()[:16],
            'name':panel['name']+' 리모델링주택조합','province':'경기도','district':district,
            'address':'경기도 '+location[0].split(':',1)[-1].strip(),'legalDong':dong,'jibun':lot,
            'projectTypeLabel':'리모델링','stageLabel':last['stageLabel'],
            'stageEventLabel':last['event'],'stageEventDate':last['date'],'stageHistory':history,
            'sourceId':SOURCE_ID,'sourceUrl':panel['sourceUrl'],'sourceDate':None,
            'checkedAt':dt.date.today().isoformat(),'sourcePriority':110,'sourceScope':'exact_project_site',
            'siteIdentityProof':{'method':'official_address_and_household_scope','households':count,'sourceApprovedAt':approved_at},
            'sourceIdentityDifferences':[{'apartmentId':e['apartmentId'],'field':'approvedAt',
                'sourceValue':approved_at,'catalogueValue':e.get('approvedAt')} for e in found if e.get('approvedAt')!=approved_at],
            'matchedIdentities':[{k:e.get(k) for k in ('apartmentId','name','province','district','legalDong','jibun','households','approvedAt')} for e in found]})
        if not found:
            unresolved.append({'name':panel['name'],'dong':dong,'jibun':lot,'households':count,'approvedAt':approved_at})
    result={**body,'projects':[r for r in body['projects'] if r.get('sourceId')!=SOURCE_ID]+records}
    source={'sourceId':SOURCE_ID,'sourceUrl':panels[0]['sourceUrl'],'checkedAt':dt.date.today().isoformat(),
            'total':13,'matched':13-len(unresolved),'unresolved':len(unresolved)}
    result['sources']=[r for r in body.get('sources',[]) if r.get('sourceId')!=SOURCE_ID]+[source]
    return result,{'target':13,'matched':13-len(unresolved),'unresolved':unresolved,'failed':0,'unprocessed':0}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('panels',type=Path)
    parser.add_argument('--output',type=Path,default=development.NOTICES_PATH)
    parser.add_argument('--report',type=Path,required=True)
    args=parser.parse_args()
    body=json.loads(args.output.read_text())
    result,report=merge(json.loads(args.panels.read_text()),search._search_entities(),body)
    store.write_json_atomically(args.output,result)
    store.write_json_atomically(args.report,report)
    print(json.dumps(report,ensure_ascii=False))

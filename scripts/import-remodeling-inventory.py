"""Merge a verified official PDF extract without replacing other project sources.

The inventory has no parcel addresses. Link only an unambiguous city, name,
household count and approval year; record that derivation instead of inventing
an official parcel. Unresolved source rows remain available for follow-up.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re

import apartment_development as development
import real_estate_search as search
import persistent_json_store as store

SOURCE_ID='gg-remodeling-202609'


def candidates(row, entities):
    result=[]
    digits=set(re.findall(r'\d+',row['name']))
    for entity in entities:
        if entity.get('province')!='경기도' or not (entity.get('district') or '').startswith(row['city'].removesuffix('시')):
            continue
        if entity.get('households')!=row['households'] or str(entity.get('approvedAt') or '')[:4]!=str(row['buildYear']):
            continue
        keys=development.name_keys(row['name'],entity.get('legalDong'))
        other=development.entity_keys(entity)
        def comparable(key):
            return re.sub(r'아차트|마을|주공|단지|아파트|\d+|차','',key)
        named=keys & other or any(len(a)>=3 and len(b)>=3 and (a in b or b in a)
            and set(re.findall(r'\d+',a))==set(re.findall(r'\d+',b))==digits for a in keys for b in other) or any(len(comparable(a))>=2 and len(comparable(b))>=2
            and (comparable(a) in comparable(b) or comparable(b) in comparable(a))
            and set(re.findall(r'\d+',a))==set(re.findall(r'\d+',b))==digits for a in keys for b in other)
        if named and entity.get('legalDong') and entity.get('jibun'):
            result.append(entity)
    return result


def merge(extract, entities, body):
    if (len(extract['records'])!=50 or sum(r['households'] for r in extract['records'])!=50941
            or extract['sourceDate']!='2026-09-30'):
        raise ValueError('unverified official extract')
    projects=[];unresolved=[]
    for row in extract['records']:
        found=candidates(row,entities)
        # Two distinct parcels are never the same complex. Source names and
        # matched catalogue ids remain separate in the resulting record.
        places={(e['district'],e['legalDong'],e['jibun']) for e in found}
        if len(places)>1:
            found=[]
        matches=[{k:e.get(k) for k in ('apartmentId','name','province','district','legalDong','jibun','households','approvedAt')} for e in found]
        id=hashlib.sha256((row['city']+'|'+row['name']).encode()).hexdigest()[:16]
        projects.append({'id':SOURCE_ID+':'+id,'name':row['name'],'province':'경기도','district':row['city'],
            'districtAliases':sorted({e['district'] for e in matches}),
            'projectTypeLabel':'리모델링','stageLabel':row['stageLabel'],'stageHistory':row['stageHistory'],
            'sourceId':SOURCE_ID,'sourceUrl':extract['sourceUrl'],'attachmentUrl':extract['attachmentUrl'],
            'sourceDate':extract['sourceDate'],'publishedAt':extract['publishedAt'],
            'checkedAt':extract['checkedAt'],'sourcePriority':95,'sourcePage':row['sourcePage'],
            'inventoryFacts':{'households':row['households'],'buildYear':row['buildYear']},
            'matchedIdentities':matches,'identityResolution':{'status':'matched' if matches else 'unresolved',
                'method':'unique_city_name_households_approval_year','candidateCount':len(matches)},
            'addressBasis':'원본 표에는 지번이 없어요. 지역·이름·세대수·준공연도가 같은 단지 고유값으로 연결해요.'})
        if not matches:
            unresolved.append({'name':row['name'],'city':row['city'],'reason':'no_unique_identity_with_matching_households_and_year'})
    result={**body,'projects':[r for r in body['projects'] if r.get('sourceId')!=SOURCE_ID]+projects}
    source={k:extract[k] for k in ('sourceUrl','attachmentUrl','sourceDate','publishedAt','checkedAt','sha256')}
    source.update(sourceId=SOURCE_ID,total=50,matched=50-len(unresolved),unresolved=len(unresolved))
    result['sources']=[r for r in body.get('sources',[]) if r.get('sourceId')!=SOURCE_ID]+[source]
    return result,{'target':50,'matched':50-len(unresolved),'unresolved':unresolved,'failed':0,'unprocessed':0}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('extract',type=Path)
    parser.add_argument('--output',type=Path,default=development.NOTICES_PATH)
    parser.add_argument('--report',type=Path,required=True)
    args=parser.parse_args()
    body=json.loads(args.output.read_text()) if args.output.exists() else {'version':1,'scopeComplete':False,'projects':[],'sources':[]}
    result,report=merge(json.loads(args.extract.read_text()),search._search_entities(),body)
    if len({r['id'] for r in result['projects']})!=len(result['projects']):
        raise ValueError('duplicate project identity')
    store.write_json_atomically(args.output,result)
    store.write_json_atomically(args.report,report)
    print(json.dumps(report,ensure_ascii=False))

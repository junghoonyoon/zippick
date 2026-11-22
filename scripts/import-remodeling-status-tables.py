"""Import an actual municipal status table, preserving source site and dates.

The original HTML must be downloaded separately. This importer makes no remote
calls and refuses partial tables or ambiguous apartment scopes.
"""
import argparse
import datetime as dt
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re

import apartment_development as development
import apartment_identity as identity
import persistent_json_store as store
import real_estate_search as search

SOURCE_ID = 'anyang-remodeling-sites'
SOURCE_URL = 'https://www.anyang.go.kr/main/contents.do?key=5458'


class Tables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows=[]; self.row=None; self.cell=None

    def handle_starttag(self, tag, attrs):
        if tag=='tr': self.row=[]
        if tag in ('td','th') and self.row is not None: self.cell=[]

    def handle_data(self, data):
        if self.cell is not None: self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ('td','th') and self.cell is not None:
            self.row.append(' '.join(''.join(self.cell).split())); self.cell=None
        if tag=='tr' and self.row is not None:
            self.rows.append(self.row); self.row=None


def extract(html):
    parser=Tables(); parser.feed(html)
    rows=[r for r in parser.rows if len(r)==13 and r[0].isdigit()
          and re.fullmatch(r'[가-힣]+동 \d+(?:-\d+)?',r[2])]
    if len(rows)!=10 or {int(r[0]) for r in rows}!=set(range(1,11)):
        raise ValueError('incomplete official municipal table')
    records=[]
    stages=['조합설립인가','안전진단(1차)','도시계획심의','건축심의','사업계획승인(리모델링허가)']
    for row in rows:
        history=[]
        for label,text in zip(stages,row[8:]):
            if text=='-': continue
            parts=re.fullmatch(r"[`'’]?(\d{2})\.(\d{1,2})\.(\d{1,2})\.",text)
            if not parts: raise ValueError(('unrecognized milestone',text))
            date=dt.date(2000+int(parts[1]),int(parts[2]),int(parts[3])).isoformat()
            if date>dt.date.today().isoformat(): raise ValueError('future milestone')
            history.append({'date':date,'event':label,'stageLabel':label})
        if not history: raise ValueError('missing official project stage')
        records.append({'name':row[1],'address':row[2],'households':int(row[6].replace(',','')),
                        'stageHistory':history})
    return records


def merge(html,entities,body):
    projects=[]; unresolved=[]
    for row in extract(html):
        dong,lot=development.address_parts(row['address'])
        found=[e for e in entities if e.get('province')=='경기도' and e.get('district')=='안양동안구'
               and e.get('legalDong')==dong and identity.entity_parcel(e)==lot
               and e.get('households')==row['households']]
        if len(found)!=1:
            found=[]; unresolved.append(row['name'])
        last=row['stageHistory'][-1]
        projects.append({'id':SOURCE_ID+':'+hashlib.sha256(row['name'].encode()).hexdigest()[:16],
            'name':row['name']+' 리모델링주택조합','province':'경기도','district':'안양동안구',
            'address':row['address'],'legalDong':dong,'jibun':lot,'projectTypeLabel':'리모델링',
            'stageLabel':last['stageLabel'],'stageEventLabel':last['event'],'stageEventDate':last['date'],
            'stageHistory':row['stageHistory'],'sourceId':SOURCE_ID,'sourceUrl':SOURCE_URL,
            'sourceDate':None,'checkedAt':dt.date.today().isoformat(),'sourcePriority':110,
            'siteIdentityProof':{'method':'official_address_and_household_scope','households':row['households']},
            'matchedIdentities':[{k:e.get(k) for k in ('apartmentId','name','province','district','legalDong','jibun','households','approvedAt')} for e in found]})
    result={**body,'projects':[r for r in body['projects'] if r.get('sourceId')!=SOURCE_ID]+projects}
    source={'sourceId':SOURCE_ID,'sourceUrl':SOURCE_URL,'checkedAt':dt.date.today().isoformat(),
            'sha256':hashlib.sha256(html.encode()).hexdigest(),'total':10,'matched':10-len(unresolved),'unresolved':len(unresolved)}
    result['sources']=[r for r in body.get('sources',[]) if r.get('sourceId')!=SOURCE_ID]+[source]
    return result,{'target':10,'matched':10-len(unresolved),'unresolved':unresolved,'failed':0,'unprocessed':0}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('html',type=Path)
    parser.add_argument('--output',type=Path,default=development.NOTICES_PATH)
    parser.add_argument('--report',type=Path,required=True)
    args=parser.parse_args()
    result,report=merge(args.html.read_text(),search._search_entities(),json.loads(args.output.read_text()))
    store.write_json_atomically(args.output,result)
    store.write_json_atomically(args.report,report)
    print(json.dumps(report,ensure_ascii=False))

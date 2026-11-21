"""Primary-only, bounded public municipal recap corroboration.

These publications can share the national registry's errors. They confirm the
explicit registered attribute; they do not independently measure site areas.
Raw responses and per-source failures are preserved separately from titles.
"""
import argparse
import csv
import datetime as dt
import hashlib
import http.cookiejar
import io
import json
from pathlib import Path
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, Request, build_opener, urlopen

import building_register_crosscheck as cross
import persistent_json_store as store
import shared_data

SEOUL_DOWNLOAD='https://datafile.seoul.go.kr/bigfile/iot/sheet/csv/download.do'
GG_ROOT='https://gris.gg.go.kr'
REUSE_DAYS=30
STOP_CODES={'401','403','429'}
MAX_BYTES=30_000_000


class SourceError(RuntimeError):
    def __init__(self,status,code=''):
        super().__init__(status);self.status,self.code=status,str(code)


def _now():return dt.datetime.now(dt.timezone.utc).isoformat()


def select_seoul_rows(rows,entity,register_id):
    """Some official rows omit the legal-dong code: still require ID + full address."""
    return [r for r in rows if str(r.get('건축물대장일련번호'))==register_id
            and re.sub(r'\s+','',str(r.get('대지위치') or '')) in cross._address_keys(entity)
            and (not r.get('법정동코드') or str(r['법정동코드'])==str(entity.get('cortarNo')))]


def parse_seoul_csv(raw):
    if len(raw)>MAX_BYTES:raise SourceError('invalid_source','oversize')
    try:rows=list(csv.DictReader(io.StringIO(raw.decode('cp949'))))
    except (UnicodeError,csv.Error):raise SourceError('invalid_source','csv') from None
    if not rows or not {'건축물대장일련번호','대지위치','용적률','세대수'}<=rows[0].keys():
        raise SourceError('invalid_source','schema')
    return rows


def _read_response(opener,request):
    try:
        with opener(request,timeout=25) as f:raw=f.read(MAX_BYTES+1)
    except HTTPError as exc:raise SourceError('access_denied' if str(exc.code) in STOP_CODES else 'connection_error',exc.code) from None
    except (OSError,TimeoutError,URLError):raise SourceError('connection_error') from None
    if len(raw)>MAX_BYTES:raise SourceError('invalid_source','oversize')
    return raw


class PublicSources:
    def __init__(self):
        self.seoul=None;self.gg=None;self.requests=0

    def seoul_rows(self):
        if self.seoul is not None:return self.seoul
        path=shared_data.cache_path('source_documents/seoul_recap_OA23051.csv')
        recent=path.exists() and time.time()-path.stat().st_mtime<REUSE_DAYS*86400
        if recent:raw=path.read_bytes();rows=parse_seoul_csv(raw)
        else:
            params={'infId':'OA-23051','srvType':'S','infSeq':'1','serviceKind':'0','pageNo':'1','ssUserId':'SAMPLE_VIEW'}
            request=Request(SEOUL_DOWNLOAD,data=urlencode(params).encode(),headers={'Referer':cross.SEOUL_RECAP_URL})
            self.requests+=1;raw=_read_response(urlopen,request);rows=parse_seoul_csv(raw)
            # Validate before replacing the last normal archive.
            import os,tempfile
            path.parent.mkdir(parents=True,exist_ok=True)
            with store.exclusive_file_lock(path):
                fd,tmp=tempfile.mkstemp(prefix='.seoul-recap-',dir=path.parent)
                try:
                    with os.fdopen(fd,'wb') as f:f.write(raw);f.flush();os.fsync(f.fileno())
                    os.replace(tmp,path)
                finally:
                    if os.path.exists(tmp):os.unlink(tmp)
        self.seoul=(rows,hashlib.sha256(raw).hexdigest());return self.seoul

    def _gg_session(self):
        if self.gg:return self.gg
        opener=build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.requests+=1;raw=_read_response(opener.open,GG_ROOT+'/map/main/grisMapView.do')
        try:
            h=raw.decode();token=re.search(r'<meta name="_csrf" content="([^\"]+)',h)[1].strip()
            header=re.search(r'<meta name="_csrf_header" content="([^\"]+)',h)[1]
        except (UnicodeError,TypeError,IndexError):raise SourceError('invalid_source','public_form') from None
        self.gg=opener,{header:token,'Referer':cross.GG_RECAP_URL};return self.gg

    def fetch(self,entity,register_id):
        now=_now()
        if entity.get('province')=='서울특별시':
            rows,sha=self.seoul_rows();matches=select_seoul_rows(rows,entity,register_id)
            return 'municipalRecap',{'status':'ok' if matches else 'no_records','source':'서울시 건축물대장 총괄표제부',
                'sourceUrl':cross.SEOUL_RECAP_URL,'downloadUrl':SEOUL_DOWNLOAD,'fileSha256':sha,'fetchedAt':now,
                'totalRows':len(rows),'records':matches}
        if entity.get('province')!='경기도':raise SourceError('unsupported_region')
        opener,headers=self._gg_session();pnu=cross._pnu(entity)
        if not pnu:raise SourceError('identity_unverified','parcel')
        def post(route,params):
            time.sleep(1);self.requests+=1
            raw=_read_response(opener.open,Request(GG_ROOT+route,data=urlencode(params).encode(),headers=headers))
            try:return json.loads(raw)
            except (ValueError,UnicodeError):raise SourceError('invalid_source','json') from None
        listings=post('/lot/buld/selectLotBuldNmList.do',{'pnu':pnu})
        if not isinstance(listings,list):raise SourceError('invalid_source','list')
        matching=[r for r in listings if str(r.get('mgmBldrgstPk'))==register_id and str(r.get('regstrKindCd'))=='1']
        if len(matching)!=1:raise SourceError('identity_unverified','register_scope')
        response=post('/lot/buld/selectLotBuldInfo.do',{'pnu':pnu,'mgmBldrgstPk':register_id,'regstrKindCd':'1'})
        if not isinstance(response,dict) or not isinstance(response.get('buldInfoVo'),dict):raise SourceError('invalid_source','record')
        return 'portalRecap',{'status':'ok','pnu':pnu,'source':'경기부동산포털 건축물대장','sourceUrl':cross.GG_RECAP_URL,
            'requestUrl':GG_ROOT+'/lot/buld/selectLotBuldInfo.do','fetchedAt':now,'listings':listings,'response':response}


def collect(entities,*,fetcher=None,output=None):
    shared_data.require_writer();provider=PublicSources();fetcher=fetcher or provider.fetch
    path=Path(output) if output else shared_data.cache_path(cross.FILE)
    stats={'startedAt':_now(),'total':len(entities),'processed':0,'success':0,'reused':0,'noRecords':0,
           'failed':0,'unsupported':0,'notApplicable':0,'unprocessed':0,'requests':0,'stoppedCode':None}
    for e in entities:
        import apartment_reconstruction as reconstruction
        model=reconstruction._conditions(e);profile=model.get('profile') or {};pk=profile.get('registerId')
        key='municipalRecap' if e.get('province')=='서울특별시' else 'portalRecap'
        if e.get('province') not in ('서울특별시','경기도'):
            stats['unsupported']+=1;stats['processed']+=1;continue
        if not pk or not profile.get('fieldIssues'):
            stats['notApplicable']+=1;stats['processed']+=1;continue
        with store.exclusive_file_lock(path):data=store.read_json_object(path) if path.exists() else {'records':{}}
        old=(data.get('records') or {}).get(e['apartmentId']) or {};source=old.get(key) or {}
        same=all(str((old.get('identity') or {}).get(k) or '')==str(e.get(k) or '') for k in ('apartmentId','province','district','legalDong','jibun','cortarNo'))
        try:days=(dt.date.today()-dt.date.fromisoformat(str(source.get('fetchedAt') or '')[:10])).days
        except ValueError:days=None
        if same and source.get('status') in ('ok','no_records') and not source.get('lastError') and days is not None and 0<=days<REUSE_DAYS:
            stats['reused']+=1;stats['processed']+=1;continue
        try:
            key,value=fetcher(e,pk);stats['success' if value['status']=='ok' else 'noRecords']+=1
        except SourceError as exc:
            value={'status':exc.status,'errorCode':exc.code,'checkedAt':_now()};stats['failed']+=1
            if exc.code in STOP_CODES:stats['stoppedCode']=exc.code
        with store.exclusive_file_lock(path):
            current=store.read_json_object(path) if path.exists() else {'version':1,'records':{}}
            if not isinstance(current.get('records'),dict):raise ValueError('invalid crosscheck store')
            entry=current['records'].get(e['apartmentId']) or {}
            if not same:entry={'identity':{k:e.get(k) for k in ('apartmentId','name','province','district','legalDong','jibun','cortarNo')}}
            previous=entry.get(key) or {}
            entry[key]={**previous,'lastError':value} if value['status']!='ok' and previous.get('status')=='ok' else value
            current['records'][e['apartmentId']]=entry;store.write_json_atomically(path,current)
        stats['processed']+=1
        if stats['stoppedCode']:break
    stats.update(unprocessed=len(entities)-stats['processed'],requests=provider.requests,finishedAt=_now())
    store.write_json_atomically(path.with_name('register_conflict_sources_last_run.json'),stats)
    return stats


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('identities',type=Path);args=parser.parse_args()
    print(json.dumps(collect(json.loads(args.identities.read_text())),ensure_ascii=False))

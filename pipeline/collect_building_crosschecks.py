"""Collect a bounded set of official title records on the shared-source primary.

Only public identities and raw responses are persisted. Reuse recent successful
responses; stop on auth/quota errors and preserve earlier good snapshots.
"""
import argparse
import datetime as dt
import json
from pathlib import Path
import time
import threading
from concurrent.futures import ThreadPoolExecutor

import building_hub
import persistent_json_store as store
import shared_data

FILE='building_register_crosschecks.json'
STOP_CODES={'20','21','22','30','31','32','99','401','403','429','missing_key'}
_POOL=ThreadPoolExecutor(max_workers=1,thread_name_prefix='building-crosscheck')
_LOCK=threading.Lock()
_JOBS={}
_BLOCKED_UNTIL=0


def request(entity):
    """Reports collect only unresolved conflicts on the primary, never lists."""
    if shared_data.read_only():return False
    import apartment_reconstruction as reconstruction
    key=reconstruction.parcel_key(entity)
    if not key or not entity.get('apartmentId'):return False
    path=shared_data.cache_path(reconstruction.FACT_FILE)
    try:
        entry=reconstruction._read(str(path),reconstruction._stamp(path))['records'].get(key) or {}
        if not reconstruction.profile(entity,entry).get('fieldIssues'):return False
        destination=shared_data.cache_path(FILE)
        data=json.loads(destination.read_text()) if destination.exists() else {'records':{}}
        previous=data['records'].get(entity['apartmentId']) or {}
        checked=reconstruction._date(previous.get('checkedAt'))
        same=all(str((previous.get('identity') or {}).get(k) or '')==str(entity.get(k) or '') for k in ('apartmentId','province','district','legalDong','jibun','cortarNo'))
        if same and checked and 0<=(dt.date.today()-checked).days<30 and previous.get('status') in ('ok','no_records') and not previous.get('lastError'):
            source=previous.get('municipalRecap' if entity.get('province')=='서울특별시' else 'portalRecap') or {}
            verified=reconstruction._date(source.get('fetchedAt'))
            if (entity.get('province') not in ('서울특별시','경기도') or
                    verified and 0<=(dt.date.today()-verified).days<30
                    and source.get('status') in ('ok','no_records') and not source.get('lastError')):
                return False
    except (OSError,ValueError,TypeError):return False
    with _LOCK:
        job=_JOBS.get(key)
        if job and not job[0].done():return True
        if time.monotonic()<_BLOCKED_UNTIL or job and time.monotonic()-job[1]<60:return False
        if sum(not task.done() for task,_ in _JOBS.values())>=20:return False
        def run():
            global _BLOCKED_UNTIL
            try:
                result=collect([entity])
                if result['stoppedCode']:_BLOCKED_UNTIL=time.monotonic()+900
                elif shared_data.mode()=='primary':
                    import collect_register_conflict_sources
                    source_result=collect_register_conflict_sources.collect([entity])
                    if source_result['stoppedCode']:_BLOCKED_UNTIL=time.monotonic()+900
            except (OSError,ValueError):
                import logging
                logging.getLogger(__name__).exception('building crosscheck persistence failed')
        for expired,(task,when) in list(_JOBS.items()):
            if task.done() and time.monotonic()-when>900:del _JOBS[expired]
        _JOBS[key]=(_POOL.submit(run),time.monotonic())
    return True


def collect(entities,*,fetcher=None,output=None):
    shared_data.require_writer();fetcher=fetcher or building_hub.fetch_title_records
    path=Path(output) if output else shared_data.cache_path(FILE)
    stats={'startedAt':dt.datetime.now(dt.timezone.utc).isoformat(),'total':len(entities),'processed':0,
           'success':0,'reused':0,'noRecords':0,'failed':0,'unprocessed':0,'requests':0,'stoppedCode':None}
    for e in entities:
        import apartment_reconstruction as reconstruction
        parcel=reconstruction.parcel(e)
        if not parcel:raise ValueError('invalid crosscheck identity')
        with store.exclusive_file_lock(path):
            data=json.loads(path.read_text()) if path.exists() else {'version':1,'records':{}}
        if not isinstance(data.get('records'),dict):raise ValueError('invalid crosscheck store')
        old=data['records'].get(e['apartmentId']) or {}
        snapshot=old.get('snapshot') or {}
        try:checked=dt.date.fromisoformat(str(snapshot.get('fetchedAt') or '')[:10])
        except ValueError:checked=None
        same=all(str((old.get('identity') or {}).get(k) or '')==str(e.get(k) or '') for k in ('apartmentId','province','district','legalDong','jibun','cortarNo'))
        if old.get('status')=='ok' and not old.get('lastError') and checked and 0<=(dt.date.today()-checked).days<30 and same:
            stats['reused']+=1;stats['processed']+=1;continue
        identity={k:e.get(k) for k in ('apartmentId','name','province','district','legalDong','jibun','cortarNo','households')}
        now=dt.datetime.now(dt.timezone.utc).isoformat()
        try:
            for attempt in range(2):
                stats['requests']+=1
                try:
                    snapshot=fetcher(parcel['sigunguCd'],parcel['bjdongCd'],parcel['bun'],parcel['ji'],plat_gb_cd=parcel['platGbCd'])
                    break
                except building_hub.BuildingHubError as exc:
                    if exc.code not in ('connection_error','500','502','503','504') or attempt:raise
                    time.sleep(.5)
            record={'identity':identity,'status':'ok' if snapshot['records'] else 'no_records','checkedAt':now,'snapshot':snapshot}
            stats['success' if snapshot['records'] else 'noRecords']+=1
        except building_hub.BuildingHubError as exc:
            record={'identity':identity,'status':'access_denied' if exc.code in STOP_CODES else 'connection_error','checkedAt':now,'errorCode':exc.code}
            stats['failed']+=1
            if exc.code in STOP_CODES:stats['stoppedCode']=exc.code
        with store.exclusive_file_lock(path):
            current=json.loads(path.read_text()) if path.exists() else {'version':1,'records':{}}
            previous=current['records'].get(e['apartmentId']) or {}
            if record['status']!='ok' and previous.get('snapshot',{}).get('records'):
                record={**previous,'lastError':{k:v for k,v in record.items() if k!='snapshot'}}
            elif record['status']=='ok' and all(str((previous.get('identity') or {}).get(k) or '')==str(e.get(k) or '') for k in ('apartmentId','province','district','legalDong','jibun','cortarNo')):
                # Independent sources have their own dates and statuses. A title
                # refresh must not erase a municipal/parcel investigation.
                record={**{k:previous[k] for k in ('municipalRecap','portalRecap','siteParcels') if k in previous},**record}
            current['records'][e['apartmentId']]=record
            store.write_json_atomically(path,current)
        stats['processed']+=1
        if stats['processed']%10==0:print(json.dumps({'processed':stats['processed'],'total':len(entities),'requests':stats['requests']}),flush=True)
        if stats['stoppedCode']:break
    stats['unprocessed']=len(entities)-stats['processed'];stats['finishedAt']=dt.datetime.now(dt.timezone.utc).isoformat()
    with store.exclusive_file_lock(path.with_name('building_crosscheck_last_run.json')):
        store.write_json_atomically(path.with_name('building_crosscheck_last_run.json'),stats)
    return stats


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('identities',type=Path);a=p.parse_args()
    print(json.dumps(collect(json.loads(a.identities.read_text())),ensure_ascii=False))

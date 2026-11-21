"""Recheck current municipal ordinance versions on the shared primary."""
import datetime as dt
import hashlib
from pathlib import Path
from html.parser import HTMLParser
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.error import URLError, HTTPError
from urllib.request import Request, urlopen

import apartment_reconstruction as reconstruction
import persistent_json_store as store
import shared_data

FILE = 'reconstruction_ordinance_verification.json'
URL = 'https://www.law.go.kr/ordinInfoP.do?ordinId=2000719'
REFRESH_DAYS = 30
_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix='ordinance-check')
_LOCK = threading.Lock()
_JOB = None
_LAST_ATTEMPT = 0.0


class _CurrentTitle(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.capture = False
        self.parts = []
        self.count = 0

    def handle_starttag(self, tag, attrs):
        if tag == 'a' and dict(attrs).get('id') == 'westLi':
            self.capture = True
            self.count += 1

    def handle_data(self, value):
        if self.capture:
            self.parts.append(value)

    def handle_endtag(self, tag):
        if tag == 'a' and self.capture:
            self.capture = False


def parse_current(raw):
    text = raw.decode('utf-8') if isinstance(raw, bytes) else str(raw)
    parser = _CurrentTitle(); parser.feed(text)
    title = ' '.join(parser.parts)
    if parser.count != 1 or '서울특별시 도시계획 조례' not in title:
        raise ValueError('current ordinance title missing')
    match = re.search(r'\[시행\s*(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})\.', title)
    if not match:
        raise ValueError('current ordinance date missing')
    return dt.date(*(int(value) for value in match.groups())).isoformat()


def _now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def collect(*, opener=urlopen):
    shared_data.require_writer()
    config = json.loads(reconstruction.ORDINANCES_PATH.read_text(encoding='utf-8'))['records']['서울특별시']
    status, current, error = 'connection_error', None, None
    try:
        req = Request(URL, headers={'User-Agent': 'Zippick/1.0 public-ordinance-verification'})
        with opener(req, timeout=15) as response:
            raw = response.read(1_000_001)
        if len(raw) > 1_000_000:
            raise ValueError('ordinance response too large')
        current = parse_current(raw)
        status = 'verified' if current == config['effectiveAt'] else 'changed'
    except (URLError, OSError, ValueError, UnicodeError):
        error = {'status': 'connection_error', 'checkedAt': _now()}
    path = shared_data.cache_path(FILE)
    with store.exclusive_file_lock(path):
        data = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {'version': 1, 'records': {}}
        if not isinstance(data, dict) or not isinstance(data.get('records'), dict):
            raise ValueError('invalid ordinance verification source')
        old = data['records'].get('서울특별시') or {}
        if not isinstance(old, dict):
            raise ValueError('invalid ordinance verification record')
        if error:
            record = {**old, 'lastError': error}
            if not old:
                record.update(status='connection_error', sourceUrl=URL)
        else:
            record = {'status': status, 'effectiveAt': current, 'checkedAt': _now(), 'sourceUrl': URL}
        data['records']['서울특별시'] = record
        data['updatedAt'] = _now()
        store.write_json_atomically(path, data)
    return {'total': 1, 'processed': 1, 'success': int(error is None), 'failed': int(error is not None),
            'unprocessed': 0, 'status': status, 'effectiveAt': current}



def configured_regions():
    records=json.loads(reconstruction.ORDINANCES_PATH.read_text())['records']
    return [(province+'|'+city if 'municipalities' in value else province,city,rule)
            for province,value in records.items()
            for city,rule in (value.get('municipalities') or {province:value}).items()]


class _VisibleText(HTMLParser):
    def __init__(self):super().__init__();self.hidden=0;self.parts=[]
    def handle_starttag(self,tag,attrs):
        if tag in ('script','style'):self.hidden+=1
    def handle_endtag(self,tag):
        if tag in ('script','style'):self.hidden=max(0,self.hidden-1)
    def handle_data(self,value):
        if not self.hidden:self.parts.append(value)


def collect_regions(*,opener=urlopen,refresh=False):
    """Version changes suppress numerical rules until reviewed; never guess new law."""
    shared_data.require_writer();path=shared_data.cache_path(FILE);regions=configured_regions()
    stats={'total':len(regions),'processed':0,'success':0,'failed':0,'reused':0,'unprocessed':0,'requests':0,'stoppedCode':None}
    for key,city,rule in regions:
        data=store.read_json_object(path) if path.exists() else {'records':{}}
        old=(data.get('records') or {}).get(key) or {};checked=reconstruction._date(old.get('checkedAt'))
        if (not refresh and checked and 0<=(dt.date.today()-checked).days<REFRESH_DAYS
                and not old.get('lastError') and old.get('effectiveAt')==rule.get('effectiveAt')
                and old.get('sourceUrl')==rule.get('verificationUrl',URL)):
            stats['reused']+=1;stats['processed']+=1;continue
        source=rule.get('verificationUrl') or (URL if key=='서울특별시' else rule['sourceUrl'])
        record=None
        try:
            stats['requests']+=1
            with opener(Request(source,headers={'User-Agent':'Zippick/1.0 public-ordinance-verification'}),timeout=20) as f:landing=f.read(1_000_001)
            if len(landing)>1_000_000:raise ValueError('oversize')
            seq=re.search(r'id="ordinSeq"\s+value="(\d+)"',landing.decode())[1]
            document='https://www.law.go.kr/LSW/ordinInfoR.do?ordinSeq='+seq+'&gubun=ELIS&chrClsCd=010202'
            stats['requests']+=1
            with opener(Request(document,headers={'User-Agent':'Zippick/1.0 public-ordinance-verification'}),timeout=20) as f:raw=f.read(3_000_001)
            if len(raw)>3_000_000:raise ValueError('oversize')
            text=_VisibleText();text.feed(raw.decode());plain=' '.join(text.parts)
            match=re.search(r'\[시행\s*(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})\.',plain)
            if not match or city not in plain[:1000]:raise ValueError('title/date')
            effective=dt.date(*map(int,match.groups())).isoformat()
            record={'status':'verified' if effective==rule['effectiveAt'] else 'changed','effectiveAt':effective,
                    'checkedAt':_now(),'sourceUrl':source,'documentUrl':document,'ordinanceSequence':seq,
                    'sha256':hashlib.sha256(raw).hexdigest()}
            archive=shared_data.cache_path('source_documents/municipal_ordinances');archive.mkdir(parents=True,exist_ok=True)
            import os,tempfile
            target=archive/(key.replace('|','_')+'.html')
            fd,tmp=tempfile.mkstemp(dir=archive,prefix='.ordinance-')
            try:
                with os.fdopen(fd,'wb') as f:f.write(raw)
                os.replace(tmp,target)
            finally:
                if os.path.exists(tmp):os.unlink(tmp)
            stats['success']+=1
        except (URLError,OSError,ValueError,TypeError,UnicodeError) as exc:
            code=str(getattr(exc,'code',''));failure={'status':'access_denied' if code in ('401','403','429') else 'connection_error','checkedAt':_now(),'errorCode':code}
            record={**old,'lastError':failure} if old else {**failure,'sourceUrl':source}
            stats['failed']+=1
            if code in ('401','403','429'):stats['stoppedCode']=code
        with store.exclusive_file_lock(path):
            current=store.read_json_object(path) if path.exists() else {'version':1,'records':{}}
            if not isinstance(current.get('records'),dict):raise ValueError('invalid ordinance source')
            current['records'][key]=record;current['updatedAt']=_now();store.write_json_atomically(path,current)
        stats['processed']+=1
        if stats['stoppedCode']:break
    stats['unprocessed']=stats['total']-stats['processed'];return stats

def request():
    global _JOB, _LAST_ATTEMPT
    if shared_data.read_only(): return False
    path = shared_data.cache_path(FILE)
    try:
        data = reconstruction._read(str(path), reconstruction._stamp(path))
        recent=True
        for key,city,rule in configured_regions():
            record=data['records'].get(key) or {};checked=reconstruction._date(record.get('checkedAt'))
            if not (checked and 0 <= (dt.date.today()-checked).days < REFRESH_DAYS and not record.get('lastError')
                    and record.get('sourceUrl')==rule.get('verificationUrl',URL)):
                recent=False;break
        if recent:return False
    except (OSError, ValueError, TypeError):
        return False
    with _LOCK:
        if _JOB and not _JOB.done(): return True
        if time.monotonic() - _LAST_ATTEMPT < 900: return False
        _LAST_ATTEMPT = time.monotonic()
        _JOB = _POOL.submit(collect_regions)
    return True

"""Check blank official remodeling histories without treating templates as stages."""
import argparse
from collections import Counter
import datetime as dt
import hashlib
import html
import json
from pathlib import Path
import re
from subprocess import TimeoutExpired
from urllib.parse import urljoin, urlparse

import apartment_development as development
import persistent_json_store as store
import process_runtime


def fetch(url):
    if urlparse(url).hostname!='cleanup.seoul.go.kr':
        raise ValueError('unexpected official history host')
    result=process_runtime.run(['curl','--fail','--silent','--show-error','--max-time','20',url],
                               capture_output=True,text=True,timeout=23)
    if result.returncode:
        code=next(('http_'+code for code in ('401','403','429') if code in result.stderr),'connection_error')
        raise RuntimeError(code)
    return result.stdout


def parse_history(source):
    if '추진경과' not in source or 'foldings-li' not in source:
        raise ValueError('invalid_official_history')
    events=[]
    sections=re.split(r'<li\b[^>]*class="foldings-li[^\"]*"[^>]*>',source)[1:]
    if len(sections)<10:
        raise ValueError('partial_official_history')
    for section in sections:
        label=re.search(r'<span[^>]*>(.*?)</span>',section,re.S)
        lists=re.findall(r'<ul[^>]*class="check-list01"[^>]*>(.*?)</ul>',section,re.S)
        if not label or len(lists)!=1:
            raise ValueError('unrecognized_official_history')
        text=html.unescape(re.sub(r'<[^>]+>',' ',lists[0])).strip()
        if text:
            events.append({'stageLabel':re.sub(r'<[^>]+>','',label[1]).strip(),'sourceText':' '.join(text.split())})
    return events


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report',type=Path,required=True)
    args=parser.parse_args()
    targets=[p for p in json.loads(development.PATH.read_text())['projects']
             if p.get('sourceId')=='cleanup-business' and p.get('projectTypeLabel')=='리모델링' and not p.get('stageLabel')]
    started=dt.datetime.now(dt.timezone.utc).isoformat();results=[];stop=False
    report={'startedAt':started,'finishedAt':started,'target':len(targets),'processed':0,
            'unprocessed':len(targets),'counts':{},'rows':[]}
    for project in targets:
        row={'projectId':project['id'],'sourceUrl':project['sourceUrl'],'checkedAt':dt.date.today().isoformat()}
        try:
            main_source=fetch(project['sourceUrl'])
            match=re.search(r'href=[\"\']([^\"\']*/cleanup-prtnelapse/vscrLoc\.do\?[^\"\']+)',main_source)
            if not match: raise ValueError('history_link_not_found')
            history_url=urljoin(project['sourceUrl'],html.unescape(match[1]))
            history=fetch(history_url);events=parse_history(history)
            row.update(status='records_found' if events else 'no_records',historyUrl=history_url,
                       events=events,sha256=hashlib.sha256(history.encode()).hexdigest())
        except (ValueError,RuntimeError,TimeoutError,TimeoutExpired,OSError) as error:
            code=str(error) if isinstance(error,(ValueError,RuntimeError)) else type(error).__name__
            row.update(status='connection_error',errorCode=code)
            stop=code in ('http_401','http_403','http_429')
        body=json.loads(development.NOTICES_PATH.read_text())
        checks={r['projectId']:r for r in body.get('stageChecks',[])}
        previous=checks.get(project['id'])
        checks[project['id']]={**row,**({'lastSuccessfulCheck':previous} if previous and row['status']=='connection_error' and previous['status']!='connection_error' else {})}
        body['stageChecks']=list(checks.values());store.write_json_atomically(development.NOTICES_PATH,body)
        results.append(row)
        report={'startedAt':started,'finishedAt':dt.datetime.now(dt.timezone.utc).isoformat(),
                'target':len(targets),'processed':len(results),'unprocessed':len(targets)-len(results),
                'counts':dict(Counter(r['status'] for r in results)),'rows':results}
        store.write_json_atomically(args.report,report)
        print(json.dumps({k:row.get(k) for k in ('projectId','status','errorCode')},ensure_ascii=False),flush=True)
        if stop: break
    if not targets: store.write_json_atomically(args.report,report)
    return report


if __name__=='__main__':
    result=main()
    raise SystemExit(bool(result['unprocessed'] or result['counts'].get('connection_error')))

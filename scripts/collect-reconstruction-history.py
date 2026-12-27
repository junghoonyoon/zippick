"""Refresh the public Seoul reconstruction milestone reference snapshot."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
import hashlib
from html import unescape
import json
from pathlib import Path
import re
from subprocess import TimeoutExpired
from urllib.parse import parse_qs, urljoin, urlsplit

import apartment_development as development
import persistent_json_store as store
import process_runtime

HOST = 'cleanup.seoul.go.kr'
HISTORY_PATH = '/cafe/mainIndx/cleanup-prtnelapse/vscr.do'
STAGES = {
    '기본계획수립': r'수립|고시',
    '안전진단': r'종합판정|통과|완료|면제',
    '정비구역지정': r'지정|고시',
    '조합설립추진위원회승인': r'승인',
    '조합설립인가': r'인가',
    '사업시행인가': r'인가',
    '관리처분인가': r'인가',
    '이주': r'이주완료',
    '철거신고': r'신고|완료',
    '착공신고': r'신고|착공',
    '일반분양승인': r'승인',
    '준공인가': r'인가',
}


def fetch(url):
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or parsed.netloc != HOST:
        raise ValueError('unexpected_official_host')
    result = process_runtime.run(['curl', '-fsS', '--max-time', '12', '--retry', '1', '--retry-max-time', '16', url],
                                 capture_output=True, text=True, timeout=26)
    if result.returncode:
        code = re.search(r'\b(401|403|429)\b', result.stderr)
        raise RuntimeError(f'http_{code[1]}' if code else 'connection_error')
    return result.stdout


def find_history_url(source, project_url):
    links = re.findall(r'href=["\']([^"\']*/cleanup-prtnelapse/vscr\.do\?[^"\']+)["\']', source)
    found = set()
    for link in links:
        url = urljoin(project_url, unescape(link))
        parsed = urlsplit(url)
        query = parse_qs(parsed.query)
        if (parsed.scheme == 'https' and parsed.netloc == HOST and parsed.path == HISTORY_PATH
                and query.get('cafeId') and query.get('bsnsPk')):
            found.add(url)
    if len(found) != 1:
        raise ValueError('unverified_history_link')
    return found.pop()


def parse_history(source, day):
    sections = {}
    for section in re.split(r'<li\b[^>]*class="foldings-li[^"]*"[^>]*>', source)[1:]:
        heading = re.search(r'<span[^>]*>([^<]+)</span>', section)
        entries = re.search(r'<ul[^>]*class="check-list01"[^>]*>(.*?)</ul>', section, re.S)
        if heading and entries:
            sections[heading[1].strip()] = entries[1]
    # Official pages omit sections that have no history yet. Treat those as
    # empty; reject only a page where the parser recognized no stage section.
    normalized_sections = {re.sub(r'\s+', '', key): value for key, value in sections.items()}
    sections = {stage: normalized_sections.get(re.sub(r'\s+', '', stage), '') for stage in STAGES}
    if not any(sections.values()):
        raise ValueError('unrecognized_official_history')
    milestones = []
    for stage, completion in STAGES.items():
        qualified = []
        entries = re.findall(r'<h3[^>]*class="tit"[^>]*>([^<]*)</h3>\s*\[([^\]]+)\]', sections[stage])
        for day_text, event in entries:
            value = ''.join(day_text.split())
            when = development.date(value)
            if not when or when > day or re.search(r'신청|접수|예정|검토|반려|취소|철회|미승인|미인가', event):
                continue
            if re.search(completion, event):
                qualified.append((when, event.strip()))
        if qualified:
            when, event = min(qualified)
            milestones.append({'stageLabel':stage, 'date':when.isoformat(), 'event':event})
    return milestones


def collect(project, day):
    source_url = project['sourceUrl']
    row = {'sourceUrl':source_url, 'checkedAt':day.isoformat()}
    try:
        history_url = find_history_url(fetch(source_url), source_url)
        source = fetch(history_url)
        events = parse_history(source, day)
        row.update(status='records_found' if events else 'no_records', historyUrl=history_url,
                   events=events, sha256=hashlib.sha256(source.encode()).hexdigest())
    except (ValueError, RuntimeError, OSError, TimeoutExpired) as error:
        row.update(status='connection_error', errorCode=str(error) if isinstance(error, (ValueError, RuntimeError)) else type(error).__name__)
    return project['id'], row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=development.PATH.with_name('apartment_reconstruction_stage_history.json'))
    parser.add_argument('--project', action='append', help='Limit to an inventory project ID. Repeat to select several.')
    args = parser.parse_args()
    day = date.today()
    started_at = datetime.now(timezone.utc).isoformat()
    rows = json.loads(development.PATH.read_text())['projects']
    targets = {row['id']:row for row in rows if row.get('sourceId') == 'cleanup-business'
               and development.project_kind(row) == 'reconstruction' and not development.terminal(row.get('stageLabel'))}
    if args.project:
        if set(args.project) - targets.keys():
            parser.error('unknown or inactive reconstruction project ID')
        targets = {key:targets[key] for key in args.project}
    previous = store.read_json_object(args.output).get('projects', {})
    targets = [row for key, row in targets.items() if not (
        previous.get(key, {}).get('sourceUrl') == row['sourceUrl']
        and previous[key].get('checkedAt') == day.isoformat()
        and previous[key].get('status') in {'records_found', 'no_records'})]
    counts = Counter()
    unavailable_batches = 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        for start in range(0, len(targets), 4):
            results = dict(pool.map(lambda project: collect(project, day), targets[start:start + 4]))
            with store.exclusive_file_lock(args.output):
                saved = store.read_json_object(args.output).get('projects', {})
                for key, row in results.items():
                    previous_row = saved.get(key, {})
                    if (row['status'] == 'connection_error' and previous_row.get('status') in {'records_found', 'no_records'}
                            and previous_row.get('sourceUrl') == row['sourceUrl']):
                        saved[key] = {**previous_row, 'lastError':{'checkedAt':row['checkedAt'], 'code':row['errorCode']}}
                    else:
                        saved[key] = row
                store.write_json_atomically(args.output, {'version':1, 'projects':dict(sorted(saved.items()))})
            counts.update(row['status'] for row in results.values())
            unavailable = all(row.get('errorCode') in {'connection_error', 'TimeoutExpired'} for row in results.values())
            unavailable_batches = unavailable_batches + 1 if unavailable else 0
            if unavailable_batches >= 2 or any(
                    row.get('errorCode') in {'http_401', 'http_403', 'http_429'} for row in results.values()):
                break
    print(json.dumps({'startedAt':started_at, 'finishedAt':datetime.now(timezone.utc).isoformat(),
                      'target':len(targets), 'processed':sum(counts.values()),
                      'unprocessed':len(targets)-sum(counts.values()), 'counts':dict(counts)}, ensure_ascii=False))


if __name__ == '__main__':
    main()

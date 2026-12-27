"""Discover dated, single-complex resident plans outside the official notice feed."""
import csv
import datetime as dt
import json
import logging
import re
import threading
import time
from collections import Counter, defaultdict

import requests

import config
import news_catalysts as news
import persistent_json_store as store
import resident_proposals as feed
import shared_data

MASTER = config.ROOT / "data/korea_housing_complex_basic_20250918.csv"
KST = dt.timezone(dt.timedelta(hours=9))
QUERIES = ("재건축 준비위 용적률", "재건축 예비추진위 주민설명회", "재건축 추진준비위원회 가구",
           "재건축 준비위 세대 건립", "재건축 주민제안 용적률", "재건축 준비위 역세권",
           "재건축 준비위 계획안", "재건축 준비위원회 주민설명회",
           "재건축 정비계획 가결", "재건축 준비위 철회")
SUPERSEDED = re.compile(r"정비계획.{0,24}(?:가결|심의통과|안?통과)|정비구역지정고시"
                        r"|(?:재건축|추진안|준비위|예비추진위)(?:사업|원회)?(?:을|를|가)?(?:철회|해산|백지화)")
ACTOR = re.compile(r"준비위|예비추진위|주민제안|주민대표단|재건축추진단|주민추진위|재건축추진위")
EXCLUDE = re.compile(r"통합재건축|통합정비|재개발|리모델링|분양광고|정비구역지정고시|"
                     r"사업시행인가|관리처분|조합설립인가|철회|무산|해산|취소|백지화|반대위")
FAR = re.compile(r"용적률(?:을|은|이)?(?:최대|약)?(\d{2,3}(?:\.\d{1,3})?)%"
                 r"(?:까지|로|를|의|이하|수준)?(?:확보|목표|추진|계획|적용|상향|높|제안|검토|늘|구상)")
HOMES = re.compile(r"([1-9]\d{1,4})(?:세대|가구)(?:로|를|의?대단지로?|의|규모로?|규모의|및부대복리시설을|와부대복리시설을)?"
                   r"(?:재건축|건립|건설|재편|조성|짓|탈바꿈|추진|목표|계획|늘리|검토)")
DISCLOSED = re.compile(r"(?:정비계획안|재건축계획안|재건축구상안)(?:을|도)?(?:공개|제안|발표|제출)(?!예정|할|준비|계획|추진)"
                        r"|(?:준비위|예비추진위)(?:원회)?(?:의)?검토안(?:은|에따르면)")
NEGATIVE = re.compile(r"기존|현재|현황|상한|일반분양|임대|종전|추가|기준|허용|가정|법정|법적|분양분")
LOG = logging.getLogger(__name__)


def _compact(text):
    return re.sub(r"[^가-힣0-9a-z]", "", text.lower())


def _catalogue():
    with MASTER.open(encoding="utf-8-sig") as source:
        for r in csv.DictReader(source):
            address = r["주소"].split()
            key = r["단지고유번호"]
            if (r["단지종류"] != "1" or len(address) < 3 or not key.isdecimal()
                    or not r["필지고유번호"].startswith(key[:5])):
                continue
            names = [r[k] for k in ("단지명_공시가격", "단지명_건축물대장", "단지명_도로명주소") if r[k]]
            yield dict(apartmentId=key, province=address[0], district=address[1] if len(address)>3 else address[0],
                       legalDong=" ".join(address[2:-1]) if len(address)>3 else address[1],
                       jibun=address[-1], names=names)


def _lookup(titles, catalogue):
    tokens = None if titles is None else {token for title in titles for token in _title_tokens(title)}
    matches = defaultdict(dict)
    districts = set()
    for row in catalogue:
        districts.add(row["district"])
        dong = row["legalDong"].split()[-1]
        area = re.sub(r"(?:동\d*가?|[읍면리])$", "", dong)
        for name in row["names"]:
            name = _compact(name).removesuffix("아파트")
            if len(name) < 2:
                continue
            for alias in (name, area + name, dong + name):
                if tokens is None or alias in tokens:
                    matches[alias][row["apartmentId"]] = row
    return matches, districts


def _title_tokens(title):
    return (title[i:i+n] for i in range(len(title)) for n in range(4, min(26, len(title)-i) + 1))


def _identity(title, text, matches, districts):
    found = {}
    for alias in set(_title_tokens(_compact(title))).intersection(matches):
        candidates = matches[alias]
        # Do not confuse e.g. 1단지 with 11단지, or 금호두산 with 신금호두산위브.
        if not re.search(r"(?:^|[^가-힣0-9]|[시군구동])" + re.escape(alias)
                         + r"(?=$|[^가-힣0-9]|아파트|재건축|도\s*재건축|은|는|이|가|의|에|서)", title):
            continue
        for key, row in candidates.items():
            dong = row["legalDong"].split()[-1]
            area = re.sub(r"(?:동\d*가?|[읍면리])$", "", dong)
            district = re.sub(r"[시군구]$", "", row["district"])
            if (row["district"] in text or dong in text or (len(area) >= 2 and alias.startswith(area))
                    or (len(district) >= 2 and re.search(r"(?:^|\s)" + re.escape(district) + r"\s", title))):
                found[key] = row
    if len(found) != 1:
        return None
    row = next(iter(found.values()))
    if any(d != row["district"] and len(d) >= 3 and d in text for d in districts):
        return None
    dong = row["legalDong"].split()[-1]
    if re.search(r"동\d+가$", dong) and any(other != dong for other in
            re.findall(re.escape(dong.split("동")[0]) + r"동\d+가", text)):
        return None
    return {f: row[f] for f in feed.FIELDS}


def _figure(pattern, text):
    values = set()
    for match in pattern.finditer(text):
        before = text[max(0, match.start()-10):match.start()]
        if (NEGATIVE.search(before) or before[-1:].isdigit()
                or re.match(r"(?:을|를|이|은)?(?:않|못|불가|어렵|무리|반대|취소)", text[match.end():])):
            continue
        values.add(match[1])
    if len(values) == 1:
        return values.pop()


def parse(articles, day, catalogue=None, *, identity_index=None):
    reasons = Counter()
    potential = []
    for article in articles:
        title = news._clean_text(article.get("title", ""))
        title = re.sub(r"([가-힣])동\s+(?=[가-힣]+아파트)", r"\1동", title)
        text = title + " " + re.sub(r"[\s,]", "", news._clean_text(article.get("description", "")))
        date = news._published_at(article.get("pubDate"))
        url = next((article.get(f) for f in ("originallink", "link") if feed.valid_url(article.get(f, ""))), None)
        if not date or not url or not 0 <= (day-date.astimezone(KST).date()).days <= feed.MAX_DAYS:
            reasons["invalidOrExpired"] += 1
        elif SUPERSEDED.search(re.sub(r"\s+", "", title)) and not re.search(r"예정|목표|촉구|요구|추진중|신청|전망", title):
            potential.append((title, text, dict(date=date.astimezone(KST).date().isoformat(), url=url, superseded=True)))
        elif "재건축" not in text or not ACTOR.search(text) or EXCLUDE.search(text):
            reasons["notResidentPlan"] += 1
        else:
            proposal = dict(date=date.astimezone(KST).date().isoformat(), url=url)
            compact = re.sub(r"[\s,]", "", text)
            far = _figure(FAR, compact)
            homes = _figure(HOMES, compact)
            if far and float(far) > 0:
                proposal["targetFar"] = float(far)
            if homes:
                proposal["targetHouseholds"] = int(homes)
            if not (proposal.get("targetFar") or proposal.get("targetHouseholds")):
                if not DISCLOSED.search(compact):
                    reasons["noExplicitPlan"] += 1
                    continue
                proposal["disclosedOnly"] = True
            if far and re.search(r"역세권(?:활성화|인센티브|특례|종상향|완화)", compact):
                proposal["station"] = True
            potential.append((title, text, proposal))
    if not potential:
        return [], reasons
    index = identity_index or _lookup({_compact(t) for t, _, _ in potential},
                                     _catalogue() if catalogue is None else catalogue)
    rows = []
    for title, text, proposal in potential:
        subject = _identity(title, text, *index)
        if subject:
            rows.append(dict(proposal, identity=subject))
        else:
            reasons["unresolvedIdentity"] += 1
    return rows, reasons


def _search(query):
    for attempt in range(2):
        try:
            rows = news._search_query(query, strict=True)
            if rows is None:
                raise RuntimeError("news_provider_unavailable")
            return rows
        except (requests.Timeout, requests.ConnectionError):
            if attempt:
                raise
            time.sleep(1)


def _now():
    return dt.datetime.now(KST)


def collect(*, search=_search, catalogue=None, force=False):
    shared_data.require_writer()
    path, log = shared_data.cache_path(feed.FILE), shared_data.cache_path(feed.RUN)
    with store.exclusive_file_lock(path):
        now = _now()
        prior = store.read_json_object(log)
        if not force and now.isoformat() < prior.get("nextAt", ""):
            return prior
        run = dict(startedAt=now.isoformat(), total=len(QUERIES), success=0, errors={})
        articles = {}
        try:
            previous = json.loads(path.read_text()) if path.exists() else {"version": 1, "records": []}
            if path.exists():
                feed.validate_snapshot(previous)
            for query in QUERIES:
                try:
                    rows = search(query)
                    for item in rows:
                        url = news._safe_article_url(item)
                        articles.setdefault(url, item)
                    run["success"] += 1
                except requests.HTTPError as exc:
                    code = exc.response.status_code
                    run["errors"][query] = code
                    if code in (401, 403, 429):
                        break
                except RuntimeError:
                    run["errors"][query] = "provider_unavailable"
                    break
                except (ValueError, requests.RequestException) as exc:
                    run["errors"][query] = type(exc).__name__
            run["failed"] = len(run["errors"])
            run["unprocessed"] = len(QUERIES) - run["success"] - run["failed"]
            incoming, reasons = parse(articles.values(), now.date(), catalogue)
            retained = {(r["identity"]["apartmentId"], r["url"]): r for r in previous["records"]}
            retained.update({(r["identity"]["apartmentId"], r["url"]): r for r in incoming})
            run.update(articles=len(articles), matched=sum(not r.get("superseded") for r in incoming),
                       superseded=sum(bool(r.get("superseded")) for r in incoming), excluded=dict(reasons),
                       saved=len(retained), complexes=len({r["identity"]["apartmentId"] for r in retained.values()}))
            data = dict(version=1, records=sorted(retained.values(), key=lambda r: r["url"]),
                        status="stale" if run["failed"] else "ready")
            feed.validate(data)
            if data != previous and (retained or not run["failed"]):
                store.write_json_atomically(path, data, indent=None)
        except Exception as exc:
            run.update(failed=len(run["errors"]), snapshotError=type(exc).__name__,
                       unprocessed=len(QUERIES)-run["success"]-len(run["errors"]))
            LOG.error("Resident proposal collection failed: %s", type(exc).__name__)
        end = _now()
        retry = run["failed"] or run.get("snapshotError")
        run.update(finishedAt=end.isoformat(), nextAt=(end + dt.timedelta(hours=1 if retry else 6)).isoformat())
        store.write_json_atomically(log, run)
        return run


def _loop():
    from resident_proposal_survey import run_batch

    while True:
        try:
            outcome = run_batch()
            if outcome["status"] == "running":
                continue
            if outcome["status"] != "complete":
                time.sleep(60)
                continue
            collect()
        except Exception as exc:
            LOG.error("Resident proposal worker will retry: %s", type(exc).__name__)
        time.sleep(300)


def start():
    if shared_data.mode() == "primary":
        threading.Thread(target=_loop, name="resident-proposals", daemon=True).start()

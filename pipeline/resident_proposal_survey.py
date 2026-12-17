"""Resumable survey of individual complexes in the 집픽 report catalogue."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime as dt
from functools import lru_cache
import hashlib
import json
import re
import time

import requests

import apartment_identity
import collect_resident_proposals as collector
import news_catalysts as news
import persistent_json_store as store
import resident_proposal_analysis as analysis
import resident_proposals as feed
import shared_data

FILE = "resident_proposal_survey.json"
DAILY_LIMIT = 22000
BATCH_SIZE = 48
RATE = 8
SIGNAL = re.compile(r"주민설명회|준비위|주민제안|용적률|계획안|정비구역지정|신속통합기획|재건축추진")


@lru_cache(maxsize=1)
def targets():
    from real_estate_search import APARTMENT_MASTER

    return tuple(sorted(
        (r for r in APARTMENT_MASTER if not r.get("aggregate") and not r.get("sectionIdentity")),
        key=lambda r: (str(r.get("approvedAt") or "9999"), r.get("district") or "", r["name"]),
    ))


def identity(row):
    result = {k: str(row.get(k) or "") for k in feed.FIELDS}
    result["jibun"] = apartment_identity.entity_parcel(row)
    return result


def target_id(row):
    subject = dict(identity(row), name=row["name"])
    return hashlib.sha256(json.dumps(subject, sort_keys=True).encode()).hexdigest()[:24]


@lru_cache(maxsize=1)
def _identity_index():
    catalogue = list(collector._catalogue())
    for row in targets():
        subject = identity(row)
        if all(subject.values()) and subject["apartmentId"].isdecimal():
            catalogue.append(dict(subject, names=[row["name"], *(row.get("aliases") or [])]))
    return collector._lookup(None, catalogue)


def query(row):
    name = row["name"]
    district = row.get("district") or row.get("city") or ""
    dong = row.get("legalDong") or ""
    compact = collector._compact(name).removesuffix("아파트")
    if len(compact) <= 3:
        # Search name and neighbourhood together for labels like 두산 or 현대.
        locality = re.sub(r"(?:동\d+가|동)$", "", dong)
        name = (locality + name) if locality and not name.startswith(locality) else (
            f"{district} {name}" if not locality else name)
    return f"{name} 재건축"


def _search(term):
    result = news._search_query(term, strict=True, display=30, sort="sim")
    if result is None:
        raise RuntimeError("provider_unavailable")
    return result


def _read(path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def _process(row, articles, day, index, assess):
    subject = identity(row)
    aliases = [collector._compact(name).removesuffix("아파트")
               for name in (row["name"], *(row.get("aliases") or []))]
    selected, pending, snippets = {}, {}, []
    found, _ = collector.parse(articles, day, identity_index=index)
    for result in found:
        if result["identity"] == subject:
            selected[result["url"]] = result
    for item in articles:
        url = next((item.get(field) for field in ("originallink", "link")
                    if feed.valid_url(item.get(field))), None)
        published = news._published_at(item.get("pubDate"))
        if not url or not published or url in selected:
            continue
        date = published.astimezone(collector.KST).date()
        title = news._clean_text(item.get("title"))
        excerpt = news._clean_text(item.get("description"))
        text = collector._compact(title)
        description = collector._compact(excerpt)
        if (0 <= (day-date).days <= feed.MAX_DAYS and "재건축" in text + description
                and any(len(name) >= 2 and name in text for name in aliases)
                and SIGNAL.search(text + description)):
            resolved = collector._identity(news._clean_text(item.get("title")),
                                           news._clean_text(item.get("title")) + " " + description, *index)
            if resolved and resolved != subject:
                continue
            pending[url] = {"url": url, "date": date.isoformat(),
                            "reason": "proposal_unclear" if resolved else "identity_unclear"}
            if len(snippets) < 6:
                snippets.append({"index": len(snippets), "title": title, "excerpt": excerpt,
                                 "url": url})
    classified = assess({"name": row["name"], "district": subject["district"], "legalDong": subject["legalDong"]},
                        [{k: s[k] for k in ("index", "title", "excerpt")} for s in snippets])
    for snippet in snippets:
        result = classified.get(snippet["index"])
        if not result:
            continue
        classification, quote = result
        candidate = pending[snippet["url"]]
        candidate["modelReview"] = classification
        if (classification != "resident" or candidate["reason"] != "proposal_unclear"
                or not isinstance(quote, str) or not quote.strip()
                or not any(quote in snippet[k] for k in ("title", "excerpt"))):
            continue
        context = re.sub(r"[\s,]", "", snippet["title"] + " " + snippet["excerpt"])
        excerpt = re.sub(r"[\s,]", "", quote)
        if not collector.ACTOR.search(context) or collector.EXCLUDE.search(context):
            continue
        far, homes = collector._figure(collector.FAR, excerpt), collector._figure(collector.HOMES, excerpt)
        if not (far or homes or collector.DISCLOSED.search(excerpt)):
            continue
        proposal = {"identity": subject, "url": candidate["url"], "date": candidate["date"]}
        if far and float(far) > 0:
            proposal["targetFar"] = float(far)
        if homes:
            proposal["targetHouseholds"] = int(homes)
        if "targetFar" not in proposal and "targetHouseholds" not in proposal:
            proposal["disclosedOnly"] = True
        feed.validate(dict(version=1, records=[proposal]))
        selected[snippet["url"]] = proposal
        del pending[snippet["url"]]
    return list(selected.values()), list(pending.values()), len(classified)


def _summary(state, total):
    completed = state.get("completed", {})
    counts = {key: sum(r["status"] == key for r in completed.values())
              for key in ("matched", "no_evidence", "needs_review", "superseded")}
    covered = len(completed)
    return dict(state.get("latest") or {}, total=total, completed=covered,
                unprocessed=total - covered, **counts,
                reviewComplexes=sum(bool(r.get("review")) for r in completed.values()),
                callsToday=state.get("calls", 0),
                aiReviewedArticles=sum(r.get("aiReviewed", 0) for r in completed.values()))


def status():
    if shared_data.mode() == "primary":
        record = store.read_json_object(shared_data.cache_path(FILE))
        summary = record.get("summary")
        if summary:
            return summary
    return {"status": "not_collected"}


def run_batch(*, search=_search, catalogue=None, index=None, wait=True, assess=analysis.assess):
    shared_data.require_writer()
    path = shared_data.cache_path(FILE)
    snapshot = shared_data.cache_path(feed.FILE)
    rows = tuple(targets() if catalogue is None else catalogue)
    keyed = {target_id(row): row for row in rows}
    if len(keyed) != len(rows):
        raise ValueError("Duplicate report targets in survey")
    with store.exclusive_file_lock(path):
        started = collector._now()
        date = started.date().isoformat()
        state = _read(path, {"version": 1, "completed": {}})
        completed = state["completed"]
        # A discontinued catalogue entry must not inflate current coverage.
        state["completed"] = completed = {key: result for key, result in completed.items() if key in keyed}
        todo = [(key, row) for key, row in keyed.items() if key not in completed]
        if state.get("date") != date:
            state.update(date=date, calls=0, retryAt="")
        if not todo:
            indication = "complete"
        elif state.get("retryAt", "") > started.isoformat():
            return {**state["summary"], "status": "waiting"}
        elif state.get("calls", 0) >= DAILY_LIMIT:
            indication = "daily_limit"
        else:
            indication = "running"

        def save():
            state["summary"] = _summary(state, len(rows))
            store.write_json_atomically(path, state, indent=None)
            return state["summary"]

        state["latest"] = {"status": indication, "lastCheckedAt": started.isoformat()}
        if indication != "running":
            return save()

        batch = todo[:min(BATCH_SIZE, DAILY_LIMIT - state.get("calls", 0))]
        state["calls"] = state.get("calls", 0) + len(batch)
        save()
        index = index if index is not None else _identity_index()
        records, results, errors = [], {}, []

        def inspect(row):
            articles = search(query(row))
            return len(articles), *_process(row, articles, started.date(), index, assess)

        with ThreadPoolExecutor(max_workers=RATE) as pool:
            for pos in range(0, len(batch), RATE):
                group = batch[pos:pos+RATE]
                tick = time.monotonic()
                futures = {pool.submit(inspect, row): (key, row) for key, row in group}
                for future in as_completed(futures):
                    key, row = futures[future]
                    try:
                        article_count, found, review, model_count = future.result()
                    except requests.HTTPError as err:
                        errors.append(err.response.status_code)
                        continue
                    except (RuntimeError, ValueError, requests.RequestException) as err:
                        errors.append(type(err).__name__)
                        continue
                    records.extend(found)
                    status = ("superseded" if found and max(found, key=lambda r: (r["date"], bool(r.get("superseded")))).get("superseded")
                              else "matched" if found else "needs_review" if review else "no_evidence")
                    results[key] = dict(status=status, identity=identity(row), name=row["name"],
                                        articles=article_count, review=review, date=date, aiReviewed=model_count)
                if errors:
                    # Release reserved slots for groups that did not start.
                    state["calls"] -= len(batch) - pos - len(group)
                    break
                if wait:
                    time.sleep(max(0, 1 - (time.monotonic()-tick)))
        if records:
            with store.exclusive_file_lock(snapshot):
                previous = _read(snapshot, {"version": 1, "records": [], "status": "ready"})
                feed.validate_snapshot(previous)
                retained = {(r["identity"]["apartmentId"], r["url"]): r for r in previous["records"]}
                retained.update({(r["identity"]["apartmentId"], r["url"]): r for r in records})
                merged = dict(version=1, status=previous["status"], records=list(retained.values()))
                feed.validate_snapshot(merged)
                if merged != previous:
                    store.write_json_atomically(snapshot, merged, indent=None)
        completed.update(results)
        if errors:
            state["retryAt"] = (started + dt.timedelta(hours=1 if any(e in (401, 403, 429) for e in errors)
                                                       else 0, minutes=2)).isoformat()
            state["latest"].update(status="provider_error", errors=dict(
                (str(error), errors.count(error)) for error in set(errors)))
        elif len(completed) == len(rows):
            state["latest"]["status"] = "complete"
        return save()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--reviews", action="store_true", help="print pending reviews and their source links")
    args = parser.parse_args()
    if args.reviews:
        state = _read(shared_data.cache_path(FILE), {"completed": {}})
        print(json.dumps([r for r in state["completed"].values() if r.get("review")],
                         ensure_ascii=False, indent=2))
    else:
        print(json.dumps(status() if args.status else run_batch(), ensure_ascii=False))


if __name__ == "__main__":
    main()

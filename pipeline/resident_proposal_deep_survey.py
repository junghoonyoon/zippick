"""Resume the second, targeted resident-plan search for first-pass gaps."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime as dt
import json
import re
import time

import requests

import apartment_identity
import collect_resident_proposals as collector
import resident_proposal_analysis as analysis
import resident_proposal_survey as survey
import resident_proposals as feed
import shared_data
import persistent_json_store as store

FILE = "resident_proposal_deep_survey.json"
RATE = 8


def _load(path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def _query(row, initial):
    district = str(row.get("district") or row.get("city") or "")
    dong = str(row.get("legalDong") or "")
    name = str(row.get("name") or "")
    count = initial.get("articles", 0)
    if initial.get("status") == "needs_review":
        terms = "재건축 주민 추진안 용적률"
    elif count == 0:
        terms = "주민 재건축 용적률 계획안"
    elif count >= 30:
        terms = "재건축 주민 추진위원회 주민제안"
    else:
        terms = "재건축 주민설명회 용적률 계획안"
    locality = re.sub(r"(?:동\d+가|동)$", "", dong)
    return " ".join(part for part in (district, locality, name, terms) if part)


def _reserve_news_call():
    """Share the existing daily news-query counter with the first-pass worker."""
    path = shared_data.cache_path(survey.FILE)
    with store.exclusive_file_lock(path):
        state = _load(path, {"version": 1, "completed": {}})
        today = collector._now().date().isoformat()
        if state.get("date") != today:
            state.update(date=today, calls=0, retryAt="")
        if state.get("calls", 0) >= survey.DAILY_LIMIT:
            return False
        state["calls"] = state.get("calls", 0) + 1
        state["summary"] = survey._summary(state, len(survey.targets()))
        store.write_json_atomically(path, state, indent=None)
        return True


def _merge(records):
    if not records:
        return
    path = shared_data.cache_path(feed.FILE)
    with store.exclusive_file_lock(path):
        previous = _load(path, {"version": 1, "records": [], "status": "ready"})
        feed.validate_snapshot(previous)
        retained = {(r["identity"]["apartmentId"], r["url"]): r for r in previous["records"]}
        retained.update({(r["identity"]["apartmentId"], r["url"]): r for r in records})
        merged = dict(version=1, status=previous["status"], records=list(retained.values()))
        feed.validate_snapshot(merged)
        if merged != previous:
            store.write_json_atomically(path, merged, indent=None)
            shared_data.bump_data_revision()


def _summary(state, total):
    rows = state.get("completed", {}).values()
    counts = {name: sum(r.get("status") == name for r in rows)
              for name in ("matched", "needs_review", "no_evidence")}
    completed = len(state.get("completed", {}))
    return {**(state.get("latest") or {}), "total": total, "completed": completed,
            "unprocessed": total - completed, **counts,
            "proposals": sum(len(r.get("proposals", [])) for r in state.get("completed", {}).values()),
            "aiReviewedArticles": sum(r.get("aiReviewed", 0) for r in state.get("completed", {}).values())}


def status():
    path = shared_data.cache_path(FILE)
    state = _load(path, {"version": 1, "completed": {}})
    return {**state.get("summary", {}), "status": (state.get("latest") or {}).get("status", "not_started")}


def run(*, wait=True):
    shared_data.require_writer()
    survey_path = shared_data.cache_path(survey.FILE)
    initial = _load(survey_path, {"completed": {}}).get("completed", {})
    rows = {survey.target_id(row): row for row in survey.targets()
            if (initial.get(survey.target_id(row), {}).get("status") in ("no_evidence", "needs_review"))}
    path = shared_data.cache_path(FILE)
    with store.exclusive_file_lock(path):
        state = _load(path, {"version": 1, "completed": {}})
        state["completed"] = {k: v for k, v in state.get("completed", {}).items() if k in rows}
        state.setdefault("startedAt", collector._now().isoformat())
        store.write_json_atomically(path, state, indent=None)
    index = survey._identity_index()

    def inspect(key, row):
        if not _reserve_news_call():
            return key, None, None, "daily_limit"
        first = initial[key]
        try:
            articles = survey._search(_query(row, first))
            found, review, ai_count = survey._process(row, articles, collector._now().date(), index,
                                                       analysis.assess)
            result_status = "matched" if found else "needs_review" if review else "no_evidence"
            result = {"identity": survey.identity(row), "name": row["name"], "articles": len(articles),
                      "status": result_status, "proposals": found, "review": review,
                      "aiReviewed": ai_count, "date": collector._now().date().isoformat()}
            return key, result, found, None
        except requests.HTTPError as exc:
            code = exc.response.status_code if exc.response is not None else 0
            return key, None, None, f"HTTP {code}"
        except (requests.RequestException, RuntimeError, ValueError) as exc:
            return key, None, None, type(exc).__name__

    errors = {}
    while True:
        with store.exclusive_file_lock(path):
            state = _load(path, {"version": 1, "completed": {}})
            pending = [(k, row) for k, row in rows.items() if k not in state["completed"]]
        if not pending:
            with store.exclusive_file_lock(path):
                state = _load(path, {"version": 1, "completed": {}})
                state["latest"] = {"status": "complete", "lastCheckedAt": collector._now().isoformat()}
                state["summary"] = _summary(state, len(rows))
                store.write_json_atomically(path, state, indent=None)
                return state["summary"]
        batch_results = []
        quota_wait = False
        with ThreadPoolExecutor(max_workers=RATE) as pool:
            futures = [pool.submit(inspect, key, row) for key, row in pending[:RATE]]
            for future in as_completed(futures):
                key, result, found, error = future.result()
                if error == "daily_limit":
                    quota_wait = True
                    continue
                if error:
                    errors[error] = errors.get(error, 0) + 1
                    if error in ("HTTP 401", "HTTP 403", "HTTP 429"):
                        quota_wait = True
                elif result:
                    batch_results.append((key, result, found or []))
        if batch_results:
            _merge([p for _, _, found in batch_results for p in found])
            with store.exclusive_file_lock(path):
                state = _load(path, {"version": 1, "completed": {}})
                state["completed"].update({key: result for key, result, _ in batch_results})
                state["latest"] = {"status": "running", "lastCheckedAt": collector._now().isoformat()}
                state["summary"] = _summary(state, len(rows))
                if errors:
                    state["latest"]["errors"] = errors
                store.write_json_atomically(path, state, indent=None)
        if "HTTP 401" in errors or "HTTP 403" in errors:
            with store.exclusive_file_lock(path):
                state = _load(path, {"version": 1, "completed": {}})
                state["latest"] = {"status": "provider_error", "errors": errors,
                                   "lastCheckedAt": collector._now().isoformat()}
                state["summary"] = _summary(state, len(rows))
                store.write_json_atomically(path, state, indent=None)
            return status()
        if "HTTP 429" in errors:
            current_day = collector._now().date()
            while collector._now().date() == current_day:
                with store.exclusive_file_lock(path):
                    state = _load(path, {"version": 1, "completed": {}})
                    state["latest"] = {"status": "waiting_daily_limit", "errors": errors,
                                       "lastCheckedAt": collector._now().isoformat()}
                    state["summary"] = _summary(state, len(rows))
                    store.write_json_atomically(path, state, indent=None)
                time.sleep(300)
            continue
        if quota_wait:
            if not errors:
                with store.exclusive_file_lock(path):
                    state = _load(path, {"version": 1, "completed": {}})
                    state["latest"] = {"status": "waiting_daily_limit",
                                       "lastCheckedAt": collector._now().isoformat()}
                    state["summary"] = _summary(state, len(rows))
                    store.write_json_atomically(path, state, indent=None)
            if not wait:
                return status()
            time.sleep(300 if errors else 60)
        elif errors:
            time.sleep(60)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args()
    print(json.dumps(status() if args.status else run(), ensure_ascii=False))

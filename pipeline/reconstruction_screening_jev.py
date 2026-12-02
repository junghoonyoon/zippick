"""Review reference comparisons whose plausible values cross a rating boundary."""
import argparse
from collections import Counter
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import threading
import time

import config
import persistent_json_store as store
from renewal_regulatory_assessment import reconstruction_headroom, reconstruction_headroom_stars, reconstruction_headroom_vote

KIND = "reconstruction-screening-verdict-v1"
CACHE_PATH = config.CACHE_DIR / "reconstruction_screening_jev.json"
GRADES = {-1: ("unfavorable", "안 좋아요"), 0: ("typical", "보통이에요"), 1: ("favorable", "좋아요")}
MIN_PROBABILITY = 0.77
MIN_CONFIDENCE = 0.55
_REPORT_LOCK = threading.Lock()
_RETRY_REPORT_AFTER = 0


def revision():
    try:
        info = CACHE_PATH.stat()
        return info.st_mtime_ns, info.st_size
    except OSError:
        return None


@lru_cache(maxsize=2)
def _cached(path, token):
    return store.read_json_object(path) if token else {}


def _source_kind(current):
    note = current.get("note") or ""
    if "동일 시·도" in note:
        return "regional_peer_median"
    if "유사단지" in note or "유사 단지" in note:
        return "local_peer_estimate"
    if "GIS" in note or "지적면적" in note or "대지면적" in note:
        return "site_area_calculation"
    return current.get("quality")


def _candidate(current, target):
    growth = reconstruction_headroom(current, target)
    return {"currentFar": current, "targetFar": target, "growthPercent": growth,
            "grade": GRADES[reconstruction_headroom_vote(growth)][0]}


def request(review, *, scope=None, reason_code=None):
    """Make a reusable request from public density facts, with no identity or address."""
    verdict = review.get("verdict") or {}
    if review.get("kind") != "comparison" or review.get("outcome") != "varies":
        return None
    current, target = review["current"], review["target"]
    if target.get("basis") == "zone_limits_scenario" and target["low"] < target["high"]:
        return None
    candidates = {"lower_growth": _candidate(current["high"], target["low"])}
    if target["low"] == target["high"] and current["low"] <= current["value"] < current["high"]:
        reported = _candidate(current["value"], target["low"])
        if reconstruction_headroom_stars(reported["growthPercent"]) != reconstruction_headroom_stars(candidates["lower_growth"]["growthPercent"]):
            candidates["reported_estimate"] = reported
    return {"kind": KIND, "schemes": ["verdict"], "evidence": {
        "currentFar": {key: current[key] for key in ("low", "high", "value", "quality")},
        "currentSourceKind": _source_kind(current),
        "comparisonFar": {key: target[key] for key in ("low", "high", "basis")},
        "scope": scope, "unverifiedReason": reason_code,
        "growthPercentRange": verdict["growthPercent"], "candidates": candidates,
    }}


def question(item, index):
    criteria = {
        "lower_growth": "The conservative candidate is more informative for this reference conclusion because the evidence range or its scope is wide or unsettled.",
        "insufficient_evidence": "Neither candidate has enough public evidence to prefer it, such as an assumed zoning class with no site connection. Keep the full range for review.",
    }
    if "reported_estimate" in item["evidence"]["candidates"]:
        criteria["reported_estimate"] = (
            "The supplied point estimate and fixed comparison FAR are suitable as an indicative central case. "
            "Prefer directly relevant site evidence or a reasonably tight estimate with a meaningful margin from the category boundary. "
            "Broad regional peer estimates with wide ranges or an unresolved footprint are weaker; an optimistic range endpoint is not a point estimate.")
    return {"type": "choice", "instructions": (
        f"Review only the public evidence in `items[{index}].evidence`. Which listed comparison should drive the "
        "preliminary apartment redevelopment label? The program has already computed the grades. The choice "
        "selects a reference case, never certifies a zoning value, project approval, profit, feasibility or stars. "
        "Use only the supplied candidates and judge how relevant the scope and source are. Do not extrapolate or "
        "borrow facts from any other item."), "criteria": criteria}


def _key(item):
    encoded = json.dumps([config.TYPESAFE_MODEL, item], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def apply(review, *, scope=None, reason_code=None):
    item = request(review, scope=scope, reason_code=reason_code)
    if not item:
        return review
    stored = _cached(CACHE_PATH, revision()).get(_key(item)) or {}
    if not stored:
        return review
    choice = stored.get("choice")
    probability = (stored.get("probabilities") or {}).get(choice, 0)
    verdict = {**review["verdict"], "jevStatus": "uncertain"}
    candidate = item["evidence"]["candidates"].get(choice)
    if candidate and probability >= MIN_PROBABILITY and stored.get("confidence", 0) >= MIN_CONFIDENCE:
        grade = candidate["grade"]
        wording = next(label for name, label in GRADES.values() if name == grade)
        prefix = "보수적으로 보면 " if choice == "lower_growth" else "수집한 추정치로 보면 "
        verdict.update(grade=grade, method="jev", selected=choice, jevStatus="applied",
                       currentFar=candidate["currentFar"], targetFar=candidate["targetFar"],
                       referencePoints=reconstruction_headroom_stars(candidate["growthPercent"]),
                       selectedGrowthPercent=candidate["growthPercent"])
        return {**review, "headline": f"{prefix}재건축 사업성은 {wording}.", "verdict": verdict}
    return {**review, "verdict": verdict}


def _review_batch(items):
    import typesafe_jev

    result = typesafe_jev.review_reconstruction_paths(items)
    answers = {}
    for index, item in enumerate(items):
        if answer := result.get("reviews", {}).get(f"item_{index}_verdict"):
            answers[_key(item)] = {**answer, "model": result.get("model")}
    if answers:
        with store.exclusive_file_lock(CACHE_PATH):
            records = store.read_json_object(CACHE_PATH)
            records.update(answers)
            store.write_json_atomically(CACHE_PATH, records, indent=None)
    return result, answers


def review_report(model):
    """Review uncached evidence on an individually opened report."""
    global _RETRY_REPORT_AFTER
    assessment = model.get("statutoryAssessment") or {}
    reference = assessment.get("preliminaryReview") or {}
    if (reference.get("verdict") or {}).get("jevStatus"):
        return model
    scope, reason_code = assessment.get("scope"), assessment.get("reasonCode")
    item = request(reference, scope=scope, reason_code=reason_code)
    if not item:
        return model
    from typesafe_jev import configured

    if (configured() and time.monotonic() >= _RETRY_REPORT_AFTER
            and _key(item) not in _cached(CACHE_PATH, revision()) and _REPORT_LOCK.acquire(blocking=False)):
        try:
            if _key(item) not in _cached(CACHE_PATH, revision()):
                _, answers = _review_batch([item])
                if not answers:
                    _RETRY_REPORT_AFTER = time.monotonic() + 300
        except OSError:
            _RETRY_REPORT_AFTER = time.monotonic() + 300
        finally:
            _REPORT_LOCK.release()
    updated = apply(reference, scope=scope, reason_code=reason_code)
    if updated is not reference:
        assessment["preliminaryReview"] = updated
    return model


def collect(audit, *, limit=None):
    from itertools import islice

    requests_by_key = {}
    eligible = 0
    for row in audit["records"]:
        item = request(row.get("preliminaryReview") or {}, scope=row.get("scope"), reason_code=row.get("reasonCode"))
        if item:
            requests_by_key[_key(item)] = item
            eligible += 1
    with store.exclusive_file_lock(CACHE_PATH.with_suffix(".batch")):
        saved = store.read_json_object(CACHE_PATH)
        pending = list(islice((item for key, item in requests_by_key.items() if key not in saved), limit))
        submitted = 0
        for offset in range(0, len(pending), 12):
            batch = pending[offset:offset + 12]
            result, answers = _review_batch(batch)
            saved.update(answers)
            if result.get("reason") in ("http_429", "network_timeout"):
                # Retry only unanswered questions to avoid paying for completed answers twice.
                time.sleep(8 if result["reason"] == "http_429" else 1)
                batch = [item for item in batch if _key(item) not in saved]
                if batch:
                    result, answers = _review_batch(batch)
                    saved.update(answers)
            submitted += len(pending[offset:offset + 12])
            if submitted == len(pending) or submitted % 120 == 0 or result["status"] != "ok":
                print(json.dumps({"submitted": submitted, "pending": len(pending),
                                  "answered": sum(key in saved for key in requests_by_key),
                                  "status": result["status"], "model": result.get("model"),
                                  "reason": result.get("reason"), "usage": result.get("usage")}), flush=True)
            if result.get("stop") or result["status"] == "unavailable":
                break
        answers = [saved[key] for key in requests_by_key if key in saved]
    print(json.dumps({"eligibleApartments": eligible, "uniqueEvidence": len(requests_by_key),
                      "answeredEvidence": len(answers), "choices": dict(Counter(a["choice"] for a in answers))}), flush=True)
    return len(answers) == len(requests_by_key)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audit", type=Path)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    complete = collect(json.loads(args.audit.read_text()), limit=args.limit)
    if args.limit is None and not complete:
        raise SystemExit(1)

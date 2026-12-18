"""Slow, resumable primary-only refresh of parcel and building facts.

No API keys, personal inputs, computed scores or report bodies are persisted.
Both queues use the existing, identity-bound collectors and their atomic stores.
"""
import datetime as dt
import json
import logging
import threading
import time
import zlib
from concurrent.futures import Future
from functools import lru_cache

import apartment_reconstruction as reconstruction
import building_register_identity
import collect_building_register as buildings
import collect_reconstruction_planning as parcels
import persistent_json_store as store
import shared_data

LOG = logging.getLogger(__name__)
INTERVAL = 90
TRANSIENT = {'network', 'connection_error', '500', '502', '503', '504'}
STATE = 'renewal_source_refresh_state.json'
START_LOCK = threading.Lock()
_THREAD = None


def timestamp(value):
    try:
        return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError, OverflowError):
        return 0


def cooldown(record):
    error = record.get('lastError') or {}
    if not isinstance(error, dict):
        return timestamp(record.get('checkedAt')) + 7 * 86400
    if not error and record.get('status') in ('connection_error', 'access_denied'):
        error = record
    if not error:
        return 0
    transient = error.get('errorCode') in TRANSIENT
    if transient:
        delay = (900, 3600, 21600, 86400)[min(3, max(0, error.get('attempts', 1) - 1))]
    elif error.get('status') == 'access_denied':
        delay = 86400
    else:
        delay = 7 * 86400
    return timestamp(error.get('checkedAt')) + delay


def due_time(key, record):
    if retry := cooldown(record):
        return retry
    ref = record.get('parcelReference') or record.get('ordinanceReference') or record
    checked = timestamp(ref.get('checkedAt'))
    if not checked:
        return 0
    # Spread the same import date over days 24–28, ahead of the 30-day request trigger.
    return checked + 24 * 86400 + zlib.crc32(key.encode()) % (5 * 86400)


@lru_cache(maxsize=1)
def directory(day):
    import real_estate_search
    from evaluate_reconstruction_ai import catalogue
    entities, excluded = catalogue(real_estate_search)
    targets = {'planning': {}, 'building': {}}
    for entity in entities:
        if entity.get('aggregate') or entity.get('sectionIdentity'):
            continue
        parcel = reconstruction.register_lookup_parcel(entity)
        if parcel:
            targets['building'].setdefault(building_register_identity.parcel_key(parcel), entity)
        if reconstruction.parcel_pnu(entity):
            targets['planning'][str(entity['apartmentId'])] = entity
    return targets, len(entities), excluded


def pick(targets, records, now, retry_first):
    # Alternate failures with ordinary refreshes so that neither starves.
    best = None
    total = 0
    for key in targets:
        record = records.get(key) or {}
        due = due_time(key, record)
        if due > now:
            continue
        total += 1
        retry = bool(cooldown(record))
        error = record.get('lastError') or record
        transient = retry and isinstance(error, dict) and error.get('errorCode') in TRANSIENT
        candidate = (retry != retry_first, not transient, due, key)
        if best is None or candidate < best:
            best = candidate
    return (best[-1] if best else None), total


def _rating(entity):
    import redevelopment_planning
    model = redevelopment_planning.with_planning(reconstruction.analyze(entity), entity)
    rating = model.get('statutoryAssessment') or {}
    ref = (model.get('specialRenewalScenario') or {}).get('referenceRating') or {}
    preview = (rating.get('preliminaryReview') or {}).get('verdict') or {}
    return ('site' if rating.get('stars') is not None else
            'reference' if ref.get('stars') is not None or preview.get('referencePoints') is not None
            else None), rating.get('reasonCode')


def run_job(module, key, entity, state):
    # Share in-flight keys and provider blocks with on-demand requests.
    token = Future()
    with module._LOCK:
        previous = module._JOBS.get(key)
        if (time.monotonic() < module._BLOCKED_UNTIL or
                (previous and (not previous[0].done() or time.monotonic() - previous[1] < 60))):
            return
        module._JOBS[key] = (token, time.monotonic())
    try:
        before, _ = _rating(entity)
        result = module.collect([entity], refresh=True)
        state['lastRun'] = result
        for field in ('processed', 'success', 'requests', 'failed', 'noRecords', 'identityMissing'):
            state[field] = state.get(field, 0) + result.get(field, 0)
        if result.get('stoppedCode'):
            state['blockedUntil'] = time.time() + 86400
            with module._LOCK:
                module._BLOCKED_UNTIL = time.monotonic() + 86400
        after, reason = _rating(entity)
        alerts = state.setdefault('ratingLosses', {})
        aid = str(entity['apartmentId'])
        if before and (not after or (before == 'site' and after == 'reference')):
            alerts[aid] = {'at': result['finishedAt'], 'reason': reason or 'scope_changed', 'scope': before}
            LOG.warning('renewal rating unavailable apartment=%s reason=%s', aid, reason)
        elif after == 'site' or (after and alerts.get(aid, {}).get('scope') == after):
            alerts.pop(aid, None)
    finally:
        token.set_result(None)
        with module._LOCK:
            if (module._JOBS.get(key) or (None,))[0] is token:
                del module._JOBS[key]


def tick():
    if shared_data.mode() != 'primary':
        return
    path = shared_data.cache_path(STATE)
    with store.exclusive_file_lock(path):
        progress = json.loads(path.read_text()) if path.exists() else {}
        now = time.time()
        if now < progress.get('nextAt', 0):
            return
        targets, count, excluded = directory(dt.date.today())
        progress.update(nextAt=now + INTERVAL, catalogue=count, excluded=excluded)
        for name, module, file in (('planning', parcels, reconstruction.PLANNING_FILE),
                                   ('building', buildings, reconstruction.FACT_FILE)):
            state = progress.setdefault(name, {})
            if state.get('blockedUntil', 0) > now:
                continue
            try:
                # Recheck a bounded set of previous alerts after a restart or
                # repair, even if the next refresh of that parcel is weeks away.
                losses = state.get('ratingLosses', {})
                if losses:
                    stale = sorted(losses, key=lambda k: losses[k].get('checkedAt', 0))
                    for aid in stale[:5]:
                        subject = targets['planning'].get(aid)
                        if subject:
                            scope, _ = _rating(subject)
                            if scope and (scope == 'site' or scope == losses[aid].get('scope')):
                                del losses[aid]
                                continue
                        losses[aid]['checkedAt'] = now
                source = shared_data.cache_path(file)
                records = reconstruction._read(str(source), reconstruction._stamp(source))['records']
                key, due = pick(targets[name], records, now, not state.get('processed', 0) % 2)
                state.update(targets=len(targets[name]), dueBeforeRun=due, checkedAt=now)
                if key:
                    run_job(module, key, targets[name][key], state)
                state.pop('exception', None)
            except Exception as exc:
                state['exception'] = type(exc).__name__
                LOG.error('renewal refresh failed source=%s error=%s', name, type(exc).__name__)
            store.write_json_atomically(path, progress)


def _loop():
    while True:
        try:
            tick()
        except Exception as exc:
            LOG.error('renewal scheduler failed: %s', type(exc).__name__)
        time.sleep(INTERVAL)


def start():
    global _THREAD
    if shared_data.mode() != 'primary':
        return
    with START_LOCK:
        if _THREAD and _THREAD.is_alive():
            return
        _THREAD = threading.Thread(target=_loop, daemon=True, name='renewal-source-refresh')
        _THREAD.start()

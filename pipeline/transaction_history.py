"""Private monthly sale snapshots. Pricing reads only molit_transactions/*.json.

A snapshot is a previously observed response, not a list of valid contracts.
The current published month is the commit point. Events are derived from
committed observations, never from a download in progress.
"""
from collections import Counter, defaultdict
import datetime as dt
import gzip
import json
import math
import os
import re
import tempfile
import time

import shared_data

MONTH = re.compile(r"(presale_)?([0-9]{5})_([0-9]{4}(?:0[1-9]|1[0-2]))\.json")
FIELDS = frozenset("""
    apartment buildingDong legalDong jibun exclusiveArea floor dealDate
    dealAmountManwon dealAmountEok dealType estateAgentRegion cancellationDate
    cancellationType transactionKind isCanceled
""".split())


def cancelled(row):
    return bool(row.get("isCanceled") or str(row.get("cancellationDate") or "").strip()
                or str(row.get("cancellationType") or "").strip().upper() == "O")


def valid_sale(row, kind, month):
    try:
        date = dt.date.fromisoformat(row["dealDate"])
        area = float(row["exclusiveArea"])
        amount = float(row["dealAmountManwon"])
        return (date.isoformat()[:7].replace("-", "") == month
                and row.get("transactionKind", kind) == kind
                and bool(row["apartment"].strip())
                and math.isfinite(area) and area > 0
                and math.isfinite(amount) and amount > 0)
    except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
        return False


def validate(name, data):
    match = MONTH.fullmatch(name)
    if not match:
        raise ValueError("invalid sale filename")
    prefix, code, month = match.groups()
    kind = "presale" if prefix else "apartment"
    if (not isinstance(data, dict) or data.get("lawdCd") != code
            or data.get("dealYmd") != month or data.get("transactionKind", kind) != kind
            or not 0 < float(data.get("fetchedAt") or 0) < time.time() + 86400
            or not isinstance(data.get("items"), list)
            or not data.get("complete", len(data["items"]) < 1000)
            or not all(valid_sale(r, kind, month) for r in data["items"])):
        raise ValueError("invalid sale month " + name)


def folder(path):
    return path.parent / ".history-v1" / path.stem


def archive(path, previous, origin):
    """Called under the same district/month lock as the live writer."""
    shared_data.require_writer()
    if not MONTH.fullmatch(path.name):
        raise ValueError("invalid history path")
    directory = folder(path)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = directory / (str(float(previous["fetchedAt"])) + ".json.gz")
    if target.exists():
        if read_snapshot(target)["items"] != previous["items"]:
            raise ValueError("conflicting sale observations")
        return False
    raw = json.dumps(dict(previous, historyOrigin=origin), ensure_ascii=False,
                     separators=(",", ":"), allow_nan=False).encode()
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as temp:
        try:
            temp.write(gzip.compress(raw, compresslevel=3, mtime=0))
            temp.flush()
            os.fsync(temp.fileno())
            os.replace(temp.name, target)
            fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            if os.path.exists(temp.name):
                os.unlink(temp.name)
    return True


def read_snapshot(file):
    return json.loads(gzip.decompress(file.read_bytes()))


def preserve(path, next_items):
    if not path.is_file() or not MONTH.fullmatch(path.name):
        return
    try:
        previous = json.loads(path.read_bytes())
        validate(path.name, previous)
    except (ValueError, TypeError):
        # A damaged cache is not evidence of any transaction.
        return
    if previous["items"] == next_items:
        return previous.get("itemsSince") or previous["fetchedAt"]
    archive(path, previous, "primary")
    return None


def _anchor(row):
    # Never join different phases or parcels. The API has no immutable
    # transaction id. Even a unique price change is only a candidate.
    return tuple(str(row.get(k) or "").strip() for k in (
        "legalDong", "jibun", "apartment", "dealDate", "floor"
    )) + (float(row["exclusiveArea"]),)


def _same_site_changes(before, after):
    """One event per affected occurrence, retaining identical filings."""
    groups = defaultdict(lambda: ([], []))
    for i, rows in enumerate((before, after)):
        for row in rows:
            groups[_anchor(row)][i].append(row)
    for key, (old, new) in groups.items():
        if old == new:
            continue
        def building(row):
            return str(row.get("buildingDong") or "").strip()

        def compatible(a, b):
            return not building(a) or not building(b) or building(a) == building(b)

        def signature(row):
            return (row["dealAmountManwon"], cancelled(row), row.get("cancellationDate") or "",
                    row.get("dealType") or "", row.get("estateAgentRegion") or "")

        removed, added = list(old), list(new)
        # Reserve exact occurrences before considering missing building numbers.
        # Older files omitted buildingDong. Adding it is not a disposal.
        for exact in (True, False):
            for row in list(removed):
                match = next((r for r in added if signature(r) == signature(row)
                              and (building(r) == building(row) if exact else compatible(r, row))), None)
                if match is not None:
                    removed.remove(row)
                    added.remove(match)
                    if not exact:
                        yield "building_metadata", row, match

        for row in added:
            if not cancelled(row):
                continue
            candidates = [r for r in removed if r["dealAmountManwon"] == row["dealAmountManwon"]
                          and not cancelled(r) and compatible(r, row)]
            prior = candidates[0] if candidates and all(r == candidates[0] for r in candidates) else None
            if prior:
                removed.remove(prior)
            yield "cancelled", prior, row
        live = [row for row in added if not cancelled(row)]
        for row in removed:
            if cancelled(row):
                yield "cancel_record_removed", row, None
            elif (len(old) == len(new) == len(live) == 1 and all(key[:5])
                  and key[1] not in ("가-", "0", "-") and compatible(row, live[0])):
                yield "correction_candidate", row, live.pop()
            else:
                yield "source_missing", row, None
        for row in live:
            yield "added", None, row


def _filing(row):
    return (row.get("legalDong"), row["dealDate"], row.get("floor"),
            float(row["exclusiveArea"]), row["dealAmountManwon"], row.get("dealType"))


def changes(before, after):
    """Flag a possible relabeling for review. Never move a trade to a new site."""
    missing, added = [], []
    for event in _same_site_changes(before, after):
        status, old, new = event
        if status == "source_missing":
            missing.append(old)
        elif status == "added":
            added.append(new)
        else:
            yield event
    if not missing or not added:
        for old in missing:
            yield "source_missing", old, None
        for new in added:
            yield "added", None, new
        return
    prior = Counter(_filing(r) for r in before if not cancelled(r))
    current = Counter(_filing(r) for r in after if not cancelled(r))
    candidates = {_filing(row): row for row in added}
    matched = set()
    for old in missing:
        key = _filing(old)
        new = candidates.get(key)
        if new and all(key[:3]) and prior[key] == current[key] == 1:
            lot = old.get("jibun")
            same_lot = lot and lot not in ("가-", "0", "-") and lot == new.get("jibun")
            names = ["".join(r["apartment"].split()) for r in (old, new)]
            base = [re.sub(r"[(]?\d+단지[)]?$", "", n) for n in names]
            phase_added = (base[0] == base[1] and len(base[0]) >= 4
                           and (base[0] == names[0] or base[1] == names[1]))
            if names[0] == names[1] or same_lot or phase_added:
                matched.add(key)
                yield "correction_candidate", old, new
                continue
        # A matching filing at a different site or several possible pairs
        # are not proof of a deletion or a correction. Do not link them.
        yield ("ambiguous_change" if new else "source_missing"), old, None
    for new in added:
        if _filing(new) not in matched:
            yield "added", None, new


def correction_state(before, after, current):
    """Check the exact two reported versions, never guess an alternative price.

    A new building number may supplement a previously blank field. A known
    number is binding, including when the number itself changed. Metadata
    already present in a filing must agree with the latest normal response.
    """
    fields = ("apartment", "legalDong", "jibun", "dealDate", "exclusiveArea",
              "floor", "dealAmountManwon", "dealType", "estateAgentRegion")

    def matches(version, item):
        if any(str(version.get(k) or "").strip() != str(item.get(k) or "").strip()
               for k in fields):
            return False
        building = version.get("buildingDong")
        return not building or building == item.get("buildingDong")

    old, active, revoked = [], [], []
    for row in current:
        if cancelled(row):
            if matches(after, row):
                revoked.append(row)
            continue
        if matches(after, row):
            active.append(row)
        elif matches(before, row):
            old.append(row)

    if len(active) > 1 or (active and old):
        state = "ambiguous"
    elif active:
        state = "current"
    elif revoked:
        state = "cancelled"
    elif old:
        state = "original_only"
    else:
        state = "not_current"
    return dict(latestState=state, activeBefore=len(old), activeAfter=len(active),
                cancelledAfter=len(revoked))

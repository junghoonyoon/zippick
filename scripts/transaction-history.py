#!/usr/bin/env python3
"""Reconcile official sale months. Archives are never inputs to the search service.

audit [--replica-history --export previous.jsonl.gz] [--events changes.jsonl.gz]
import < previous.jsonl.gz    # primary only, never changes a current month
show presale_11230_202608.json [--name 이문아이파크자이]
confirm MONTH EVENT_ID --evidence REFERENCE    # after independent verification
"""
import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack
import datetime as dt
import gzip
import hashlib
import json
from pathlib import Path
import re
import sys
import time
from xml.etree.ElementTree import ParseError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import persistent_json_store as store
import shared_data
import transaction_history as history


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def write(file, data):
    if file:
        file.write(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n")


def previous_files(root):
    files = defaultdict(list)
    if not shared_data.read_only() or root.parent.parent != shared_data.MIRROR_ROOT.resolve() / "generations":
        raise ValueError("replica generations required")
    for directory in sorted(root.parent.parent.iterdir(), key=lambda p: p.name.startswith(".")):
        if directory == root.parent or not directory.is_dir() or directory.is_symlink():
            continue
        origin = "replica" if (directory / "source-manifest.json").is_file() else "unpublished"
        for path in (directory / "molit_transactions").glob("*.json"):
            if history.MONTH.fullmatch(path.name) and not path.is_symlink():
                files[path.name].append((path, origin))
    return files


def versions(path, current, files, counts):
    seen = {path.stat().st_ino}
    stamps = {}
    for old, origin in files:
        inode = old.stat().st_ino
        if inode in seen:
            continue
        seen.add(inode)
        try:
            data = json.loads(old.read_bytes())
            history.validate(path.name, data)
            if data.get("complete") is not True:
                raise ValueError("no completion marker")
        except (TypeError, ValueError):
            counts["invalid_" + origin] += 1
            continue
        if data["fetchedAt"] >= current["fetchedAt"]:
            counts["not_older"] += 1
            continue
        stamps.setdefault(data["fetchedAt"], (data, origin))
    for file in history.folder(path).glob("*.json.gz"):
        data = history.read_snapshot(file)
        history.validate(path.name, data)
        if data["fetchedAt"] < current["fetchedAt"]:
            stamps[data["fetchedAt"]] = data, data["historyOrigin"]
    return [stamps[t] for t in sorted(stamps)] + [(current, "active")]


def event_id(name, previous, old, new):
    # Re-fetching an unchanged current month can change its timestamp.
    raw = json.dumps([name, previous, old, new], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def confirm(path, selected, evidence):
    shared_data.require_writer()
    if not re.fullmatch("[a-f0-9]{64}", selected) or not 1 <= len(evidence.strip()) <= 200:
        raise ValueError("invalid event or evidence reference")
    with store.exclusive_file_lock(path):
        current = json.loads(path.read_bytes())
        history.validate(path.name, current)
        seq = versions(path, current, [], Counter())
        for (before, _), (after, _) in zip(seq, seq[1:]):
            for status, old, new in history.changes(before["items"], after["items"]):
                if status != "correction_candidate" or selected != event_id(
                        path.name, before["fetchedAt"], old, new):
                    continue
                state = history.correction_state(old, new, current["items"])
                if state["latestState"] != "current":
                    raise ValueError("replacement is no longer unique and active")
                target = history.folder(path) / (selected + ".review")
                if target.exists():
                    raise ValueError("correction already confirmed")
                store.write_json_atomically(target, dict(confirmedAt=now(), evidence=evidence))
                return
    raise ValueError("unknown correction candidate")


def inspect(path, sequence, events, export, lookup=None):
    counts = Counter()
    missing = Counter()
    latest = None

    def filing(row):
        # Report coexistence, not the identity of an individual contract.
        # Older data may have no building number.
        return tuple(row.get(k) for k in ("legalDong", "jibun", "apartment", "dealDate",
                                          "exclusiveArea", "floor", "dealAmountManwon"))

    for (before, origin), (after, next_origin) in zip(sequence, sequence[1:]):
        if before["items"] == after["items"]:
            continue
        if export:
            write(export, [path.name, origin, before])
        counts["archivedMonths"] += 1
        for status, old, new in history.changes(before["items"], after["items"]):
            if lookup and lookup not in (old or new)["apartment"].replace(" ", ""):
                continue
            extra = {}
            if status == "correction_candidate":
                extra["changedFields"] = [field for field in sorted(history.FIELDS)
                                          if old.get(field) != new.get(field)]
                key = event_id(path.name, before["fetchedAt"], old, new)
                extra["eventId"] = key
                extra.update(history.correction_state(old, new, sequence[-1][0]["items"]))
                counts["correction_" + extra["latestState"]] += 1
                file = history.folder(path) / (key + ".review")
                if file.exists():
                    extra["review"] = json.loads(file.read_bytes())
                    status = "corrected"
            if status == "source_missing":
                if latest is None:
                    latest = defaultdict(Counter)
                    for row in sequence[-1][0]["items"]:
                        latest[filing(row)]["cancelled" if history.cancelled(row) else "reported"] += 1
                same = latest[filing(old)]
                state = ("sameTermsReported" if same["reported"] else
                         "onlyCancelled" if same["cancelled"] else "absentNow")
                extra.update(latestState=state, currentOccurrences=same)
                counts[state] += 1
            if status in ("source_missing", "added"):
                key = json.dumps(old or new, sort_keys=True, ensure_ascii=False)
                if status == "source_missing":
                    missing[key] += 1
                elif missing[key]:
                    status = "reappeared"
                    missing[key] -= 1
            counts[status] += 1
            if status == "building_metadata":
                continue
            write(events, dict(file=path.name, status=status, origin=origin, nextOrigin=next_origin, **extra,
                               previousAt=before["fetchedAt"], observedAt=after.get("itemsSince", after["fetchedAt"]),
                               before=old, after=new))
    return counts


def audit(root, args):
    counts = Counter()
    files = previous_files(root) if args.replica_history else {}
    summary = dict(start=now(), counts=counts, errors=[], months={}, revision=shared_data.data_revision())
    with ExitStack() as stack:
        def output(path):
            return stack.enter_context(gzip.open(path, "xt", encoding="utf-8", compresslevel=3)) if path else None
        events, export = output(args.events), output(args.export)
        for path in sorted(root.glob("*.json")):
            if not history.MONTH.fullmatch(path.name):
                continue
            counts["files"] += 1
            try:
                current = json.loads(path.read_bytes())
                history.validate(path.name, current)
                seq = versions(path, current, files.get(path.name, ()), counts)
                detail = inspect(path, seq, events, export)
                detail["rows"] = len(current["items"])
                detail["cancelledNow"] = sum(map(history.cancelled, current["items"]))
                detail["priorSnapshots"] = len(seq) - 1
                detail["compared"] = int(len(seq) > 1)
                counts.update(detail)
                summary["months"][path.name] = detail
            except (OSError, ValueError, TypeError, KeyError) as e:
                summary["errors"].append([path.name, str(e)[:120]])
    if root != shared_data.cache_path("molit_transactions").resolve(strict=True):
        raise RuntimeError("source switched during audit")
    summary["end"] = now()
    print(json.dumps(summary, ensure_ascii=False))
    return int(bool(summary["errors"]))


def restore(root):
    shared_data.require_writer()
    counts = Counter()
    start = now()
    with gzip.open(sys.stdin.buffer, "rt", encoding="utf-8") as src:
        for line in src:
            name, origin, data = json.loads(line)
            history.validate(name, data)
            if (origin not in ("unpublished", "replica") or data.get("complete") is not True
                    or set(data) - {"lawdCd", "dealYmd", "items", "transactionKind", "fetchedAt", "itemsSince", "complete"}
                    or any(set(r) - history.FIELDS for r in data["items"])):
                raise ValueError("unexpected snapshot fields")
            path = root / name
            with store.exclusive_file_lock(path):
                active = json.loads(path.read_bytes())
                history.validate(name, active)
                if data["fetchedAt"] >= active["fetchedAt"]:
                    raise ValueError("not a previous observation")
                saved = history.archive(path, data, origin)
                counts["stored" if saved else "existing"] += 1
    print(json.dumps(dict(start=start, end=now(), counts=counts)))


def verify_months(names):
    """Stream receipts so an interrupted official recheck can resume by filename."""
    shared_data.require_writer()
    if not isinstance(names, list) or not names or not all(
            isinstance(n, str) and history.MONTH.fullmatch(n) for n in names):
        raise ValueError("expected a list of sale month filenames")
    import molit_transactions as sales
    import requests

    started = now()
    names = list(dict.fromkeys(names))
    counts = Counter()
    for i, name in enumerate(names):
        if i:
            time.sleep(0.4)
        stop = False
        for attempt in range(2):
            try:
                changed = sales.verify_sale_month(name)
                result = "updated" if changed else "unchanged"
                break
            except sales.OfficialTransactionError as exc:
                result = "error_" + exc.code
                stop = exc.code not in ("changing_total", "incomplete_pages", "invalid_records")
                break
            except requests.RequestException as exc:
                code = getattr(getattr(exc, "response", None), "status_code", None)
                result = "error_" + str(code or type(exc).__name__)
                stop = code in (401, 403, 429)
                if stop or attempt:
                    break
                time.sleep(2)
            except (OSError, ValueError, ParseError) as exc:
                result = "error_" + type(exc).__name__
                break
        counts[result] += 1
        print(json.dumps(dict(file=name, status=result, checkedAt=now())), flush=True)
        if stop:
            break
    print(json.dumps(dict(start=started, end=now(), files=len(names), counts=counts,
                          pending=len(names)-sum(counts.values()))))
    return int(counts["updated"] + counts["unchanged"] != len(names))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="cmd", required=True)
    scan = commands.add_parser("audit")
    scan.add_argument("--replica-history", action="store_true")
    scan.add_argument("--export")
    scan.add_argument("--events")
    commands.add_parser("import")
    commands.add_parser("verify-months")
    review = commands.add_parser("confirm")
    review.add_argument("month")
    review.add_argument("event_id")
    review.add_argument("--evidence", required=True)
    show = commands.add_parser("show")
    show.add_argument("month")
    show.add_argument("--name", default="")
    args = parser.parse_args()
    root = shared_data.cache_path("molit_transactions").resolve(strict=True)
    if args.cmd == "verify-months":
        return verify_months(json.load(sys.stdin))
    if args.cmd == "import":
        return restore(root)
    if args.cmd == "audit":
        if args.export and not args.replica_history:
            parser.error("export requires replica history")
        return audit(root, args)
    if not history.MONTH.fullmatch(args.month):
        parser.error("expected a sale month filename")
    path = root / args.month
    if args.cmd == "confirm":
        return confirm(path, args.event_id, args.evidence)
    current = json.loads(path.read_bytes())
    history.validate(path.name, current)
    seq = versions(path, current, [], Counter())
    inspect(path, seq, sys.stdout, None, args.name.replace(" ", ""))


if __name__ == "__main__":
    sys.exit(main())

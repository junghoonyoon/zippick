#!/usr/bin/env python3
"""Read-only reconciliation of November 2026 price leaders.

Run .venv/bin/python -B scripts/audit-leader-rankings.py > /tmp/leaders.json
in a fresh process. Does not refresh the mirror, write caches or make API calls.
A zero exit code means the checks ran without loader / ranking errors. Inspect
source, coverage and groups separately for availability and unresolved trades.
Group keys are [district code, feed, legal dong, parcel, raw name, area].
Source references are [YYYYMM, zero-based item index] within the code/feed.
"""
from collections import Counter, defaultdict
from datetime import date
import json
from pathlib import Path
from statistics import median
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
import apartment_identity as identity
import apartment_transaction_addresses as addresses
import apartment_leaders as leaders
import molit_transactions as sales
import real_estate_search as search
import shared_data

REFERENCE = "2026-11"
MONTHS = ("202512",) + tuple(f"2026{n:02}" for n in range(1, 12))
BUCKETS = {84: "70-89", 59: "50-69"}
REVIEW = ROOT / "tests" / "fixtures" / "leader_trade_review_202611.json"
LIMIT = 20


def review_keys():
    keys = [tuple(key) for key in json.loads(REVIEW.read_text(encoding="utf-8"))]
    if len(keys) != 307 or len(set(keys)) != len(keys):
        raise ValueError("Expected the original 307 unique review keys")
    return keys


def presale_review_keys():
    path = REVIEW.with_name("leader_presale_review_202611.json")
    keys = [tuple(k) for k in json.loads(path.read_text(encoding="utf-8"))]
    if len(keys) != 29 or len(set(keys)) != 29 or any(k[1] != "presale" for k in keys):
        raise ValueError("Expected 29 presale review keys")
    return keys


def target_area(item):
    """Check the source independently of the ranker's market/area filters."""
    when = str(item.get("dealDate") or "")[:10]
    if not "2025-12-01" <= when <= "2026-11-30":
        return None
    date.fromisoformat(when)
    area = int(float(item["exclusiveArea"]))
    if (area not in BUCKETS or (item.get("dealAmountManwon") or 0) <= 0
            or item.get("isCanceled") or str(item.get("cancellationDate") or "").strip()
            or str(item.get("cancellationType") or "").strip().upper() == "O"
            or sales.compact(item.get("dealType")) == sales.compact("직거래")):
        return None
    return area


def trade_key(code, kind, item, area):
    group = (code, kind, item["legalDong"], item["jibun"], item["apartment"], area)
    # The feed can repeat one transaction. Use the same within-group identity
    # as the original review, keeping the exact (unrounded) area and price.
    return group, (item["dealDate"], item["exclusiveArea"], item["floor"], item["dealAmountManwon"])


def read_source(root, codes, errors, trace):
    """Use even unrequested code/month files, e.g. a newly split district."""
    for path in root.glob("*_20*.json"):
        if path.stem[-6:] in MONTHS and not path.name.startswith("rent_"):
            codes.add(path.stem[-12:-7])
    groups = defaultdict(dict)
    coverage = []
    for code in sorted(codes):
        for kind in ("apartment", "presale"):
            entry = dict(code=code, kind=kind, missing=[], invalid=[], empty=[], rows={}, repeated=0)
            for month in MONTHS:
                path = sales._cache_path(code, month, kind)
                if not path.is_file():
                    entry["missing"].append(month)
                    continue
                rows = sales._read_cached_month(code, month, allow_stale=True, transaction_kind=kind)
                if rows is None:
                    entry["invalid"].append(month)
                    continue
                entry["rows"][month] = len(rows)
                if not rows:
                    entry["empty"].append(month)
                for index, item in enumerate(rows):
                    try:
                        if (item.get("transactionKind", kind) != kind
                                or item["dealDate"][:7].replace("-", "") != month):
                            raise ValueError("file and transaction disagree")
                        area = target_area(item)
                        if not area:
                            continue
                        group, key = trade_key(code, kind, item, area)
                    except (ValueError, KeyError, TypeError) as exc:
                        errors.append(["invalidRow", path.name, index, str(exc)])
                        continue
                    if key in groups[group]:
                        entry["repeated"] += 1
                    else:
                        groups[group][key] = (month, index)
                        if kind == "presale" and (group, key) not in trace.matches:
                            trace.check_sales_only(group, key, item)
            coverage.append(entry)
    return groups, coverage


def owner(entity):
    return {"leaderId": leaders._entity_id(entity), "name": identity.lookup_name(entity),
            "district": entity["district"], "apartmentId": entity.get("apartmentId", ""),
            "legalDong": entity.get("legalDong"), "jibun": identity.entity_parcel(entity),
            "lawdCd": entity.get("lawdCd")}


class Trace:
    """Observe actual cache-only calls, including the matches before feed selection."""
    def __init__(self, errors):
        self.errors = errors
        self.requested = set()
        self.no_source = []
        self.matches = defaultdict(set)
        self.loader_matches = defaultdict(set)
        self.other_feed = defaultdict(list)
        self.sales_only = defaultdict(list)
        self.single_feed = defaultdict(list)
        self.owners = {}
        self.read_month = sales._read_cached_month
        self.match = sales._matching_transactions
        self.load = sales.transactions_for_apartment_cached
        self.source_rows = sales.source_rows_for_entity

    def month(self, lawd_cd, deal_ymd, allow_stale=False, transaction_kind="apartment"):
        rows = self.read_month(lawd_cd, deal_ymd, allow_stale, transaction_kind)
        if deal_ymd not in MONTHS:
            return rows
        self.requested.add((lawd_cd, transaction_kind))
        # Files carry district codes, individual transactions do not. Tag
        # in-memory copies only. The matcher may copy a corrected address.
        if rows is not None:
            return [dict(row, _auditFile=(lawd_cd, transaction_kind)) for row in rows]

    def rows(self, entity, *args, **kwargs):
        rows = self.source_rows(entity, *args, **kwargs)
        self.registers = rows
        if not rows:
            self.no_source.append(owner(entity))
        return rows

    def observe(self, *args, **kwargs):
        rows = self.match(*args, **kwargs)
        self.before.extend(rows)
        return rows

    def loader(self, *args, **kwargs):
        info = owner(kwargs["entity"])
        uid = info["leaderId"]
        self.owners[uid] = info
        self.before = []
        self.registers = []
        try:
            rows = self.load(*args, **kwargs)
            selected = set()
            for item in rows:
                if area := target_area(item):
                    key = trade_key(*item["_auditFile"], item, area)
                    if key in selected:
                        self.errors.append(["repeatedAssignment", uid, key])
                    selected.add(key)
                    self.loader_matches[key].add(uid)
            if rows and info["apartmentId"] and sales._transaction_kinds_for_apartment(
                    info["name"], info["district"], kwargs["entity"]) == ("apartment",):
                self.record_sales(info, rows)
            for item in self.before:
                if area := target_area(item):
                    key = trade_key(*item["_auditFile"], item, area)
                    if key not in selected and rows:
                        chosen_kind = rows[0].get("transactionKind")
                        if chosen_kind != key[0][1]:
                            self.other_feed[key].append(dict(
                                leaderId=uid, selectedKind=chosen_kind,
                                selectedLatest=sales._latest_trade_date(rows)))
            return rows
        except Exception as exc:
            self.errors.append(["loader", info, type(exc).__name__, str(exc)])
            raise

    def record_sales(self, info, rows):
        """Record positive completed sales for this exact register, any size."""
        actual = [r for r in rows if r.get("transactionKind") == "apartment"
                  and (r.get("dealAmountManwon") or 0) > 0 and not r.get("isCanceled")
                  and sales._is_market_transaction(r)]
        if not actual:
            return
        counts = Counter(int(r["exclusiveArea"]) for r in actual
                         if "2026-06-01" <= r["dealDate"] <= "2026-11-30")
        latest = sales._latest_trade_date(actual)
        for row in addresses.trade_rows(self.registers):
            if row.get("단지고유번호") != info["apartmentId"]:
                continue
            dong = sales._legal_dong_leaf(sales._source_legal_dong(row))
            lot = identity.parcel_key(sales._source_jibun(row))
            if dong and lot:
                for code in sales.related_lawd_codes(sales._row_lawd_cd(row)):
                    self.sales_only[code, dong, lot].append((info, row, counts, latest))

    def check_sales_only(self, group, key, item):
        """Identify an unqueried presale feed, without adding it to the price."""
        code, _, dong, lot, name, area = group
        candidates = self.sales_only.get((code, sales._legal_dong_leaf(dong), identity.parcel_key(lot)), ())
        for info, row, counts, latest in candidates:
            names = [info["name"], *sales._row_name_values(row), *(row.get("거래명") or "").split("|")]
            if sales.compact(name) not in {sales.compact(s) for s in names if s}:
                continue
            if not sales._matches_transaction(row, item, info["name"]):
                continue
            self.single_feed[group, key].append(dict(
                salesOnly=info, latestSale=latest, allAreaSales6m=sum(counts.values()),
                sameAreaSales6m=counts[area], sameAreaEligible=counts[area] >= 2))

    def pairs(self, entities):
        with (patch.object(sales, "_read_cached_month", self.month),
              patch.object(sales, "_matching_transactions", self.observe),
              patch.object(sales, "source_rows_for_entity", self.rows),
              patch.object(sales, "transactions_for_apartment_cached", self.loader)):
            return leaders._load_transactions(entities, REFERENCE, cache_only=True)

    def ranking_pairs(self, pairs):
        # Keep the ungrouped loader output as a separate diagnostic. Reviewed
        # joint filings may be visible in two searches but ranked just once.
        ranking = list(leaders._ranking_pairs(pairs))
        for entity, rows in ranking:
            uid = leaders._entity_id(entity)
            if entity.get("rankingScope"):
                self.owners[uid] = dict(owner(entity), scope=entity["rankingScope"]["id"])
            for item in rows:
                if area := target_area(item):
                    key = trade_key(*item["_auditFile"], item, area)
                    if key not in self.loader_matches:
                        self.errors.append(["notLoaded", uid, key])
                    self.matches[key].add(uid)
        return ranking


def rank_check(sido, district, pairs, ranking, area, errors):
    # Also inspect qualified rows below the API's display limit, using
    # the same scored metrics without loading the region a second time.
    rank_category = leaders._rank_category
    ranked = []

    def capture(metrics, category, limit):
        if category == "price":
            ranked.extend(rank_category(metrics, category, len(metrics)))
        return rank_category(metrics, category, limit)

    with patch.object(leaders, "_rank_category", capture):
        payload = leaders.calculate_rankings_from_pairs(
            sido, district, pairs, BUCKETS[area], REFERENCE, limit=LIMIT)
    expected = []
    for entity, rows in ranking:
        annual = [row for row in rows if target_area(row) == area]
        recent = [row for row in annual if row["dealDate"] >= "2026-06-01"]
        selected = recent if len(recent) >= 2 else annual
        if len(selected) >= 2:
            expected.append([median(row["dealAmountManwon"] for row in selected),
                             len(selected), identity.lookup_name(entity), leaders._entity_id(entity),
                             entity.get("apartmentId") or "", len(recent), len(annual),
                             6 if len(recent) >= 2 else 12, len(recent) < 2])
    # Confidence increases monotonically with count, so the same tie break
    # follows from count and name without calling the production sorter.
    expected.sort(key=lambda row: (-row[0], -row[1], row[2]))
    listed = payload["rankings"]["price"]
    actual = [[r["leaderPrice"], r["rankingTransactionCount"], r["apartmentName"],
               r["leaderId"], r["apartmentId"], r["leaderPriceTransactionCount6m"],
               r["leaderPriceTransactionCount12m"], r["priceLookbackMonths"],
               r["leaderPriceFallback"]] for r in ranked]
    if (payload["leaderPriceFallbackComplexCount"] != sum(row[-1] for row in expected)
            or any(f"최근 {r['priceLookbackMonths']}개월 전용 {area}㎡" not in r["leaderPriceBasisLabel"]
                   for r in ranked)):
        errors.append(["window", sido, district, area])
    count = payload["leaderPriceEligibleComplexCount"]
    if (count != len(expected) or actual != expected or listed != ranked[:LIMIT]
            or [r["rank"] for r in ranked] != list(range(1, len(ranked) + 1))):
        errors.append(["rank", sido, district, area, count, len(expected), actual, expected])
    return {"eligible": count, "fallback": payload["leaderPriceFallbackComplexCount"],
            "items": [row[:3] for row in actual[:LIMIT]]}


def rental_index():
    """A public housing brand alone is not evidence that a complex is rental-only."""
    result = defaultdict(list)
    for row in sales._source_row_index()[0]:
        if not search._is_rental_row(row):
            continue
        fields = [*sales._row_name_values(row), row.get("상태")]
        labels = [s for s in fields if s and any(word in s for word in ("임대", "행복주택", "장기전세", "공공전세", "사회주택"))]
        if not labels:
            continue
        for code in sales.related_lawd_codes(sales._row_lawd_cd(row)):
            dong = sales._legal_dong_leaf(sales._source_legal_dong(row))
            lot = identity.parcel_key(sales._source_jibun(row))
            for name in {sales.compact(s) for s in sales._row_name_values(row) if s}:
                if dong and lot and name:
                    result[code, dong, lot, name].append(dict(
                        apartmentId=row.get("단지고유번호"), labels=sorted(set(labels))))
    return result


def assess(group, trades, trace, rentals):
    ids = set()
    missing, duplicates, evidence = [], [], []
    for key, ref in trades.items():
        assigned = trace.matches.get((group, key), set())
        loaded = trace.loader_matches.get((group, key), set())
        if loaded and loaded != assigned:
            evidence.append(dict(ref=ref, loaderOwners=sorted(loaded), rankingOwners=sorted(assigned)))
        ids.update(assigned)
        if not assigned:
            missing.append(ref)
            if alternates := trace.other_feed.get((group, key)):
                evidence.append(dict(ref=ref, alternateFeed=alternates))
            elif sales_only := trace.single_feed.get((group, key)):
                evidence.append(dict(ref=ref, singleFeed=sales_only))
        elif len(assigned) > 1:
            duplicates.append(dict(ref=ref, owners=sorted(assigned)))
    if not trades:
        status = "absent"
    elif duplicates:
        status = "duplicate"
    elif ids and missing:
        status = "partial"
    elif len(ids) > 1:
        status = "split"
    elif ids:
        status = "linked"
    elif all((group, key) in trace.single_feed for key in trades):
        status = "singleFeed"
    elif all((group, key) in trace.other_feed for key in trades):
        status = "alternateFeed"
    else:
        status = "unlinked"
        code, _, dong, lot, name, _ = group
        rental = rentals.get((code, sales._legal_dong_leaf(dong), identity.parcel_key(lot), sales.compact(name)))
        if rental:
            status = "rentalFlag"
            evidence.append(dict(excludedRegister=rental))
    return dict(key=group, status=status, trades=len(trades), linked=len(trades)-len(missing),
                missing=missing, duplicates=duplicates, owners=[trace.owners[i] for i in sorted(ids)],
                evidence=evidence)


def audit():
    state = shared_data.status()
    if state["status"] in {"unavailable", "isolated"}:
        raise RuntimeError("A validated shared source is required")
    root = shared_data.cache_path("molit_transactions").resolve(strict=True)
    if sales.TRANSACTION_CACHE_DIR.resolve() != root:
        raise RuntimeError("The loader and audit must read the same source")
    keys = review_keys()
    regions = [(r["sido"], sig) for r in leaders.leader_regions() for sig in r["sigungu"]]
    errors = []
    trace = Trace(errors)
    ranks = {}
    codes = {k[0] for k in keys}
    for sido, district in regions:
        entities = leaders.matching_entities(sido, district)
        codes.update(c for e in entities for c in sales.related_lawd_codes(e.get("lawdCd")))
        pairs = trace.pairs(entities)
        ranking = trace.ranking_pairs(pairs)
        for area in BUCKETS:
            ranks[f"{sido} {district} {area}"] = rank_check(sido, district, pairs, ranking, area, errors)
    raw, coverage = read_source(root, codes, errors, trace)
    if shared_data.cache_path("molit_transactions").resolve(strict=True) != root:
        raise RuntimeError("Shared source changed during audit. Run again against a single revision.")
    for entry in coverage:
        entry["requested"] = (entry["code"], entry["kind"]) in trace.requested
    for group, key in trace.loader_matches:
        if key not in raw.get(group, {}):
            errors.append(["notInSource", group, key])
    rentals = rental_index()
    groups = {group: assess(group, trades, trace, rentals) for group, trades in sorted(raw.items())}
    review = [groups.get(group) or assess(group, {}, trace, rentals) for group in keys]
    presales = [groups.get(k) or assess(k, {}, trace, rentals) for k in presale_review_keys()]
    for group in presales:
        if group["status"] not in {"linked", "singleFeed", "alternateFeed"}:
            errors.append(["presaleReview", group["key"], group["status"]])
    for group in groups.values():
        if group["duplicates"]:
            errors.append(["duplicateAssignment", group["key"]])
    summary = dict(presaleReview=Counter(g["status"] for g in presales), regions=len(regions), cases=len(ranks),
                   entities=sum("scope" not in info for info in trace.owners.values()),
                   jointFilings=sum("scope" in info for info in trace.owners.values()),
                   loaderDuplicates=sum(len(owners) > 1 for owners in trace.loader_matches.values()),
                   noSource=len(trace.no_source), errors=len(errors),
                   eligible=sum(r["eligible"] for r in ranks.values()),
                   listed=sum(len(r["items"]) for r in ranks.values()),
                   empty=[k for k, r in ranks.items() if not r["items"]],
                   review=Counter(g["status"] for g in review),
                   allGroups=Counter(g["status"] for g in groups.values()),
                   atLeastTwo=Counter(g["status"] for g in groups.values() if g["trades"] >= 2),
                   trades=sum(g["trades"] for g in groups.values()),
                   repeated=sum(c["repeated"] for c in coverage),
                   missing=sum(len(g["missing"]) for g in groups.values()),
                   duplicateAssignments=sum(len(g["duplicates"]) for g in groups.values()))
    return dict(summary=summary, source=state, coverage=coverage, ranks=ranks, errors=errors,
                noSource=trace.no_source, review=review, presaleReview=presales, groups=list(groups.values()))


if __name__ == "__main__":
    result = audit()
    print(json.dumps(result, ensure_ascii=False))
    print(json.dumps(result["summary"], ensure_ascii=False), file=sys.stderr)
    raise SystemExit(int(bool(result["errors"])))

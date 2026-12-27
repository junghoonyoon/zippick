#!/usr/bin/env python3
"""Read-only check for sales assigned to more than one apartment register."""
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import apartment_identity as identity
import molit_transactions as sales
import real_estate_search as search
import shared_data


def reviewed_group(matches):
    scopes = [sales.transaction_scope_for_entity(entity) or {} for entity in matches]
    ids = {entity["apartmentId"] for entity in matches}
    return all(scope.get("id") and scope["id"] == scopes[0]["id"]
               and scope.get("allowUnnumberedTransactions")
               and ids == set(scope["memberApartmentIds"]) for scope in scopes)


def audit():
    state = shared_data.status()
    root = shared_data.cache_path("molit_transactions").resolve()
    months = sales._deal_months(24)
    parcels = defaultdict(lambda: defaultdict(list))
    for e in search.CATALOGUE_BY_ID.values():
        if e["legalDong"] and e["jibun"] and e["lawdCd"]:
            parcels[e["lawdCd"]][e["legalDong"], identity.entity_parcel(e)].append(e)
    counts = Counter(unique=0, reviewedGroup=0, conflict=0, unassigned=0)
    review = Counter()
    missing = []
    for code, lots in parcels.items():
        targets = {
            lot: [(e, sales.source_rows_for_entity(e)) for e in entities]
            for lot, entities in lots.items()
            if len(entities) > 1 or any(e.get("displayName") for e in entities)
        }
        if not targets:
            continue
        counts["lots"] += len(targets)
        for month in months:
            path = root / f"{code}_{month}.json"
            if not path.is_file():
                missing.append(path.name)
                continue
            counts["files"] += 1
            for item in json.loads(path.read_text(encoding="utf-8"))["items"]:
                key = (item["legalDong"], identity.parcel_key(item["jibun"]))
                if key not in targets:
                    continue
                matched = [e for e, rows in targets[key] if any(
                    sales._matches_transaction(row, item, identity.lookup_name(e)) for row in rows)]
                if len(matched) == 1:
                    counts["unique"] += 1
                elif matched and reviewed_group(matched):
                    counts["reviewedGroup"] += 1
                else:
                    status = "conflict" if matched else "unassigned"
                    counts[status] += 1
                    review[(status, code, *key, item["apartment"])] += 1
    return {
        "source": state["status"], "revision": state.get("revision"),
        "months": sorted(months), "counts": dict(counts), "missingFiles": missing,
        "review": [dict(status=s, lawdCd=code, legalDong=dong, jibun=lot, apartment=name, records=n)
                   for (s, code, dong, lot, name), n in review.most_common()],
    }


if __name__ == "__main__":
    result = audit()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(int(bool(result["counts"]["conflict"] or result["counts"]["unassigned"] or result["missingFiles"]
                              or not result["counts"].get("unique") or result["source"] in ("unavailable", "stale"))))

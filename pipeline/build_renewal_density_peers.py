"""Build the compact comparable-apartment index from a verified register census."""
import argparse
from collections import defaultdict
import datetime as dt
import gzip
import json
from pathlib import Path

from renewal_regulatory_assessment import _facts, _same, approval_year, number, peer_region


def build(census, as_of):
    provinces = defaultdict(list)
    land_per_household = {}
    seen = set()
    with gzip.open(census, "rt", encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            entity, model = row["entity"], row["model"]
            apt_id = str(entity.get("apartmentId") or "")
            identity = model.get("identity") or {}
            if (not apt_id or apt_id in seen or entity.get("aggregate")
                    or not str(entity.get("category") or "").endswith("아파트") or not _same(identity, entity)):
                continue
            province, area = peer_region(entity)
            year = approval_year(entity, model.get("profile") or {})
            households = number(entity.get("households"))
            observed, _ = _facts(model)
            far, coverage = observed.get("floorAreaRatio"), observed.get("buildingCoverageRatio")
            if not all((province, area, year, households, far, coverage)) or year > as_of.year:
                continue
            seen.add(apt_id)
            provinces[province].append([apt_id, area, year, int(households), far, coverage])
            land = observed.get("landAreaSqm")
            if land and observed.get("households") == households and not model["profile"].get("householdScopeDiffers"):
                land_per_household[apt_id] = round(land / households, 2)
    return {"version": "renewal-density-peers-v1", "asOf": as_of.isoformat(),
            "provinces": {province: sorted(rows) for province, rows in sorted(provinces.items())},
            "landPerHousehold": land_per_household}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("census", type=Path)
    parser.add_argument("as_of", type=dt.date.fromisoformat)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    snapshot = build(args.census, args.as_of)
    args.output.write_text(json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")

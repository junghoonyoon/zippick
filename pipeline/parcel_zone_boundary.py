"""Match cadastral plots to current zoning boundaries without inferring site capacity."""

import datetime as dt
from functools import lru_cache
import gzip
import json
from pathlib import Path

PATH = Path(__file__).resolve().parents[1] / "data/representative_parcel_zone_boundaries.json.gz"
ZONING_SOURCE = "https://www.eum.go.kr/web/op/sv/svItemDet.jsp?dataCd=004&dataTypeCd=SHP"
CADASTRE_SOURCE = "https://www.data.go.kr/data/15045882/fileData.do"


def revision():
    try:
        stat = PATH.stat()
        return stat.st_mtime_ns, stat.st_size
    except OSError:
        return None


@lru_cache(maxsize=2)
def _load(token):
    if token is not None:
        try:
            with gzip.open(PATH, "rt", encoding="utf-8") as stream:
                data = json.load(stream)
            if data["version"] == "parcel-zone-boundary-v1":
                return data
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return {}


def compare(pnu, current_zones, day):
    data = _load(revision())
    row = data.get("areas", {}).get(pnu)
    if not row or not all(0 <= (day - dt.date.fromisoformat(data[k])).days <= 180
                          for k in ("zoningAsOf", "cadastreAsOf")):
        return {"status": "boundary_missing"}
    area, covered, all_areas = row
    if covered < area * .99 or sum(all_areas.values()) - covered > area * .01:
        return {"status": "boundary_uncertain"}
    # Ignore tiny contacts caused by independently digitized boundaries.
    # Keep smaller intersections when the parcel record lists the same zone.
    measured = {zone: size for zone, size in all_areas.items()
                if size >= (2 if zone in current_zones else max(10, area * .001))}
    if not measured:
        return {"status": "boundary_uncertain"}
    match = set(measured) == set(current_zones)
    return {"status": ("matched_mixed" if len(measured) > 1 else "matched_single") if match else "source_difference",
            "parcelAreaSqm": area, "coveredSqm": covered, "zoneAreasSqm": measured,
            "zoningAsOf": data["zoningAsOf"], "cadastreAsOf": data["cadastreAsOf"]}

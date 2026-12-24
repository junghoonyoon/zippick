"""Retry missing public parcel records without writing the shared fact store."""
import argparse
import datetime as dt
import gzip
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time

import collect_reconstruction_planning as collector
import building_register_identity
import process_runtime


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--entities", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--day", required=True)
    a = p.parse_args()
    day = dt.date.fromisoformat(a.day)
    entities = json.loads(a.entities.read_text())
    a.output.mkdir(exist_ok=True, parents=True)
    target = a.output / "parcel-research.json"
    result = json.loads(target.read_text()) if target.exists() else {"version": 1, "records": {}}
    stop = None
    for index, entity in enumerate(entities):
        key = str(entity["apartmentId"])
        if key in result["records"]:
            continue
        queried = building_register_identity.query_entity(entity, day=day)
        pnu = collector.reconstruction.parcel_pnu(queried)
        url = collector.SOURCE_URL + "?chk=0&isNoScr=script&mode=search&pnu=" + pnu + "&scale=&selGbn=umd"
        stamp = time.monotonic()
        try:
            response = process_runtime.run(["curl", "--fail", "--silent", "--show-error", "--location",
                                            "--max-time", "15", "--user-agent",
                                            "Zippick/1.0 public-land-use-reference", url],
                                           capture_output=True, check=True).stdout
            record = collector.parse_public_page(response, queried, day=day)
            parser = collector._PublicParcel()
            parser.feed(response.decode("cp949"))
            record["regulationLabels"] = list(dict.fromkeys(parser.labels))
            record["documentSha256"] = hashlib.sha256(response).hexdigest()
            record["status"] = "verified"
            raw_dir = a.output / "parcels"
            raw_dir.mkdir(exist_ok=True)
            with gzip.open(raw_dir / (key + ".html.gz"), "wb") as f:
                f.write(response)
            row = {"identity": {k: entity.get(k) for k in ("apartmentId", "province", "district", "legalDong", "jibun", "cortarNo")},
                   "queriedIdentity": {k: queried.get(k) for k in ("province", "district", "legalDong", "jibun", "cortarNo")},
                   "reference": record, "checkedAt": day.isoformat()}
        except collector.PlanningError as exc:
            row = {"status": "unverified", "reason": str(exc), "sourceUrl": url, "checkedAt": day.isoformat()}
        except Exception as exc:
            message = str(exc)[:180]
            row = {"status": "unverified", "reason": message, "sourceUrl": url, "checkedAt": day.isoformat()}
            if isinstance(exc, subprocess.CalledProcessError) and re.search(rb"(?:401|403|429)", exc.stderr or b""):
                stop = "provider_access_or_rate_limit"
        result["records"][key] = row
        result["checkedAt"] = day.isoformat()
        result["processed"] = len(result["records"])
        result["verified"] = sum(v.get("reference", {}).get("status") == "verified" for v in result["records"].values())
        result["stoppedReason"] = stop
        target.write_text(json.dumps(result, ensure_ascii=False, indent=2))
        if (index + 1) % 20 == 0 or index == 0:
            print(json.dumps({k: result[k] for k in ("processed", "verified", "stoppedReason")}), flush=True)
        if stop:
            break
        time.sleep(max(0, 1.0 - (time.monotonic() - stamp)))
    print(json.dumps({k: result.get(k) for k in ("processed", "verified", "stoppedReason")}), flush=True)


if __name__ == "__main__":
    main()

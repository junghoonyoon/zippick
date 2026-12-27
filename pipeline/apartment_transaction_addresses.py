"""Verified parcel changes between the apartment register and transaction feed.

Keep the original identity intact. Never infer a parcel change from a name alone.
Every mapping is tied to a source id, district code, legal dong and old parcel.
"""
import json
from functools import lru_cache
from pathlib import Path

import apartment_identity
import building_register_identity

PATH = Path(__file__).resolve().parents[1] / "data" / "apartment_transaction_addresses.json"


@lru_cache(maxsize=1)
def entries():
    return json.loads(PATH.read_text(encoding="utf-8")).get("entries", [])


def renamed_dong_matches(row, lawd_cd, legal_dong, parcel):
    """Require an official whole-dong rename and the same verified lot."""
    pnu = str(row.get("필지고유번호") or "")
    province = row.get("시도")
    dong = row.get("법정동") or row.get("읍면동")
    if not lawd_cd or not pnu or not dong or not parcel:
        return False
    if apartment_identity.parcel_key(row.get("지번")) != parcel:
        # Older block-address records can lack the register id. Only a reviewed
        # full parcel id plus its registered name can bridge that change.
        for entry in entries():
            if (entry.get("sourceParcelId") == pnu and entry.get("legalDong") == dong
                    and entry.get("lawdCd") == pnu[:5] and entry.get("sourceUrl") and entry.get("verifiedAt")
                    and entry.get("sourceJibun") == row.get("지번")
                    and entry.get("transactionJibun") == parcel
                    and entry.get("name") == row.get("대표단지명")
                    and (not row.get("단지고유번호") or row["단지고유번호"] == entry["apartmentId"])):
                province = entry["province"]
                break
        else:
            return False
    changes = building_register_identity.changes({
        "province": province, "cortarNo": pnu[:10], "legalDong": dong,
    })
    return any(change["toCode"][:5] == lawd_cd and change["toName"] == legal_dong
               and change["fromName"] != change["toName"] for change in changes)


def expand_source_rows(rows):
    expanded = []
    for row in rows:
        aliases = []
        physical = []
        for entry in entries():
            if not entry.get("sourceUrl") or not entry.get("verifiedAt"):
                continue
            if str(row.get("단지고유번호") or "") != entry.get("apartmentId"):
                continue
            code = str(row.get("필지고유번호") or row.get("법정동코드") or row.get("lawdCd") or "")[:5]
            legal_dong = str(row.get("법정동") or row.get("읍면동") or "").strip()
            if code != entry.get("lawdCd") or legal_dong != entry.get("legalDong"):
                continue
            if apartment_identity.parcel_key(row.get("지번")) != apartment_identity.parcel_key(entry.get("sourceJibun")):
                continue
            if not entry.get("transactionJibun"):
                continue
            alias = {
                **row,
                "법정동": entry.get("transactionLegalDong") or legal_dong,
                "지번": entry["transactionJibun"],
                "transactionAddressCorrection": dict(entry),
            }
            if entry.get("transactionKind"):
                # A presale filing address is not another physical parcel.
                # Keep it out of map and register identity resolution.
                if entry.get("transactionName") and (
                        row.get("거래명") or (
                            entry.get("transactionKind") == "apartment"
                            and entry.get("name") == row.get("대표단지명")
                            and entry["transactionJibun"] == entry["sourceJibun"]
                        )):
                    alias["거래명"] = entry["transactionName"]
                aliases.append(alias)
            else:
                physical.append(alias)
        expanded.append({**row, "transactionAliases": aliases} if aliases else row)
        expanded.extend(physical)
    return expanded


def trade_rows(rows):
    for row in rows:
        yield row
        yield from row.get("transactionAliases", ())

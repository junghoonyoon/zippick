"""Public display/search names, separate from register and station cache keys."""
from collections import Counter, defaultdict
import csv
from pathlib import Path
import re

import apartment_identity as identity

MANAGEMENT = Path(__file__).resolve().parents[1] / "data/apartment_management_names_202610.csv"

# Independently checked numbers where management uses an abbreviation.
REVIEWED = {
    # https://aptgin.com/home/popup/pp_danji/apt/am4466em0
    ("41287100007925", "일산동", "1069", 530): "후곡마을3단지현대",
    # https://kbland.kr/se/c/2687
    ("41287100050253", "탄현동", "1481", 642): "탄현마을4단지건영",
}

# Exact names on the MOLIT sale feed, checked against the original parcel
# and public-price name. No number is inferred from the building number.
SALE_NAMES = {
    ("41281100007849", "행신동", "983", "샘터주공2"): "샘터마을2",
    ("11350120008119", "상계동", "1310", "비콘드림힐아파트(301동)"): "비콘드림힐3",
}


# NAVER's Ho-gye dong list, checked against K-apt and the station-source
# parcel coordinates. The two 1053-4 sale registers share a single NAVER page.
# https://m.land.naver.com/complex/ajax/complexListByCortarNo?cortarNo=4117310400
# apartmentId -> (parcel, households, required K-apt phase, hscpNo)
HOGYE = {
    "41173100006741": ("1053-2", 480, "목련1단지", "1457"),
    "41173100006744": ("1052", 994, "목련2단지", "3015"),
    "41173100006743": ("1052-3", 902, "목련3단지", "3022"),
    "41173100050273": ("1052-5", 683, "목련5단지", "3023"),
    "41173100006740": ("1054-6", 440, "목련6단지", "1456"),
    "41173100050274": ("1054-8", 466, "목련7단지", "1459"),
    "41173100006738": ("1053-4", 258, "목련8단지", "3016"),
    "41173100006739": ("1053-4", 258, "목련8단지", "3016"),
    "41173100006742": ("1053-3", 578, "목련9단지", "1458"),
}


# Exact building groups checked against the 2026-09 building register titles
# (https://www.hub.go.kr/portal/opn/lps/idx-lgcpt-pvsn-srvc-list.do) and sale register names.
# REB building crosswalk (2026-08-31), keyed by 단지고유번호, not CSV order.
# https://www.data.go.kr/data/15106866/fileData.do
# Explicit building ranges in the sale feed must also agree with buildingDong.
BUILDINGS = {
    # REB 동정보 2026-08-31, 15106866. The names overlap at 만석동 122.
    "28140100005460": ("122", 624, "만석비치타운주공(106·108·110·111·113~115동)",
                       (106, 108, 110, 111, 113, 114, 115), ""),
    "28140100218616": ("122", 649, "만석비치타운(101~105·107·109·112동)",
                       (101, 102, 103, 104, 105, 107, 109, 112), ""),
    # id: (parcel, households, display label, building numbers, sale name)
    "41281100007808": ("948", 502, "별빛마을9단지(벽산)", range(901, 907), "별빛마을9단지(901동에서906동)"),
    "41281100007811": ("948", 502, "별빛마을9단지(코오롱)", range(907, 913), "별빛마을9단지(907동에서912동)"),
    "41281100007812": ("948", 502, "별빛마을9단지(한일)", range(913, 919), "별빛마을9단지(913동에서918동)"),
    "41281100007807": ("948", 502, "별빛마을9단지(기산)", range(919, 925), "별빛마을9단지(기산)"),
    "11440120412603": ("479", 306, "공덕SK리더스뷰(101~103동)", range(101, 104), ""),
    "11440120412604": ("479", 166, "공덕SK리더스뷰(201~202동)", range(201, 203), ""),
    "41281100007862": ("958", 458, "햇빛마을24단지(동신)", range(2401, 2408), "햇빛마을"),
    "41281100007866": ("958", 458, "햇빛마을24단지(일신)", range(2411, 2418), "일신건영아파트(햇빛마을)"),
    "41281100007810": ("953", 568, "별빛마을7단지(701~708동)", range(701, 709), ""),
    "41281100007813": ("953", 568, "별빛마을7단지(711~718동)", range(711, 719), ""),
    "28177120095493": ("1614", 961, "주안더월드스테이트1단지(112~123동)", range(112, 124),
                       "월드스테이트(112~123)"),
    "28177120095494": ("1614", 1696, "주안더월드스테이트1단지(101~111동·124~132동)",
                       (*range(101, 112), *range(124, 133)), "월드스테이트(101~111,124~132)"),
    "28177120095495": ("1614", 503, "주안더월드스테이트2단지(201~205동)", range(201, 206),
                       "월드스테이트(201~205)"),
}


def _management_name(entity, parcel, records):
    address = entity["address"]
    if not address.endswith(f" {entity['legalDong']} {entity['jibun']}"):
        return "", False
    count = entity["households"]
    matches = [r for r in records if int(r["households"]) == count
               and r["approvedAt"] == entity["approvedAt"]]
    if len(matches) == 1 and sum(e["households"] == count and e["approvedAt"] == entity["approvedAt"]
                                 for e in parcel) == 1:
        return matches[0]["name"], False
    # One management office can cover several distinct sale registers.
    # Only the number is shared, never its brand, prices or household count.
    if (len(records) == 1 and len(parcel) > 1 and all(e["households"] for e in parcel)
            and sum(e["households"] for e in parcel) == int(records[0]["households"])
            and records[0]["approvedAt"] in {e["approvedAt"] for e in parcel}):
        return records[0]["name"], True
    return "", False


def _numbered_names(entity, management, shared, specific, compact):
    numbers = identity.phase_numbers(management).get("단지", set())
    if len(numbers) != 1 or not re.fullmatch(r"[1-9]\d?", next(iter(numbers))):
        return "", []
    phase = next(iter(numbers)) + "단지"
    label = re.sub(r"\s+", "", management).removesuffix("아파트")
    family = entity["name"].removesuffix("아파트")
    stem = family.removesuffix("마을")
    if shared:
        if len(stem) < 2 or stem not in label or not specific:
            return "", []
        detail = compact(specific).removeprefix(compact(family)).removeprefix(compact(stem))
        detail = re.sub(r"^\d+단지|^\d+|\d+$", "", detail)
        if not detail or not re.fullmatch(r"[a-z가-힣]+", detail):
            return "", []
        return family + phase + detail, [family + phase, stem + phase, stem + detail + phase]
    aliases = [label]
    if stem and len(stem) >= 2 and stem in label and not re.search(r"\d", stem):
        aliases.extend([stem + phase, family + phase])
        if label.startswith(stem):
            suffix = label[len(stem):].replace(phase, "").removeprefix("마을")
            aliases.extend([stem + suffix + phase, stem + "마을" + phase + suffix])
    return label, aliases


def attach(entities, compact):
    """Bind labels only after merging. Preserve original ids, names and aliases."""
    management = defaultdict(list)
    if MANAGEMENT.exists():
        with MANAGEMENT.open(encoding="utf-8") as source:
            for row in csv.DictReader(source):
                management[row["address"]].append(row)
    families = defaultdict(list)
    parcels = defaultdict(list)
    for e in entities:
        if e.get("aggregate") or not e.get("apartmentId") or e.get("sectionIdentity"):
            continue
        families[e["province"], e["district"], e["legalDong"], compact(e["name"])].append(e)
        parcels[e["address"]].append(e)
    for siblings in families.values():
        repeated = len(siblings) > 1
        names = Counter(compact(e.get("publicPriceName")) for e in siblings)
        for e in siblings:
            parcel = parcels[e["address"]]
            specific = e.get("publicPriceName", "")
            if names[compact(specific)] != 1 or compact(specific) == compact(e["name"]):
                specific = ""
            label = specific if repeated and specific else ""
            if label and "단지" in identity.phase_numbers(e["name"]) and not identity.phase_numbers(label):
                # Preserve the verified phase even when the sale register only
                # distinguishes a brand or high/low-rise section.
                suffix = re.search(r"\(([^()]+)\)$", label)
                label = e["name"].removesuffix("아파트") + "(" + (suffix[1] if suffix else label) + ")"
            aliases = []
            record, shared = _management_name(e, parcel, management[e["address"]])
            record = REVIEWED.get((e["apartmentId"], e["legalDong"], e["jibun"], e["households"]), record)
            # The management office calls this site 방화11단지. Keep the
            # reviewed NAVER identity 도시개발2단지 and its existing aliases.
            if e["apartmentId"] == "11500112047049":
                record = ""
            if record and not identity.phase_conflicts(record, specific or e["name"]):
                numbered, aliases = _numbered_names(e, record, shared, specific, compact)
                if numbered and (not identity.phase_numbers(e["name"]).get("단지")
                                 or (specific and identity.phase_conflicts(e["name"], specific))):
                    label = numbered
            binding = HOGYE.get(e["apartmentId"])
            if (binding and binding[:2] == (e["jibun"], e["households"])
                    and e["cortarNo"] == "4117310400" and e["legalDong"] == "호계동"
                    and e["district"] == "안양동안구" and binding[2] in record):
                phase, number = binding[2:]
                e["catalogueNaver"] = {"complexNo": number, "complexName": phase}
                aliases.extend([phase, "평촌" + phase, "목련마을" + phase[2:], label or e["name"]])
                if not shared:
                    label = phase
                else:
                    e["naverMappingNote"] = "네이버는 목련8단지 경남과 동아를 한 페이지에 보여줘요."
            buildings = BUILDINGS.get(e["apartmentId"])
            if buildings and buildings[:2] == (e["jibun"], e["households"]):
                label = buildings[2]
                if e["legalDong"] == "화정동" and e["jibun"] == "948":
                    first, last = buildings[3][0], buildings[3][-1]
                    aliases.extend(f"별빛마을9단지{n}동" for n in range(first, last + 1))
                    aliases.append(f"별빛마을9단지({first}~{last}동)")
                if buildings[4]:
                    aliases.append(buildings[4])
            if repeated and not label:
                # When no separate market name exists, keep the real lot visible.
                label = e["name"]
            if label:
                e["displayName"] = label
                aliases.append(label)
            sale = SALE_NAMES.get((e["apartmentId"], e["legalDong"], e["jibun"], e.get("publicPriceName")))
            if sale:
                e["saleName"] = sale
                aliases.append(sale)
            if aliases:
                e["searchNames"] = list(dict.fromkeys(aliases))
        if repeated:
            counts = Counter(compact(e["displayName"]) for e in siblings)
            for e in siblings:
                if counts[compact(e["displayName"])] > 1:
                    same_lot = [s for s in siblings if s["jibun"] == e["jibun"]]
                    detail = e["jibun"]
                    if len(same_lot) > 1:
                        detail = f"{e['households']:,}세대"
                        if sum(s["households"] == e["households"] for s in same_lot) > 1:
                            detail = f"{e['approvedAt']} 승인"
                    e["displayName"] += f" ({detail})"
                    e["searchNames"].append(e["displayName"])

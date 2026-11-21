"""Seoul third-class residential reconstruction planning estimates."""

from functools import lru_cache
import gzip
import json
from pathlib import Path

from renewal_ratio_supplement import ADDRESS_FIELDS, identity_key
from renewal_zoning_policy import zone_parts


PATH = Path(__file__).resolve().parents[1] / "data/seoul_reconstruction_far.json.gz"
LAYERS = {
    "height": ("고도지구", 21128),
    "landscape": ("경관지구", 21127),
    "districtPlan": ("지구단위계획", 21161),
    "specialPlan": ("특별계획구역", 21164),
}
SEOUL_ORDINANCE = "https://www.law.go.kr/LSW/ordinInfoP.do?ordinId=2000719"
ZONING_LIMIT = "https://law.go.kr/lsLinkCommonInfo.do?lsJoLnkSeq=1032698439"
RELIEF = "https://www.law.go.kr/lsLinkCommonInfo.do?lsJoLnkSeq=1032029015"
BASIS = "seoul_far_estimate"


def revision():
    try:
        stat = PATH.stat()
        return stat.st_mtime_ns, stat.st_size
    except OSError:
        return None


@lru_cache(maxsize=2)
def _load(revision_token):
    if revision_token is None:
        return "", {}
    try:
        with gzip.open(PATH, "rt", encoding="utf-8") as stream:
            data = json.load(stream)
        if data.get("version") == "seoul-reconstruction-far-v1":
            return data["boundaryAsOf"], data["records"]
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return "", {}


def parcel_record(entity):
    if entity.get("province") != "서울특별시" or entity.get("sectionIdentity") or entity.get("aggregate"):
        return None
    boundary_date, records = _load(revision())
    identity = identity_key(entity)
    if not identity:
        return None
    record = records.get(str(entity.get("apartmentId") or ""))
    if record:
        if identity_key(record["identity"]) != identity:
            return None
    else:
        key = "|".join(str(entity.get(field) or "").strip() for field in (*ADDRESS_FIELDS[1:], "name"))
        record = records.get(key)
        if not record or record["identity"]["apartmentId"]:
            return None

    return boundary_date, record


def for_entity(entity, parcel=None):
    matched = parcel if parcel is not None else parcel_record(entity)
    if not matched:
        return None
    boundary_date, record = matched
    names, uncertain = zone_parts(record["zones"])
    if names != ["제3종일반주거지역"] or uncertain:
        return None
    sources = [{"label": "대표 필지 토지이용계획", "url": record["parcelSource"]}]
    rows = [{"label": "대표 지번 용도지역", "text": " · ".join(record["zones"])}]
    for field, (label, dataset_id) in LAYERS.items():
        sources.append({"label": f"서울시 {label} 지도",
                        "url": f"https://data.seoul.go.kr/dataList/OA-{dataset_id}/S/1/datasetView.do"})
        matches = record.get(field, [])
        if matches:
            names = dict.fromkeys(name or label for name, _ in matches)
            rows.append({"label": label, "text": " · ".join(names)})
            rows.extend({"label": "서울시 결정 자료",
                         "text": f"{name or label} · {notice_code}"}
                        for name, notice_code in matches if notice_code)
    if record.get("parcelPlans"):
        rows.append({"label": "대표 필지에 표시된 계획", "text": " · ".join(record["parcelPlans"])})
    if any(record.get(key) for key in ("districtPlan", "specialPlan", "parcelPlans")):
        rows.append({"label": "계획 범위", "text": "이 위치에 계획구역이 표시돼요. 단지에 적용되는 용적률은 개별 결정 자료에서 확인해요."})

    constrained = [LAYERS[key][0] for key in ("height", "landscape") if record.get(key)]
    if constrained:
        target, kind = 250, "overlay"
        reason = (f"대표 위치가 {'·'.join(constrained)}에 걸려 높이와 배치가 제한될 수 있어요. "
                  "300%까지 짓는다고 가정하기 어려워 서울 3종 기본 기준인 250%로 계산했어요.")
    elif not record["pointMatched"]:
        target, kind = 250, "unmapped"
        reason = ("대표 지번은 3종이에요. 지도에서 위치를 대조하지 못해 "
                  "별점에는 완화 전 기본 기준인 250%를 가정했어요.")
    else:
        target, kind = 300, "standard"
        reason = ("대표 지번은 3종이고 지도에서 고도·경관지구와 겹치지 않아요. "
                  "재건축 때 완화 조건을 충족한다고 보고 300%를 예상했어요.")
    rows.append({"label": "지도 확인 범위",
                 "text": f"서울시 {boundary_date} 자료로 대표 위치 한 점을 봤어요. 실제 기준은 단지 전체 경계와 새 정비계획에 따라 달라져요."
                         if record["pointMatched"] else "대표 지번 위치를 확정하지 못했어요. 지도 대조 전 참고값이에요."})
    sources += [{"label": "서울시 도시계획 조례", "url": SEOUL_ORDINANCE},
                {"label": "3종 용적률 기준", "url": ZONING_LIMIT},
                {"label": "재건축 용적률 완화 조건", "url": RELIEF}]
    return {"targetFar": target, "basisKind": BASIS, "estimateKind": kind, "representativePnu": record["pnu"],
            "reason": reason, "rows": rows, "sources": sources}

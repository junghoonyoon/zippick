"""Manually verified Naver complex details and cadastral map observations."""
import re


DETAILS = {
    "11440100000713": {
        "legalDong": "대흥동", "jibun": "660", "complexNo": "1147",
        "names": ("마포태영", "대흥태영", "대흥태영(마포태영)", "대흥동 마포태영"),
        "floorAreaRatio": 344, "buildingCoverageRatio": 22,
        "zoneName": "제3종일반주거지역", "mapCenter": "3zgaYs-2AL8mK",
        "checkedAt": "2026-12-21",
    },
    "11440100050801": {
        "legalDong": "창전동", "jibun": "439", "complexNo": "3441",
        "names": ("창전동 태영", "창전동 태영아파트", "신촌태영데시앙"),
        "floorAreaRatio": 281, "buildingCoverageRatio": 18,
        "zoneName": "제2종일반주거지역", "mapCenter": "3zfGP0-2ALuQh",
        "checkedAt": "2026-12-21",
    },
}


def reviewed_id(query):
    key = re.sub(r"[^0-9가-힣]", "", query)
    return next((code for code, detail in DETAILS.items()
                 if any(key == re.sub(r"[^0-9가-힣]", "", name) for name in detail["names"])), None)


def for_entity(entity):
    detail = DETAILS.get(str(entity.get("apartmentId") or ""))
    if (not detail or entity.get("aggregate") or entity.get("province") != "서울특별시"
            or entity.get("district") != "마포구"
            or any(entity.get(field) != detail[field] for field in ("legalDong", "jibun"))):
        return None
    return {
        **{field: detail[field] for field in ("floorAreaRatio", "buildingCoverageRatio", "zoneName", "checkedAt")},
        "sourceUrl": f"https://fin.land.naver.com/complexes/{detail['complexNo']}",
        "mapUrl": f"https://fin.land.naver.com/map?cadastral=true&center={detail['mapCenter']}&zoom=17",
    }

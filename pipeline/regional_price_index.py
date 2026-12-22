"""한국부동산원 주간 아파트 매매가격지수를 지역별로 제공한다.

집픽 밴드는 이 지수로 과거 실거래를 오늘 기준에 맞춘다. 응답 경로에서는
저장된 자료만 읽고, 새 자료는 뒤에서 따로 받아 온다. 인증키가 없거나 자료를
받지 못하면 지수가 없다고 알려 호출부가 기존 계산을 그대로 쓰게 한다.
"""

import bisect
import datetime
import json
import threading
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import config
import shared_data
import persistent_json_store


API_URL = "https://www.reb.or.kr/r-one/openapi/SttsApiTblData.do"
# (주) 아파트 매매가격지수. 시군구별 주간 값이 월요일 기준일로 들어 있다.
STATBL_ID = "T244183132827305"
SOURCE = "한국부동산원 주간 아파트가격동향 매매가격지수"
CACHE_PATH = shared_data.cache_path("regional_price_index.json")
CACHE_TTL_SECONDS = 60 * 60 * 12
# 새 자료를 받지 못해도 이 기간까지는 저장된 자료를 쓴다.
STALE_CACHE_LIMIT_SECONDS = 60 * 60 * 24 * 14
# 마지막 지수가 이보다 오래됐으면 오늘 기준으로 맞췄다고 말할 수 없다.
MAX_LATEST_POINT_AGE_DAYS = 21
# 실거래 비교는 최대 24개월이다. 첫 거래 주의 직전 지수까지 포함한다.
LOOKBACK_WEEKS = 112
PAGE_SIZE = 1000
MAX_PAGES = 240
REQUEST_TIMEOUT_SECONDS = 8

PROVINCE_SHORT_NAMES = {
    "서울특별시": "서울", "부산광역시": "부산", "대구광역시": "대구", "인천광역시": "인천",
    "광주광역시": "광주", "대전광역시": "대전", "울산광역시": "울산", "세종특별자치시": "세종",
    "경기도": "경기", "강원특별자치도": "강원", "강원도": "강원", "충청북도": "충북",
    "충청남도": "충남", "전북특별자치도": "전북", "전라북도": "전북", "전라남도": "전남",
    "경상북도": "경북", "경상남도": "경남", "제주특별자치도": "제주",
}

# 법정동 코드 앞 두 자리 → 시·도. 후보 목록처럼 지역이 '노원구'로만 올 때 쓴다.
PROVINCE_BY_CODE = {
    "11": "서울", "26": "부산", "27": "대구", "28": "인천", "29": "광주", "30": "대전",
    "31": "울산", "36": "세종", "41": "경기", "42": "강원", "51": "강원", "43": "충북",
    "44": "충남", "45": "전북", "52": "전북", "46": "전남", "47": "경북", "48": "경남",
    "50": "제주",
}
_PROVINCE_NAMES = set(PROVINCE_SHORT_NAMES) | set(PROVINCE_SHORT_NAMES.values())

_REFRESH_LOCK = threading.Lock()
_REFRESH_RUNNING = False
_MEMORY = {"loadedAt": 0.0, "mtime": None, "payload": None}
_HISTORY_MEMORY = {"mtime": None, "payload": None}


def configured():
    return bool(str(config.RONE_API_KEY or "").strip())


def _week_id(date):
    year, week, _ = date.isocalendar()
    return f"{year}{week:02d}"


def _parse_rows(rows):
    """Open API 행을 {지역 전체 이름: [[기준일, 지수], ...]}로 바꾼다."""
    regions = {}
    for row in rows or []:
        if not isinstance(row, dict) or str(row.get("ITM_NM") or "") != "지수":
            continue
        name = str(row.get("CLS_FULLNM") or "").strip()
        period = str(row.get("WRTTIME_DESC") or "").strip()[:10]
        try:
            datetime.date.fromisoformat(period)
            value = float(row.get("DTA_VAL"))
        except (TypeError, ValueError):
            continue
        if not name or value <= 0:
            continue
        regions.setdefault(name, {})[period] = value
    return {
        name: [[period, points[period]] for period in sorted(points)]
        for name, points in regions.items()
    }


def _fetch(today=None):
    api_key = str(config.RONE_API_KEY or "").strip()
    if not api_key:
        return None
    today = today or datetime.date.today()
    start = today - datetime.timedelta(weeks=LOOKBACK_WEEKS)
    rows = []
    for page in range(1, MAX_PAGES + 1):
        query = urlencode({
            "KEY": api_key, "Type": "json", "pIndex": page, "pSize": PAGE_SIZE,
            "STATBL_ID": STATBL_ID, "DTACYCLE_CD": "WK",
            "START_WRTTIME": _week_id(start), "END_WRTTIME": _week_id(today),
        })
        request = Request(
            f"{API_URL}?{query}",
            headers={"Accept": "application/json", "User-Agent": "zippick-regional-price-index/1.0"},
        )
        with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            payload = json.loads(response.read().decode("utf-8"))
        sections = payload.get("SttsApiTblData") if isinstance(payload, dict) else None
        if not isinstance(sections, list) or len(sections) < 2:
            return None
        page_rows = sections[1].get("row") or []
        rows.extend(page_rows)
        total = 0
        for entry in sections[0].get("head") or []:
            if isinstance(entry, dict) and "list_total_count" in entry:
                total = int(entry.get("list_total_count") or 0)
        if (total > 0 and len(rows) >= total) or (not total and len(page_rows) < PAGE_SIZE):
            break
        if not page_rows:
            return None
    else:
        # 페이지 한도 때문에 일부 지역만 받은 자료는 원본을 대체하지 않는다.
        return None
    regions = _parse_rows(rows)
    if not regions:
        return None
    return {
        "source": SOURCE,
        "sourceUrl": "https://www.reb.or.kr/r-one/portal/openapi/openApiIntroPage.do",
        "asOf": max(points[-1][0] for points in regions.values()),
        "regions": regions,
    }


_MERGED_SOURCE = None


def _read_cache():
    """Return (snapshot, age_seconds). 같은 파일은 다시 읽지 않는다."""
    try:
        mtime = CACHE_PATH.stat().st_mtime
    except OSError:
        return None, None
    if _MEMORY["mtime"] != mtime:
        try:
            payload = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None, None
        _MEMORY.update({"mtime": mtime, "payload": payload})
    payload = _MEMORY["payload"] or {}
    # 기존 운영 수집기가 짧은 기간을 갱신해도 확보한 과거 원본은 유지한다.
    history_path = CACHE_PATH.with_name("regional_price_index_history.json")
    try:
        history_mtime = history_path.stat().st_mtime_ns
        if _HISTORY_MEMORY["mtime"] != (str(history_path), history_mtime):
            history = json.loads(history_path.read_text(encoding="utf-8"))
            _HISTORY_MEMORY.update(mtime=(str(history_path), history_mtime), payload=history)
        history = _HISTORY_MEMORY["payload"] or {}
    except (OSError, ValueError):
        history = {}
    snapshot = payload.get("snapshot")
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("regions"), dict):
        return None, None
    global _MERGED_SOURCE
    merged = _MERGED_SOURCE
    if not merged or merged[0] is not payload or merged[1] is not history:
        merged = (payload, history, _merge_snapshots(history.get("snapshot"), snapshot))
        _MERGED_SOURCE = merged
    return merged[2], time.time() - float(payload.get("savedAt") or 0)


def _merge_snapshots(older, newer):
    if not isinstance(older, dict) or not isinstance(older.get("regions"), dict):
        return newer
    regions = {}
    for snapshot in (older, newer):
        for name, points in snapshot.get("regions", {}).items():
            regions.setdefault(name, {}).update({str(point[0]): point[1] for point in points})
    return {**older, **newer, "regions": {
        name: [[day, values[day]] for day in sorted(values)] for name, values in regions.items()
    }}


def _write_cache(snapshot):
    shared_data.require_writer()
    try:
        if not isinstance(snapshot, dict) or not snapshot.get('regions'):
            raise ValueError('empty price index')
        with persistent_json_store.exclusive_file_lock(CACHE_PATH):
            previous, _ = _read_cache()
            snapshot = _merge_snapshots(previous, snapshot)
            payload = {"savedAt": time.time(), "snapshot": snapshot}
            persistent_json_store.write_json_atomically(CACHE_PATH, payload, indent=None)
            persistent_json_store.write_json_atomically(CACHE_PATH.with_name("regional_price_index_history.json"), payload, indent=None)
    except OSError:
        pass


def refresh(today=None):
    """지수를 새로 받아 저장한다. 실패하면 None을 돌려준다."""
    if shared_data.read_only():
        return _read_cache()[0]
    try:
        snapshot = _fetch(today=today)
    except Exception:
        snapshot = None
    if snapshot:
        _write_cache(snapshot)
    return snapshot


def _refresh_in_background():
    global _REFRESH_RUNNING
    with _REFRESH_LOCK:
        if _REFRESH_RUNNING:
            return
        _REFRESH_RUNNING = True

    def run():
        global _REFRESH_RUNNING
        try:
            refresh()
        finally:
            with _REFRESH_LOCK:
                _REFRESH_RUNNING = False

    threading.Thread(target=run, name="regional-price-index-refresh", daemon=True).start()


def latest_snapshot(allow_fetch=False):
    """저장된 지수를 돌려준다. 오래됐으면 뒤에서 새로 받는다."""
    snapshot, age = _read_cache()
    if shared_data.read_only():
        return snapshot if age is not None and age <= STALE_CACHE_LIMIT_SECONDS else None
    if snapshot and age is not None and age <= CACHE_TTL_SECONDS:
        return snapshot
    if configured():
        if allow_fetch:
            fresh = refresh()
            if fresh:
                return fresh
        else:
            _refresh_in_background()
    if snapshot and age is not None and age <= STALE_CACHE_LIMIT_SECONDS:
        return snapshot
    return None


def _region_tokens(region):
    tokens = str(region or "").split()
    if not tokens:
        return "", []
    province = PROVINCE_SHORT_NAMES.get(tokens[0], tokens[0])
    return province, tokens[1:]


def region_for_row(row):
    """후보 한 건에서 '시·도 시군구' 형태의 지역 이름을 만든다.

    단지 상세는 '서울특별시 송파구'처럼 오지만 예산 후보는 '노원구'처럼 시·도가
    빠져 있다. 시·도 없이 구 이름만으로 찾으면 다른 도시의 같은 이름과 섞이므로
    주소나 법정동 코드로 시·도를 확인할 수 있을 때만 지역을 돌려준다.
    """
    if not isinstance(row, dict):
        return ""
    region_tokens = str(row.get("region") or "").split()
    if len(region_tokens) >= 2 and region_tokens[0] in _PROVINCE_NAMES:
        return " ".join(region_tokens)
    for field in ("mapAddress", "address", "roadAddress"):
        tokens = str(row.get(field) or "").split()
        if len(tokens) < 2 or tokens[0] not in _PROVINCE_NAMES:
            continue
        districts = []
        for token in tokens[1:4]:
            if not token.endswith(("시", "군", "구")):
                break
            districts.append(token)
        if districts:
            return " ".join([tokens[0], *districts])
    province = PROVINCE_BY_CODE.get(str(row.get("cortarNo") or row.get("lawdCd") or "")[:2])
    if province and region_tokens:
        return " ".join([province, *region_tokens])
    return ""


def series_for_region(region, snapshot=None):
    """'서울특별시 종로구' 같은 지역의 주간 지수를 찾는다.

    시·도와 마지막 시군구 이름이 모두 맞아야 한다. '경기도 성남시 분당구'처럼
    시와 구가 함께 오면 시 이름도 확인해 다른 도시의 같은 구 이름과 섞지 않는다.
    """
    snapshot = snapshot if snapshot is not None else latest_snapshot()
    if not isinstance(snapshot, dict):
        return None
    province, districts = _region_tokens(region)
    if not province or not districts:
        return None
    for name, points in (snapshot.get("regions") or {}).items():
        parts = name.split(">")
        if len(parts) < 2 or parts[0] != province:
            continue
        label_districts = districts
        if parts[-1] != districts[-1]:
            # 집픽 단지 자료는 '안양동안구'처럼 시와 구를 붙여 쓴다.
            city = parts[-2] if len(parts) >= 3 else ""
            if len(districts) != 1 or not city.endswith("시") or city[:-1] + parts[-1] != districts[0]:
                continue
            label_districts = [city, parts[-1]]
        elif len(districts) >= 2 and districts[-2] not in parts[1:-1]:
            continue
        if len(points) < 2:
            return None
        return {"name": name, "label": " ".join([province, *label_districts]), "points": points}
    return None


def value_on(series, date_text):
    """그 날짜에 적용되던 지수. 그 주의 조사가 나오기 전이면 직전 주 값을 쓴다."""
    points = (series or {}).get("points") or []
    day = str(date_text or "")[:10]
    if not points or len(day) != 10:
        return None
    position = bisect.bisect_right([point[0] for point in points], day) - 1
    if position >= 0:
        return float(points[position][1])
    # 지수 시작일보다 조금 앞선 거래만 첫 값을 빌려 쓴다.
    try:
        gap = (datetime.date.fromisoformat(points[0][0]) - datetime.date.fromisoformat(day)).days
    except ValueError:
        return None
    return float(points[0][1]) if gap <= 14 else None


def latest_point(series, today=None):
    """가장 최근 지수. 너무 오래됐으면 None."""
    points = (series or {}).get("points") or []
    if not points:
        return None
    period, value = points[-1]
    try:
        age_days = ((today or datetime.date.today()) - datetime.date.fromisoformat(period)).days
    except ValueError:
        return None
    if age_days > MAX_LATEST_POINT_AGE_DAYS:
        return None
    return {"period": period, "value": float(value)}

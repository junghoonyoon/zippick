#!/usr/bin/env python3
"""Verify the deployed ZipPick APIs after exe.dev deployment."""

import json
import sys
import time
from urllib import parse, request
from urllib.error import HTTPError, URLError


BASE_URL = (sys.argv[1] if len(sys.argv) > 1 else "https://maesuhalkkayo.exe.xyz").rstrip("/")


def _open(path, *, method="GET", payload=None, timeout=45):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = request.Request(BASE_URL + path, data=data, headers=headers, method=method)
    with request.urlopen(req, timeout=timeout) as response:
        body = response.read()
        content_type = response.headers.get("content-type", "")
    if "json" not in content_type:
        return body.decode("utf-8", "replace")
    return json.loads(body.decode("utf-8"))


def _query(path, params):
    return path + "?" + parse.urlencode(params)


def _assert(condition, message):
    if not condition:
        raise AssertionError(message)


def _retry(label, fn, attempts=3):
    last_error = None
    for index in range(attempts):
        try:
            return fn()
        except (AssertionError, HTTPError, URLError, TimeoutError, OSError) as error:
            last_error = error
            if index < attempts - 1:
                time.sleep(2 + index * 2)
    raise AssertionError(f"{label} 확인 실패: {last_error}") from last_error


def _completed_scores(payload, timeout_seconds=620):
    deadline = time.monotonic() + timeout_seconds
    while payload.get("enrichmentPending"):
        job_id = payload.get("enrichmentJobId")
        _assert(job_id, "점수 계산 작업 번호가 없어요.")
        _assert(time.monotonic() < deadline, "종합 점수 계산이 제한 시간 안에 끝나지 않았어요.")
        time.sleep(1)
        next_payload = _open(_query("/api/budget-candidates/progress", {"id": job_id}))
        payload = {**next_payload, "enrichmentJobId": job_id}
    _assert(not payload.get("error"), payload.get("error") or "후보 분석 오류")
    _assert(payload.get("candidateScoreDataReady") is not False, "종합 점수 계산이 완료되지 않았어요.")
    return payload


def verify_reconstruction():
    def assessment(apartment_id, name, region, dong, lot):
        payload = _open(_query("/api/apartment-reconstruction", {
            "apartment_id": apartment_id, "name": name, "region": region, "legal_dong": dong, "jibun": lot,
        }))
        result = payload.get("reconstructionConditions") or {}
        _assert((result.get("statutoryAssessment") or {}).get("status") != "loading", "재건축 자료를 불러오는 중이에요.")
        return result

    def haan():
        model = assessment("41210100007468", "주공4", "광명시", "하안동", "651")
        plan = (model.get("redevelopmentPlanning") or {}).get("planning") or {}
        _assert((plan.get("far") or {}).get("conditionalMax") == 330, "하안주공4 조건부 최대 용적률이 330%가 아니에요.")

    def reference(apartment_id, name, region, dong, lot, expected_far):
        model = assessment(apartment_id, name, region, dong, lot)
        preliminary = model.get("statutoryAssessment", {}).get("preliminaryReview") or {}
        verdict = preliminary.get("verdict") or {}
        _assert(verdict.get("targetFar") == expected_far and verdict.get("referencePoints") == 3,
                f"{name}의 {expected_far:g}% 기준 참고 3점이 연결되지 않았어요.")
        _assert(preliminary.get("affectsOverallScore") is False, f"{name}의 참고 별점이 종합점수에 반영돼요.")

    _retry("하안주공4 공식 계획", haan, attempts=5)
    # 석관동 407번지는 용도지역별 필지 면적을 반영한 상한을 사용한다.
    _retry("래미안석관 참고 별점", lambda: reference(
        "11290120120780", "래미안석관", "성북구", "석관동", "407", 298.61), attempts=5)
    _retry("벽산베스트블루밍 참고 별점", lambda: reference(
        "11530120135040", "벽산베스트블루밍", "구로구", "고척동", "342", 300), attempts=5)


def verify():
    home = _retry("홈", lambda: _open("/"))
    _assert("real-estate-search" in home or "집픽" in home, "홈 HTML이 예상과 달라요.")
    _assert(home.index('id="leaderEntry"') < home.index('id="flowEntry"'), "온기지도 탭 위치가 달라요.")
    # A release must carry the reviewed report and the building-information work together.
    for feature, marker in (
        ("판단 도장", ".zpr-verdict-tag::before"),
        ("긍정·부정 판정 색상", ".zpr-verdict-tag.is-hold"),
        ("분석 불가 안내", "function budgetReportMessageHtml"),
        ("리모델링 단계별 점수", "const ZIPPICK_REMODELING_STAGE_RATINGS"),
        ("재건축 건축 조건", "function zippickReconstructionConclusion"),
        ("용적률 비교 시각화", ".zpr-far-buildings"),
    ):
        _assert(marker in home, feature + " 기능이 배포본에서 빠졌어요.")
    _assert('function candidateTopScoreBadgesHtml' in home
            and 'zippickOverallRatingHtml(verdict, verdict.label, true)' in home,
            "카드와 리포트에 같은 매수판정을 표시하는 코드가 없어요.")
    _assert('function getBudgetProgress' in home and 'page:"condition-results", budgetState:null' in home,
            "점수 계산 복구 코드가 없어요.")
    flow = _retry("온기지도 연결", lambda: _open("/api/market-flow"))
    _assert(flow.get("pending") or isinstance(flow.get("routes"), list), "온기지도 응답 형식이 달라요.")

    status = _retry("상태", lambda: _open("/api/status"))
    # ready는 유튜브 검색 인덱스 유무다. 아파트 API 준비 상태와 구분한다.
    _assert(isinstance(status.get("ready"), bool), "/api/status 준비 상태 형식이 달라요.")
    _assert(isinstance(status.get("videoCount"), int), "유튜브 인덱스 상태가 없어요.")
    _assert(status.get("molitConfigured") is True, "국토부 API 설정이 꺼져 있어요.")
    _assert(status.get("molitAvailable") is True, "국토부 API가 사용 가능 상태가 아니에요.")

    map_config = _retry("지도 설정", lambda: _open("/api/map-config"))
    _assert(map_config.get("configured") is True, "지도 API 설정이 꺼져 있어요.")

    analytics = _retry("행동데이터 설정", lambda: _open("/api/analytics-config"))
    _assert(analytics.get("enabled") is True, "PostHog 행동데이터가 꺼져 있어요.")

    leader_regions = _retry("지역별 대장 지역", lambda: _open("/api/apartment-leader-regions"))
    _assert(len(leader_regions.get("regions") or []) > 0, "지역별 대장 지역 목록이 비어 있어요.")
    _assert(len(leader_regions.get("areaBuckets") or []) > 0, "면적 목록이 비어 있어요.")

    common_profile = {
        "purchase_region": "seoul",
        "home_ownership": "no_home",
        "first_time": "true",
        "cash_eok": "5",
        "annual_income": "10000",
        "monthly_debt_payment": "0",
        "mortgage_rate": "4",
        "loan_term_years": "30",
        "region": "서울시",
        "purpose": "실거주",
    }
    purchase_power = _retry("구매력 계산", lambda: _open("/api/purchase-power", method="POST", payload=common_profile))
    _assert(purchase_power.get("budgetEok") or purchase_power.get("snapshot"), "구매력 계산 응답이 비어 있어요.")

    # A market-driven request can legitimately have zero rows. The 24억
    # regression uses Seoul-wide sales to check the same budget window as the UI.
    candidates = _retry(
        "24억 예산 후보",
        lambda: _open("/api/budget-candidates", method="POST", payload={
            **common_profile, "budget": "24", "min_area": "59", "min_households": "300",
            "cash_eok": "20", "annual_income": "13000", "first_time": "false",
            "limit": "3", "staged": "true", "reports": "on_demand",
        }),
        attempts=2,
    )
    candidates = _completed_scores(candidates)
    rows = (candidates.get("candidates") or []) + (candidates.get("policyExcludedCandidates") or [])
    _assert(rows, "24억 예산 후보가 비어 있어요.")
    _assert(all(23.52 <= float(row.get("latestDealPriceEok") or 0) <= 24.72 for row in rows),
            "24억 예산 범위를 벗어난 후보가 있어요.")

    verify_reconstruction()

    development = _retry("최신 단지 분석", lambda: _open("/api/apartments/11350100002611/future-transformation"))
    _assert(development.get("modelVersion") == "living-area-v2-beta", "생활권 분석 모델이 달라요.")
    own = development.get("ownDevelopment") or {}
    _assert(own.get("status") == "confirmed" and own.get("apartmentId") == "11350100002611",
            "단지 고유번호에 맞는 최신 정비사업 분석이 연결되지 않았어요.")

    apartment_suggest = _retry(
        "단지 추천",
        lambda: _open(_query("/api/apartment-suggest", {"q": "길음뉴타운4단지"})),
    )
    _assert(len(apartment_suggest.get("suggestions") or []) > 0, "단지 추천 결과가 비어 있어요.")

    areas = _retry(
        "단지 면적",
        lambda: _open(_query("/api/apartment-areas", {"name": "길음뉴타운4단지(e편한세상)", "region": "성북구"})),
    )
    _assert(len(areas.get("areas") or []) > 0, "단지 면적 결과가 비어 있어요.")

    location_score = _retry(
        "전세가율 점수표",
        lambda: _open(
            "/api/apartment-location-score",
            method="POST",
            payload={
                "name": "길음뉴타운4단지(e편한세상)",
                "region": "성북구",
                "areaLabel": "전용 59㎡",
                "currentEstimateMidPriceEok": 9.4,
                "transactionCount": 6,
                "signals": {"status": "insufficient"},
            },
        ),
    )
    candidate = location_score.get("candidate") or {}
    _assert(float(candidate.get("jeonseRatioPct") or 0) > 0, "전세가율이 비어 있어요.")
    _assert(float(candidate.get("latestJeonseDepositEok") or 0) > 0, "전세 또는 추정 전세가 비어 있어요.")
    location = candidate.get("locationScore") or {}
    parts = {
        part.get("key"): part
        for part in (location.get("referenceParts") or location.get("parts") or [])
        if isinstance(part, dict)
    }
    jeonse = parts.get("jeonse") or {}
    _assert(jeonse.get("status") == "ok", "전세가율·입주물량·투자금 점수가 판단불가예요.")
    details = {
        detail.get("key"): detail
        for detail in (jeonse.get("details") or [])
        if isinstance(detail, dict)
    }
    _assert((details.get("jeonse_ratio") or {}).get("status") == "ok", "전세가율 세부 점수가 비어 있어요.")
    _assert((details.get("investment_gap") or {}).get("status") == "ok", "필요 투자금 세부 점수가 비어 있어요.")

    estimate = _retry(
        "R-ONE 시세",
        lambda: _open(_query("/api/rone-estimate", {
            "name": "길음뉴타운4단지(e편한세상)",
            "region": "성북구",
            "area": "59",
        })),
    )
    _assert(bool(estimate.get("estimate")), "R-ONE 시세 추정 응답이 비어 있어요.")


if __name__ == "__main__":
    verify()
    print(f"운영 API 확인 완료: {BASE_URL}")

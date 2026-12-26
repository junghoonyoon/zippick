import datetime as dt
import json
import re
import subprocess
from email.utils import format_datetime
from pathlib import Path

import pytest
import requests

import collect_resident_proposals as worker
import reconstruction_ai
import redevelopment_planning as planning
import resident_proposals as feed
import shared_data

NOW = dt.datetime(2026, 12, 18, 10, tzinfo=worker.KST)
DAY = NOW.date()
ID = dict(apartmentId="900001", province="서울특별시", district="성동구", legalDong="금호동3가", jibun="1")
CATALOGUE = [dict(ID, names=["가상아파트"]), dict(ID, apartmentId="900002", district="강남구",
                                                    legalDong="대치동", names=["새별"])]
MODEL = dict(apartmentId=ID["apartmentId"], identity=ID, statutoryAssessment={"stars": 3}, score=66)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIPPICK_DATA_MODE", "isolated")
    monkeypatch.setattr(shared_data, "cache_path", lambda name: tmp_path / name)
    monkeypatch.setattr(worker, "_now", lambda: NOW)
    monkeypatch.setattr(feed, "REVIEWS", tmp_path / "absent.json")
    monkeypatch.setattr(planning, "enabled", lambda: False)


def article(title="성동구 금호가상, 재건축 시동", body="추진준비위 역세권 활성화로 용적률 340% 목표, 1,658가구 규모로 재편",
            age=0, number=1):
    return dict(title=title, description=body, pubDate=format_datetime(NOW-dt.timedelta(days=age)),
                originallink=f"https://example.org/news/{number}")


def collect(*items):
    return worker.collect(search=lambda q: items, catalogue=CATALOGUE, force=True)


def test_automatic_to_report_and_replacement_without_mixing(tmp_path):
    run = collect(article())
    assert run["success"] == run["total"] and run["articles"] == run["saved"] == run["matched"] == 1
    assert worker.collect(search=lambda q: pytest.fail("duplicate request")) == run
    first = planning.with_planning(MODEL, ID, day=DAY)
    plan = first["residentProposal"]
    assert (plan["targetFar"], plan["targetHouseholds"], plan["station"]) == (340, 1658, True)
    assert not plan["affectsScore"] and not plan["reviewed"]
    assert first["stationSiteOverlap"]["affectsScore"] is False
    assert {k: v for k, v in first.items() if k not in ("residentProposal", "stationSiteOverlap")} == MODEL
    assert not feed.for_apartment(ID, first, DAY+dt.timedelta(days=366))
    assert not feed.for_apartment(ID, first, DAY-dt.timedelta(days=1))
    assert not feed.for_apartment(dict(ID, jibun="2"), first, DAY)
    assert not feed.for_apartment(ID, dict(first, identity=dict(ID, legalDong="대치동")), DAY)
    assert not feed.for_apartment(dict(ID, aggregate=True), first, DAY)
    before = feed.revision()
    collect(article(body="주민제안 2,560세대 건립"))
    assert before != feed.revision()
    new = planning.with_planning(first, ID, day=DAY)["residentProposal"]
    assert new["targetHouseholds"] == 2560 and "targetFar" not in new
    collect(article(body="주민제안 2,540세대 건립", number=2))
    assert feed.for_apartment(ID, MODEL, DAY)["status"] == "conflict"


def test_keep_preliminary_only_and_drop_when_official(monkeypatch):
    collect(article())
    project = {"status": "ready", "stageLabel": "예정구역", "plannedFloorAreaRatio": 250}
    m = planning.with_planning(dict(MODEL, projectPlan=project), ID, day=DAY)
    assert m["residentProposal"]["targetFar"] == 340 and m["projectPlan"] == project
    for stage in ("정비구역 지정", "조합설립인가", "관리처분", "사업시행인가"):
        updated = dict(m, projectPlan=dict(project, stageLabel=stage))
        assert "residentProposal" not in planning.with_planning(updated, ID, day=DAY)
    monkeypatch.setattr(reconstruction_ai, "_development", lambda *args: {"specialZone": {"designation": True}})
    assert "residentProposal" not in planning.with_planning(m, ID, day=DAY)


@pytest.mark.parametrize("item", [
    article("신금호가상위브 재건축"), article("강남구 금호가상 재건축"),
    article("금호동1가 금호가상 재건축"), article("금호가상·대치새별 재건축"),
    article("금호가상 통합재건축"), article(body="준비위 정비계획안 공개 예정"),
    article(body="준비위 법적 상한 용적률 400% 적용"), article(body="준비위 기존 1000가구 재건축"),
    article(body="준비위 일반분양 500가구 계획"), article(body="준비위 용적률 400% 적용 불가"),
    article(body="전문가 용적률 340% 제안"), article(age=366), article(age=-1),
    dict(article(), originallink="javascript:alert(1)"),
])
def test_exclusions(item):
    rows, excluded = worker.parse([item], DAY, CATALOGUE)
    assert not rows and sum(excluded.values()) == 1


def test_latest_single_source_and_ambiguous():
    duplicate = dict(CATALOGUE[0], apartmentId="900003", jibun="2")
    assert not worker.parse([article()], DAY, [*CATALOGUE, duplicate])[0]
    collect(article(age=2), article(body="준비위 1,760가구로 재건축", number=2))
    plan = feed.for_apartment(ID, MODEL, DAY)
    assert plan["targetHouseholds"] == 1760 and "targetFar" not in plan


@pytest.mark.parametrize("headline", ["금호가상 재건축 철회", "성동구 금호가상, 정비계획 수정가결"])
def test_publication_without_figures_and_later_withdrawal(headline):
    run = collect(article(body="추진준비위 정비계획안 공개", age=2))
    assert run["matched"] == 1
    plan = planning.with_planning(MODEL, ID, day=DAY)["residentProposal"]
    assert plan["disclosedOnly"] and "targetFar" not in plan and "targetHouseholds" not in plan
    run = collect(article(headline, body="", number=2))
    assert run["superseded"] == 1 and run["matched"] == 0
    assert not feed.for_apartment(ID, MODEL, DAY)


def test_quota_failure_and_recovery(monkeypatch, tmp_path):
    collect(article())

    def limited(query):
        response = requests.Response()
        response.status_code = 429
        response.raise_for_status()

    run = worker.collect(search=limited, force=True)
    assert run["failed"] == 1 and run["unprocessed"] == run["total"] - 1
    assert feed.for_apartment(ID, MODEL, DAY)["status"] == "stale"
    assert collect()["saved"] == 1
    assert feed.for_apartment(ID, MODEL, DAY)["status"] == "reported"
    monkeypatch.setenv("ZIPPICK_DATA_MODE", "replica")
    with pytest.raises(shared_data.SharedDataError):
        worker.collect(search=lambda q: pytest.fail("replica requested news"))


def test_snapshot_protection(tmp_path):
    collect(article())
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    path = candidate / feed.FILE
    for records in ([], [{"url": "http://bad"}]):
        path.write_text(json.dumps(dict(version=1, status="ready", records=records)))
        with pytest.raises(shared_data.SharedDataError):
            shared_data._validate_snapshot(candidate, {feed.FILE: [path.stat().st_size, 1]}, previous=tmp_path)


def test_render_guard():
    collect(article())
    m = planning.with_planning(MODEL, ID, day=DAY)
    html = (Path(__file__).resolve().parents[1] / "앱화면/real-estate-search.html").read_text()
    function = re.search(r"^    function zippickResidentProposalHtml\(.*?^    \}", html, re.M | re.S).group()
    script = function + "\nconst esc = String, m = " + json.dumps(m) + """;
    const render = item => zippickResidentProposalHtml(item,m);
    const assert = require('node:assert');
    assert.match(render(m.identity),/주민 추진안.*340%.*1,658세대.*보도 원문/s);
    m.residentProposal = {...m.residentProposal, scope:"combined_complex", currentHouseholds:2265, targetHouseholds:3329};
    delete m.residentProposal.targetFar;
    assert.match(render(m.identity),/전체 단지 기준 · 2,265세대에서 3,329세대로/);
    assert.equal(render({...m.identity,jibun:"22"}),"");
    assert.equal(render({...m.identity,apartmentId:"33"}),"");
    m.residentProposal.url = "javascript:alert(1)";
    assert.equal(render(m.identity),"");
    """
    subprocess.run(["node", "-e", script], check=True)


def test_combined_complex_proposal_reaches_both_exact_report_identities(tmp_path, monkeypatch):
    low = dict(ID, households=240)
    high = dict(ID, apartmentId="900010", households=2025)
    url = "https://example.org/news/combined-plan"
    records = []
    for entity in (low, high):
        records.append({
            "identity": {key: entity[key] for key in feed.FIELDS},
            "date": DAY.isoformat(),
            "url": url,
            "targetHouseholds": 3329,
            "scope": "combined_complex",
            "currentHouseholds": 2265,
        })
    snapshot = {"version": 1, "records": records}
    feed.validate(snapshot)
    review_path = tmp_path / "review.json"
    review_path.write_text(json.dumps(snapshot), encoding="utf-8")
    monkeypatch.setattr(feed, "REVIEWS", review_path)
    monkeypatch.setattr(reconstruction_ai, "_development", lambda *_: {
        "status": "not_found", "projects": [], "planningZones": {},
    })
    monkeypatch.setattr(shared_data, "status", lambda: {"status": "ready"})

    for entity in (low, high):
        identity = {key: entity[key] for key in feed.FIELDS}
        plan = feed.for_apartment(entity, {"apartmentId": entity["apartmentId"], "identity": identity}, DAY)
        assert plan["scope"] == "combined_complex"
        assert plan["currentHouseholds"] == 2265
        assert plan["targetHouseholds"] == 3329
        assert plan["status"] == "reported"


@pytest.mark.parametrize(("review_status", "expected"), [("held", "conflict"), ("excluded", None)])
def test_manual_review_can_hold_or_exclude_a_news_match(tmp_path, monkeypatch, review_status, expected):
    monkeypatch.setattr(reconstruction_ai, "_development", lambda *_: {
        "status": "not_found", "projects": [], "planningZones": {},
    })
    monkeypatch.setattr(shared_data, "status", lambda: {"status": "ready"})
    record = {
        "identity": ID, "date": DAY.isoformat(), "url": "https://example.org/reviewed",
        "targetHouseholds": 2000, "reviewStatus": review_status,
        "reviewReason": "원문 대조 결과",
    }
    snapshot = {"version": 1, "status": "ready", "records": [record]}
    feed.validate_snapshot(snapshot)
    review_path = tmp_path / "review.json"
    review_path.write_text(json.dumps(snapshot), encoding="utf-8")
    monkeypatch.setattr(feed, "REVIEWS", review_path)
    plan = feed.for_apartment(ID, MODEL, DAY)
    assert (plan.get("status") if plan else None) == expected


def test_status_surfaces_deep_survey_progress(tmp_path, monkeypatch):
    monkeypatch.setattr(shared_data, "mode", lambda: "primary")
    progress = {"status": "running", "total": 19694, "completed": 48, "unprocessed": 19646}
    (tmp_path / "resident_proposal_deep_survey.json").write_text(
        json.dumps({"summary": progress}), encoding="utf-8")
    assert feed.status()["deepSurvey"] == progress



def test_survey_resumes_and_links_only_the_matching_complex(monkeypatch, tmp_path):
    import resident_proposal_survey as survey

    rows = [dict(ID, name="금호가상"), dict(CATALOGUE[1], name="대치새별")]
    index = worker._lookup(None, CATALOGUE)
    monkeypatch.setattr(survey, "DAILY_LIMIT", 1)
    calls = []
    def search(query):
        calls.append(query)
        return [article()]
    options = dict(search=search, catalogue=rows, index=index, wait=False, assess=lambda *a: {})
    first = survey.run_batch(**options)
    assert first["total"] == 2 and first["completed"] == 1
    assert survey.run_batch(**options)["status"] == "daily_limit"
    monkeypatch.setattr(worker, "_now", lambda: NOW + dt.timedelta(days=1))
    result = survey.run_batch(**options)
    assert (result["status"], result["matched"], result["no_evidence"]) == ("complete", 1, 1)
    assert len(calls) == 2
    assert feed.for_apartment(ID, MODEL, DAY)["targetFar"] == 340


def test_survey_failed_query_is_not_counted_and_candidate_keeps_link(monkeypatch, tmp_path):
    import resident_proposal_survey as survey

    options = dict(catalogue=[dict(ID, name="금호가상")], index=worker._lookup(None, CATALOGUE),
                   wait=False, assess=lambda *a: {})
    def limited(_):
        response = requests.Response()
        response.status_code = 429
        response.raise_for_status()

    failure = survey.run_batch(search=limited, **options)
    assert failure["errors"] == {"429": 1} and failure["completed"] == 0
    assert survey.run_batch(search=limited, **options)["status"] == "waiting"
    monkeypatch.setattr(worker, "_now", lambda: NOW + dt.timedelta(hours=2))
    candidate = article(body="주민설명회에서 용적률 관련 논의를 진행")
    result = survey.run_batch(search=lambda _: [candidate], **options)
    assert result["needs_review"] == 1 and result["status"] == "complete"
    state = json.loads((tmp_path / survey.FILE).read_text())
    review = next(iter(state["completed"].values()))["review"]
    assert review[0]["url"] == candidate["originallink"]
    assert not (tmp_path / feed.FILE).exists()

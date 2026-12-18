import resident_proposal_deep_survey as deep


def test_deep_search_chooses_query_from_first_pass_state():
    row = {"district": "노원구", "legalDong": "상계동", "name": "상계주공14단지"}
    assert deep._query(row, {"status": "no_evidence", "articles": 0}) == \
        "노원구 상계 상계주공14단지 주민 재건축 용적률 계획안"
    assert deep._query(row, {"status": "no_evidence", "articles": 30}) == \
        "노원구 상계 상계주공14단지 재건축 주민 추진위원회 주민제안"
    assert deep._query(row, {"status": "needs_review", "articles": 14}) == \
        "노원구 상계 상계주공14단지 재건축 주민 추진안 용적률"


def test_daily_limit_is_reported_as_waiting_and_can_resume(tmp_path, monkeypatch):
    from persistent_json_store import write_json_atomically

    row = {"apartmentId": "900001", "province": "서울특별시", "district": "성동구",
           "legalDong": "금호동3가", "jibun": "1", "name": "금호가상"}
    key = deep.survey.target_id(row)
    survey_state = {"date": "2026-12-18", "calls": 22000, "completed": {
        key: {"status": "no_evidence", "articles": 0}}, "version": 1}
    write_json_atomically(tmp_path / deep.survey.FILE, survey_state)
    monkeypatch.setattr(deep.shared_data, "require_writer", lambda: None)
    monkeypatch.setattr(deep.shared_data, "cache_path", lambda name: tmp_path / name)
    monkeypatch.setattr(deep.survey, "targets", lambda: (row,))
    monkeypatch.setattr(deep.survey, "_identity_index", lambda: {})
    monkeypatch.setattr(deep, "_reserve_news_call", lambda: False)
    result = deep.run(wait=False)
    assert result["status"] == "waiting_daily_limit"
    assert result["completed"] == 0 and result["unprocessed"] == 1


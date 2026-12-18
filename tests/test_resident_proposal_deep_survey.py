import resident_proposal_deep_survey as deep


def test_deep_search_chooses_query_from_first_pass_state():
    row = {"district": "노원구", "legalDong": "상계동", "name": "상계주공14단지"}
    assert deep._query(row, {"status": "no_evidence", "articles": 0}) == \
        "노원구 상계 상계주공14단지 주민 재건축 용적률 계획안"
    assert deep._query(row, {"status": "no_evidence", "articles": 30}) == \
        "노원구 상계 상계주공14단지 재건축 주민 추진위원회 주민제안"
    assert deep._query(row, {"status": "needs_review", "articles": 14}) == \
        "노원구 상계 상계주공14단지 재건축 주민 추진안 용적률"


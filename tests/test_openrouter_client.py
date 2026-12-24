from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
import sqlite3
from unittest.mock import Mock

import pytest
import requests

import analyze_real_estate
import openrouter_client as client
import resident_proposal_analysis as proposals


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    path = tmp_path / "meter.db"
    monkeypatch.setenv("OPENROUTER_LEDGER", str(path))
    monkeypatch.setenv("OPENROUTER_DAILY_USD", "0.50")
    monkeypatch.setattr(client.config, "OPENROUTER_API_KEY", "test-key")
    monkeypatch.setattr(proposals, "_PAUSE", 0)
    monkeypatch.setattr(requests, "post", Mock(side_effect=AssertionError("no network")))
    return path


def response(content="{}", cost=0.001):
    result = Mock(status_code=200)
    result.json.return_value = dict(id="generation", usage={"cost": cost, "prompt_tokens": 7, "completion_tokens": 4},
                                    choices=[{"message": {"content": content}}])
    return result


def call():
    return client.chat("trial", model="openai/gpt-6-luna", messages=[{"role": "user", "content": "private-text"}])


def test_accounting_for_both_consumers(ledger, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "secondary")
    monkeypatch.setenv("OPENROUTER_RESIDENT_MODEL", "upstage/solar-mini-4-5")
    data = {"items": [{"index": 0, "classification": "unclear", "quote": ""}]}
    requests.post.side_effect = [response(cost=0.000000123), response(json.dumps(data))]
    assert analyze_real_estate._generate_openrouter("private-text") == "{}"
    assert proposals.assess({}, [{"index": 0}]) == {0: ("unclear", "")}
    with sqlite3.connect(ledger) as db:
        assert db.execute("SELECT task, cost, input_tokens FROM calls ORDER BY id").fetchall() == [
            ("youtube", 123, 7), ("resident_survey", 1000000, 7)]
    assert all(v not in ledger.read_bytes() for v in (b"test-key", b"private-text"))
    req = requests.post.call_args.kwargs["json"]
    assert req["model"] == "upstage/solar-mini-4-5"
    assert req["provider"]["max_price"]["request"] == 0


def test_daily_limit_prevents_call_and_resets(ledger, monkeypatch):
    monkeypatch.setenv("OPENROUTER_DAILY_USD", "0.001")
    requests.post.side_effect = [response(), response()]
    call()
    with pytest.raises(client.BudgetError):
        call()
    assert proposals.assess({}, [{"index": 0}]) == {}
    assert requests.post.call_count == 1
    with sqlite3.connect(ledger) as db:
        yesterday = datetime.now(client.KST).date() - timedelta(days=1)
        db.execute("UPDATE calls SET day=?", (yesterday.isoformat(),))
    call()
    assert requests.post.call_count == 2


@pytest.mark.parametrize("error", [True, False])
def test_unknown_bill_stays_reserved(ledger, monkeypatch, error):
    monkeypatch.setenv("OPENROUTER_DAILY_USD", "0.001")
    requests.post.side_effect = [requests.Timeout() if error else response(cost=None)]
    if error:
        with pytest.raises(requests.Timeout):
            call()
    else:
        call()
    with pytest.raises(client.BudgetError):
        call()
    assert requests.post.call_count == 1


def test_invalid_output_is_still_charged(ledger):
    requests.post.side_effect = [response(content="")]
    with pytest.raises(ValueError):
        call()
    with sqlite3.connect(ledger) as db:
        assert db.execute("SELECT cost FROM calls").fetchone() == (1000000,)


def test_concurrent_reservations(ledger, monkeypatch):
    monkeypatch.setenv("OPENROUTER_DAILY_USD", "0.001")
    requests.post.side_effect = [response(cost=None)]

    def attempt(_):
        try:
            call()
            return True
        except client.BudgetError:
            return False

    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(attempt, range(16))) == 1
    assert requests.post.call_count == 1


def test_benchmark_resume_does_not_pay_again(ledger, tmp_path):
    import benchmark_resident_news as bench

    model = "openai/gpt-6-luna"
    row = dict(id=91, target="가상단지", title="가상단지 재건축", body="정비계획 공람이 시작됐다.")
    result = response(json.dumps({"label": "O", "evidence": "정비계획 공람이 시작됐다."}))
    result.json.return_value["model"] = model
    requests.post.side_effect = [result]
    bench.run(tmp_path, model, [row], 1)
    bench.run(tmp_path, model, [row], 1)
    with pytest.raises(ValueError, match="Changed sample"):
        bench.run(tmp_path, model, [dict(row, target="다른단지")], 1)
    assert requests.post.call_count == 1
    assert json.loads((tmp_path / "openai_gpt-6-luna/91.json").read_text())["exact"]

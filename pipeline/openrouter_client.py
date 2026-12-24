"""Meter text requests across local workers without storing messages or keys."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_UP
import json
import os
from pathlib import Path
import sqlite3

import requests

import config

KST = timezone(timedelta(hours=9))
# Hard provider price filters in USD per million tokens. Other text models
# have a conservative ceiling, including the legacy YouTube setting.
PRICES = {
    "upstage/solar-mini-4-5": (0.03, 0.12),
    "google/gemini-2.5-flash-lite": (0.10, 0.40),
    "openai/gpt-6-luna": (0.10, 0.50),
}
NANO = 10**9


class BudgetError(RuntimeError):
    pass


def _nano(value):
    amount = Decimal(str(value))
    if not amount.is_finite() or amount < 0:
        raise ValueError("Invalid USD amount")
    return int((amount * NANO).to_integral_value(rounding=ROUND_UP))


def _reserve(db, task, model, amount):
    limit = _nano(os.getenv("OPENROUTER_DAILY_USD", "0.50"))
    db.execute("BEGIN IMMEDIATE")
    db.execute("""CREATE TABLE IF NOT EXISTS calls (
        id INTEGER PRIMARY KEY, day TEXT, started TEXT, task TEXT, model TEXT,
        reserved INTEGER, cost INTEGER, status TEXT, generation TEXT,
        input_tokens INTEGER, output_tokens INTEGER)""")
    db.execute("CREATE INDEX IF NOT EXISTS calls_day ON calls(day)")
    now = datetime.now(KST)
    day = now.date().isoformat()
    used, = db.execute("SELECT COALESCE(SUM(COALESCE(cost,reserved)),0) FROM calls WHERE day=?",
                       (day,)).fetchone()
    if used + amount > limit:
        raise BudgetError("OpenRouter daily quota reached")
    row = db.execute("INSERT INTO calls(day,started,task,model,reserved,status) VALUES(?,?,?,?,?,?)",
                     (day, now.isoformat(), task, model, amount, "pending"))
    db.commit()
    return row.lastrowid


def chat(task, *, model, messages, max_tokens=1024, timeout=30, **options):
    if not config.OPENROUTER_API_KEY:
        raise RuntimeError("OpenRouter API 키가 없어요.")
    if not isinstance(max_tokens, int) or max_tokens <= 0:
        raise ValueError("Invalid token limit")
    prompt, completion = PRICES.get(model, (1, 5))
    payload = dict(options, model=model, messages=messages, max_tokens=max_tokens,
                   provider={"max_price": {"prompt": prompt, "completion": completion, "request": 0}})
    # Reserve conservatively for UTF-8 text, schema and chat framing.
    size = len(json.dumps(payload, ensure_ascii=False).encode()) + 1024
    hold = _nano((size * prompt + max_tokens * completion) / 1_000_000)
    path = Path(os.getenv("OPENROUTER_LEDGER", config.CACHE_DIR / "openrouter.sqlite3"))
    path.parent.mkdir(parents=True, exist_ok=True)
    headers = {"Authorization": f"Bearer {config.OPENROUTER_API_KEY}", "X-Title": config.OPENROUTER_TITLE}
    if config.OPENROUTER_REFERER:
        headers["HTTP-Referer"] = config.OPENROUTER_REFERER
    with closing(sqlite3.connect(path, timeout=10)) as db:
        ident = _reserve(db, task, model, hold)
        status, cost, usage, generation = "unknown", None, {}, None
        try:
            response = requests.post(config.OPENROUTER_BASE_URL.rstrip("/") + "/chat/completions",
                                     headers=headers, json=payload, timeout=timeout, allow_redirects=False)
            status = str(response.status_code)
            response.raise_for_status()
            data = response.json()
            generation = data.get("id")
            usage = data.get("usage") or {}
            if usage.get("cost") is not None:
                cost = _nano(usage["cost"])
            if not (data["choices"][0]["message"].get("content") or "").strip():
                raise ValueError("OpenRouter가 빈 응답을 반환했어요.")
            status = "ok" if cost is not None else "unpriced"
            return data
        finally:
            # Unknown charges (including timeouts) keep their reservation.
            db.execute("""UPDATE calls SET status=?,cost=?,generation=?,input_tokens=?,output_tokens=?
                          WHERE id=?""", (status, cost, generation, usage.get("prompt_tokens"),
                                         usage.get("completion_tokens"), ident))
            db.commit()

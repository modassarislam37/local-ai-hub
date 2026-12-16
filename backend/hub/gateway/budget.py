"""Per-API daily token budgets and usage-spike alerts.

Every gateway exchange adds its tokens to today's row for the key (UTC day). A key with a
``daily_token_limit`` is refused with HTTP 429 once today's total reaches it. A day that runs
far above the key's recent average raises one warning in the audit log.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from hub.core.audit import audit
from hub.core.timeutil import utcnow
from hub.database.engine import session_scope
from hub.database.models import ApiKey, ApiKeyUsageDaily

SPIKE_FACTOR = 3.0
SPIKE_MIN_TOKENS = 2000
SPIKE_MIN_HISTORY_DAYS = 3


def today() -> str:
    return utcnow().strftime("%Y-%m-%d")


def used_today(db: Session, key_id: int) -> int:
    row = db.get(ApiKeyUsageDaily, (key_id, today()))
    return (row.input_tokens + row.output_tokens) if row else 0


def over_budget(db: Session, key: ApiKey) -> str | None:
    """A refusal message when the key has spent its daily budget, else None."""
    if not key.daily_token_limit:
        return None
    used = used_today(db, key.id)
    if used >= key.daily_token_limit:
        return (f"Daily token budget of {key.daily_token_limit:,} used up ({used:,} today). "
                "It resets at 00:00 UTC, or raise it in Local AI Hub → My APIs.")
    return None


def record(key_id: int, input_tokens: int, output_tokens: int, *, estimated: bool = False) -> None:
    with session_scope() as db:
        day = today()
        row = db.get(ApiKeyUsageDaily, (key_id, day))
        if row is None:
            row = ApiKeyUsageDaily(api_key_id=key_id, day=day, requests=0, input_tokens=0, output_tokens=0,
                                   estimated=False, alerted=False)
            db.add(row)
        row.requests += 1
        row.input_tokens += max(0, input_tokens)
        row.output_tokens += max(0, output_tokens)
        row.estimated = row.estimated or estimated
        _spike_check(db, row)


def _spike_check(db: Session, row: ApiKeyUsageDaily) -> None:
    if row.alerted:
        return
    total = row.input_tokens + row.output_tokens
    if total < SPIKE_MIN_TOKENS:
        return
    since = (utcnow() - timedelta(days=7)).strftime("%Y-%m-%d")
    past = db.scalars(select(ApiKeyUsageDaily).where(ApiKeyUsageDaily.api_key_id == row.api_key_id,
                                                     ApiKeyUsageDaily.day >= since,
                                                     ApiKeyUsageDaily.day < row.day)).all()
    if len(past) < SPIKE_MIN_HISTORY_DAYS:
        return
    avg = sum(p.input_tokens + p.output_tokens for p in past) / len(past)
    if total > SPIKE_FACTOR * max(avg, 1):
        row.alerted = True
        key = db.get(ApiKey, row.api_key_id)
        audit("security", "api_usage_spike",
              f"API '{key.name if key else row.api_key_id}' used {total:,} tokens today, "
              f"{total / max(avg, 1):.1f}x its 7-day average of {avg:,.0f}", level="warning",
              details={"api_key_id": row.api_key_id, "today": total, "avg_7d": round(avg)}, db=db)


def history(db: Session, key_id: int, days: int = 30) -> list[dict[str, Any]]:
    since = (utcnow() - timedelta(days=days)).strftime("%Y-%m-%d")
    rows = db.scalars(select(ApiKeyUsageDaily).where(ApiKeyUsageDaily.api_key_id == key_id,
                                                     ApiKeyUsageDaily.day >= since).order_by(ApiKeyUsageDaily.day))
    return [{"day": r.day, "requests": r.requests, "input_tokens": r.input_tokens, "output_tokens": r.output_tokens,
             "estimated": r.estimated, "alerted": r.alerted} for r in rows]

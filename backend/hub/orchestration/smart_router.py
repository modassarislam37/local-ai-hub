"""Smart router: the virtual model ``auto`` picks a model per request.

Adapted from VNX orchestration's smart router (MIT): a cheap deterministic classifier turns the
request text into a task class, candidates are filtered by hard constraints (private requests
never leave the device), then ranked by what the receipt ledger has measured for each model:
success rate, latency and how often it needed a second look. The decision itself is recorded
as a ``route.decision`` receipt, so you can see why a model was chosen.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from hub.core.timeutil import utcnow
from hub.database import ledger
from hub.database.models import LedgerReceipt, ModelRecord, Provider

AUTO = "auto"
LOCAL_BONUS = 15  # larger than a task-fit hint (12): cloud wins only on a clearly better record

# Ordered: first match wins. Kept small and readable on purpose; tests pin the behaviour.
_CLASSES: list[tuple[str, re.Pattern[str]]] = [
    ("private", re.compile(r"\b(password|passport|bank|salary|medical|diagnos\w*|ssn|social security|"
                           r"private|confidential|secret|my (?:health|finances|address|id))\b", re.I)),
    ("coding", re.compile(r"```|\b(code|function|bug|debug|stack ?trace|exception|compile|refactor|python|"
                          r"javascript|typescript|sql|regex|api|class|unit test|error:)\b", re.I)),
    ("analysis", re.compile(r"\b(analy[sz]e|compare|evaluate|explain why|pros and cons|trade-?offs?|summari[sz]e|"
                            r"research|plan|strategy|step by step|reason)\b", re.I)),
    ("creative", re.compile(r"\b(write|story|poem|lyrics|slogan|tagline|email|essay|blog|rewrite|tone)\b", re.I)),
]

# Preference per class: which model traits matter. Names are matched as substrings, lower case.
_HINTS: dict[str, tuple[str, ...]] = {
    "coding": ("coder", "code", "qwen", "deepseek", "sonnet", "opus", "gpt"),
    "analysis": ("qwen3", "opus", "sonnet", "gpt", "gemini", "deepseek", "r1"),
    "creative": ("llama", "sonnet", "gpt", "gemma", "mistral"),
    "quick": ("mini", "small", "haiku", "flash", "3b", "1b", "llama3.2", "gemma"),
    "private": (),
    "general": (),
}


def classify(text: str) -> str:
    text = text or ""
    for name, rx in _CLASSES:
        if rx.search(text):
            return name
    return "quick" if len(text) < 80 else "general"


@dataclass
class Candidate:
    provider: Provider
    model: str
    score: float
    why: str


def _stats(db: Session, days: int = 14) -> dict[tuple[str, str], dict[str, float]]:
    since = (utcnow() - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    rows = db.execute(select(
        LedgerReceipt.provider, LedgerReceipt.model, func.count(),
        func.sum(func.iif(LedgerReceipt.status == "failed", 1, 0)),
        func.sum(func.iif(LedgerReceipt.decision == "investigate", 1, 0)),
        func.avg(LedgerReceipt.duration_ms),
    ).where(LedgerReceipt.event_type == "model.call", LedgerReceipt.ts >= since)
        .group_by(LedgerReceipt.provider, LedgerReceipt.model))
    return {(p, m): {"n": n, "fail": f or 0, "inv": inv or 0, "ms": avg or 0} for p, m, n, f, inv, avg in rows}


def _feedback(db: Session, task_class: str, days: int = 30) -> dict[tuple[str, str], tuple[int, int]]:
    """(provider, model) -> (👍, 👎) for this task type."""
    from hub.database.models import ChatFeedback

    since = utcnow() - timedelta(days=days)
    rows = db.execute(select(ChatFeedback.provider, ChatFeedback.model, ChatFeedback.rating, func.count())
                      .where(ChatFeedback.task_class == task_class, ChatFeedback.created_at >= since)
                      .group_by(ChatFeedback.provider, ChatFeedback.model, ChatFeedback.rating)).all()
    out: dict[tuple[str, str], tuple[int, int]] = {}
    for prov, model, rating, n in rows:
        up, down = out.get((prov, model), (0, 0))
        out[(prov, model)] = (up + n, down) if rating > 0 else (up, down + n)
    return out


PROMOTED_BONUS = 40  # Autopilot promoted this model for the task type: it wins unless clearly failing


def rank(db: Session, text: str, *, allow_cloud: bool = True, exclude_kinds: tuple[str, ...] = ()
         ) -> tuple[str, list[Candidate]]:
    task_class = classify(text)
    q = select(ModelRecord).join(Provider).where(
        ModelRecord.available.is_(True), Provider.enabled.is_(True), Provider.status == "online")
    if exclude_kinds:
        q = q.where(Provider.kind.not_in(exclude_kinds))
    if not allow_cloud or task_class == "private":
        q = q.where(Provider.is_cloud.is_(False))
    stats = _stats(db)
    hints = _HINTS.get(task_class, ())
    ratings = _feedback(db, task_class)
    from hub.autopilot import service as autopilot

    promoted = autopilot.routing_for(db, task_class).get("promoted")
    out: list[Candidate] = []
    for rec in db.scalars(q):
        p, name = rec.provider, rec.name
        if "embed" in name.lower():
            continue  # embedding models cannot chat
        s = stats.get((p.name, name))
        why = []
        # Laplace-smoothed success rate: unknown models start at a neutral 0.75, not 0 or 1.
        success = ((s["n"] - s["fail"]) + 3) / (s["n"] + 4) if s else 0.75
        score = 100 * success
        why.append(f"success {success:.0%}" + (f" over {s['n']} calls" if s else " (no history)"))
        if s and s["n"]:
            score -= 15 * (s["inv"] / s["n"])
            latency_penalty = min(20.0, s["ms"] / 1000)  # up to -20 for slow models
            score -= latency_penalty if task_class == "quick" else latency_penalty / 2
            why.append(f"avg {s['ms'] / 1000:.1f}s")
        if hints and any(h in name.lower() for h in hints):
            score += 12
            why.append(f"suits {task_class}")
        if not p.is_cloud:
            score += LOCAL_BONUS  # local first: free and private; a fitting cloud model must earn it
        up, down = ratings.get((p.name, name), (0, 0))
        if up + down:  # your 👍/👎 for this task type: up to ±25 (your judgement beats "it did not crash")
            score += 50 * ((up + 1) / (up + down + 2) - 0.5) * min(1.0, (up + down) / 5)
            why.append(f"rated {up}👍 {down}👎 for {task_class}")
        if promoted and promoted["model"] == name and promoted.get("provider_id") in (None, p.id):
            score += PROMOTED_BONUS
            why.append(f"Autopilot's model for {task_class}")
        if p.kind == "test":
            score -= 50
        out.append(Candidate(p, name, round(score, 2), ", ".join(why)))
    out.sort(key=lambda c: c.score, reverse=True)
    return task_class, out


def decide(db: Session, text: str, *, allow_cloud: bool = True, exclude_kinds: tuple[str, ...] = ()
           ) -> tuple[str, list[Candidate]]:
    """Rank and write a ``route.decision`` receipt (top three candidates, never the text)."""
    task_class, ranked = rank(db, text, allow_cloud=allow_cloud, exclude_kinds=exclude_kinds)
    from hub.autopilot import service as autopilot

    trial = autopilot.pick_canary(task_class, autopilot.routing_for(db, task_class))
    if trial:  # this request is part of a trial: the new model answers it
        i = next((i for i, c in enumerate(ranked) if c.model == trial), None)
        if i:
            c = ranked.pop(i)
            ranked.insert(0, Candidate(c.provider, c.model, c.score, c.why + ", Autopilot trial"))
    ledger.append("route.decision", status="info", actor="smart_router",
                  provider=ranked[0].provider.name if ranked else None, model=ranked[0].model if ranked else None,
                  payload={"class": task_class, "candidates": [
                      {"provider": c.provider.name, "model": c.model, "score": c.score, "why": c.why}
                      for c in ranked[:3]]})
    return task_class, ranked


def explain(db: Session, text: str, allow_cloud: bool = True) -> dict[str, Any]:
    from hub.providers.router import SUBSCRIPTION_KINDS  # same exclusions as the real `auto` route

    task_class, ranked = rank(db, text, allow_cloud=allow_cloud, exclude_kinds=SUBSCRIPTION_KINDS)
    return {"class": task_class, "candidates": [
        {"provider": c.provider.name, "model": c.model, "score": c.score, "why": c.why} for c in ranked[:10]]}

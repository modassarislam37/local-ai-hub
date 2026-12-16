"""Autopilot: the hub improves its own models from your feedback.

Each day (at ``autopilot_hour``) it:

1. **Reads the signal.** Your 👍 / 👎 on chat replies, grouped by task type (coding, analysis,
   creative, quick, general; the smart router's classes).
2. **Finds the weakest task type**: the most 👎 (smoothed), with at least ``autopilot_min_ratings``
   ratings, no trial already running for it and no Autopilot training for it in the last 3 days.
3. **Trains for it** in the Training Center: a program per task type, whose teachers write lessons
   aimed at the questions you rated 👎, plus the replies you rated 👍 as ready-approved lessons.
   Teachers and judge are local models only: your chats never leave this machine.
4. **Trials the result.** When a round produces a model that beats its predecessor on the exam,
   it gets ``autopilot_canary_share`` of `auto` requests of that type. Once it has enough ratings it
   is promoted (the router prefers it for that type) or rolled back if rated worse.

Every step writes a receipt to the ledger (``autopilot.*``). Nothing runs until you turn it on.
"""
from __future__ import annotations

import logging
import random
import time
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

from hub.core.audit import audit
from hub.core.events import bus
from hub.core.settings_store import get_setting, set_setting
from hub.core.timeutil import utcnow
from hub.database import ledger
from hub.database.engine import session_scope
from hub.database.models import (
    AutopilotAssignment,
    ChatFeedback,
    LedgerReceipt,
    Message,
    ModelRecord,
    Provider,
    TrainingExample,
    TrainingProgram,
    TrainingRun,
)

log = logging.getLogger("hub.autopilot")

CLASSES = ("coding", "analysis", "creative", "quick", "general")  # never "private"
GOALS = {
    "coding": "Write correct, idiomatic code and explain programming problems precisely and concisely.",
    "analysis": "Analyse, compare and plan carefully, with sound step-by-step reasoning and clear conclusions.",
    "creative": "Write engaging, well-crafted text in exactly the tone and format the user asks for.",
    "quick": "Answer short questions directly, correctly and briefly.",
    "general": "Give helpful, accurate, well-organised answers to everyday questions.",
}
PROGRAM_PREFIX = "Autopilot · "
COOLDOWN = timedelta(days=3)
_last_trials = 0.0
WEAK_AT = 0.25  # smoothed share of 👎 that makes a task type worth training


# --------------------------------------------------------------------------- signal
def _smoothed_down(up: int, down: int) -> float:
    return (down + 1) / (up + down + 4)  # 1 in 4 prior: a single 👎 is not a crisis


def pairs(db: Session, task_class: str, rating: int, limit: int = 20, since: datetime | None = None
          ) -> list[tuple[str, str, str]]:
    """(user prompt, assistant reply, model) for rated replies of one task type, newest first."""
    q = select(ChatFeedback).where(ChatFeedback.task_class == task_class, ChatFeedback.rating == rating)
    if since is not None:
        q = q.where(ChatFeedback.created_at >= since)
    out = []
    for fb in db.scalars(q.order_by(ChatFeedback.id.desc()).limit(limit)):
        reply = db.get(Message, fb.message_id)
        if reply is None:
            continue
        prompt = db.scalar(select(Message.content).where(
            Message.conversation_id == reply.conversation_id, Message.id < reply.id, Message.role == "user")
            .order_by(Message.id.desc()))
        if prompt:
            out.append((prompt, reply.content, fb.model))
    return out


def analyze(db: Session, days: int = 30) -> list[dict[str, Any]]:
    """Per task type: ratings, 👎 share, per-model breakdown and what Autopilot thinks of it."""
    since = utcnow() - timedelta(days=days)
    rows = db.execute(select(ChatFeedback.task_class, ChatFeedback.model, ChatFeedback.rating, func.count())
                      .where(ChatFeedback.created_at >= since)
                      .group_by(ChatFeedback.task_class, ChatFeedback.model, ChatFeedback.rating)).all()
    min_n = int(get_setting("autopilot_min_ratings", db))
    active = {a.task_class: a for a in db.scalars(select(AutopilotAssignment).where(
        AutopilotAssignment.status == "canary"))}
    out = []
    for cls in CLASSES:
        up = sum(n for c, _, r, n in rows if c == cls and r > 0)
        down = sum(n for c, _, r, n in rows if c == cls and r < 0)
        models: dict[str, dict[str, int]] = {}
        for c, m, r, n in rows:
            if c == cls:
                models.setdefault(m, {"up": 0, "down": 0})["up" if r > 0 else "down"] += n
        weakness = round(_smoothed_down(up, down), 3)
        prog = db.scalar(select(TrainingProgram).where(TrainingProgram.name == PROGRAM_PREFIX + cls))
        if cls in active:
            state = "on trial"
        elif prog is not None and prog.status == "training":
            state = "training"
        elif up + down < min_n:
            state = "needs ratings"
        elif weakness >= WEAK_AT:
            state = "weak"
        else:
            state = "good"
        out.append({"task_class": cls, "goal": GOALS[cls], "up": up, "down": down, "ratings": up + down,
                    "weakness": weakness, "state": state, "models": models,
                    "program_id": prog.id if prog else None})
    return out


# --------------------------------------------------------------------------- choosing models
def _local_models(db: Session) -> list[tuple[int, str]]:
    rows = db.execute(select(ModelRecord.provider_id, ModelRecord.name).join(Provider).where(
        Provider.enabled.is_(True), Provider.is_cloud.is_(False), Provider.kind == "ollama",
        ModelRecord.available.is_(True))).all()
    return [(pid, name) for pid, name in rows if "embed" not in name.lower()]


def choose_trainee(db: Session) -> tuple[int, str] | None:
    """The local model to improve: the setting, else the most-rated local model Ollama can re-import."""
    from hub.training import service as training

    local = _local_models(db)
    wanted = str(get_setting("autopilot_trainee", db) or "").strip()
    if wanted:
        return next(((p, n) for p, n in local if n == wanted or n.split(":")[0] == wanted), None)
    usable = [(p, n) for p, n in local if training.importable_preset(n) and training.suggest_base_model(n)]
    if not usable:
        return None
    counts = dict(db.execute(select(ChatFeedback.model, func.count()).group_by(ChatFeedback.model)).all())
    return max(usable, key=lambda pn: counts.get(pn[1], 0))


def _local_ref(pid: int, name: str) -> dict[str, Any]:
    return {"type": "model", "provider_id": pid, "model": name}


def choose_staff(db: Session, trainee: str) -> tuple[list[dict], dict]:
    """Teachers and judge: local models only (your chats are their material). Prefer models other than
    the trainee; it can still teach itself when it is the only one."""
    local = _local_models(db)
    others = [(p, n) for p, n in local if n != trainee] or local
    teachers = [_local_ref(p, n) for p, n in others[:3]]
    wanted = str(get_setting("autopilot_judge", db) or "").strip()
    judge = next((_local_ref(p, n) for p, n in local if wanted and (n == wanted or n.split(":")[0] == wanted)), None)
    if judge is None:
        judge = teachers[-1] if len(teachers) > 1 else teachers[0]
    return teachers, judge


# --------------------------------------------------------------------------- the daily cycle
def _receipt(event: str, status: str = "ok", **payload: Any) -> None:
    ledger.append(f"autopilot.{event}", status=status, actor="autopilot", payload=payload)
    bus.publish("autopilot.updated", {"event": event, **payload})


def run_cycle(force: bool = False) -> dict[str, Any]:
    """One Autopilot pass. Returns what it did (also recorded in the ledger)."""
    from hub.training import service as training

    if not force and not get_setting("autopilot_enabled"):
        return {"action": "none", "reason": "Autopilot is off"}
    report: dict[str, Any] = {"trials": check_trials()}
    with session_scope() as db:
        if training.active_run(db) is not None:
            report.update(action="none", reason="a training round is already running")
            return report
        analysis = analyze(db)
        recent = {p.name for p in db.scalars(select(TrainingProgram).join(TrainingRun).where(
            TrainingProgram.name.like(PROGRAM_PREFIX + "%"), TrainingRun.created_at >= utcnow() - COOLDOWN))}
        weak = [a for a in analysis if a["state"] == "weak" and PROGRAM_PREFIX + a["task_class"] not in recent]
        report["analysis"] = [{k: a[k] for k in ("task_class", "ratings", "weakness", "state")} for a in analysis]
        if not weak:
            report.update(action="none", reason="no weak task type with enough ratings (or all are cooling down)")
            _receipt("cycle", "info", **report)
            return report
        target = max(weak, key=lambda a: a["weakness"])
        cls = target["task_class"]
        trainee = choose_trainee(db)
        if trainee is None:
            report.update(action="none", reason="no local model Ollama can re-import after training "
                                                "(install a Qwen3 or Llama 3 model, e.g. `ollama pull qwen3:8b`)")
            _receipt("cycle", "info", **report)
            return report
        pid_trainee, trainee_name = trainee
        teachers, judge = choose_staff(db, trainee_name)
        liked = pairs(db, cls, 1, limit=40)
        disliked = pairs(db, cls, -1, limit=15)
        prog = db.scalar(select(TrainingProgram).where(TrainingProgram.name == PROGRAM_PREFIX + cls))
        base = (prog.base_model if prog is not None and prog.trainee_model == trainee_name else "") \
            or training.suggest_base_model(trainee_name) or ""
        if not base:
            report.update(action="none", reason=f"no fine-tunable weights known for {trainee_name}; choose a Qwen3 "
                                                "or Llama 3 trainee, or set base weights on the Autopilot program")
            _receipt("cycle", "info", **report)
            return report
        kb_id = int(get_setting("autopilot_knowledge_base_id", db) or 0) or None
        config = {"examples_per_skill": 8, "exam_per_skill": 3, "min_score": 7, "target_score": 8.0,
                  "max_rounds": 2, "auto_continue": True, "knowledge_base_id": kb_id,
                  "focus_prompts": [p[:600] for p, _, _ in disliked]}
        if prog is None:
            prog = TrainingProgram(name=PROGRAM_PREFIX + cls, goal=GOALS[cls], skills=[], method="lora",
                                   trainee_model=trainee_name, trainee_provider_id=pid_trainee,
                                   base_model=base,
                                   output_name=f"autopilot-{cls}", teachers=teachers, judge=judge, config=config)
            db.add(prog)
            db.flush()
        else:
            prog.teachers, prog.judge, prog.base_model = teachers, judge, base
            prog.config = {**(prog.config or {}), **config}
            if prog.status in ("graduated", "failed"):
                prog.status = "idle"  # new feedback: there is more to learn
        added = sum(training._add_example(db, prog.id, None, "from your 👍", p, r, "you (👍 in chat)", "train",
                                          verdict="accepted") for p, r, _ in liked)
        program_id = prog.id
    try:
        run_id = training.start_round(program_id)
    except Exception as exc:  # noqa: BLE001
        report.update(action="none", reason=f"could not start training: {exc}")
        _receipt("cycle", "failed", **report)
        return report
    report.update(action="training", task_class=cls, program_id=program_id, run_id=run_id,
                  trainee=trainee_name, liked_lessons_added=added, focus_prompts=len(disliked))
    audit("agent", "autopilot_training", f"Autopilot is training '{trainee_name}' for {cls} "
                                         f"({target['down']} 👎 / {target['up']} 👍)")
    _receipt("cycle", **report)
    return report


# --------------------------------------------------------------------------- trials
def check_trials() -> list[dict[str, Any]]:
    """Start trials for newly trained models, and decide the trials that have enough ratings."""
    out: list[dict[str, Any]] = []
    with session_scope() as db:
        share = float(get_setting("autopilot_canary_share", db))
        for prog in db.scalars(select(TrainingProgram).where(TrainingProgram.name.like(PROGRAM_PREFIX + "%"),
                                                              TrainingProgram.current_model.is_not(None))):
            cls = prog.name.removeprefix(PROGRAM_PREFIX)
            seen = db.scalar(select(AutopilotAssignment.id).where(AutopilotAssignment.model == prog.current_model,
                                                                  AutopilotAssignment.task_class == cls))
            if seen is not None or prog.status == "training":
                continue
            for old in db.scalars(select(AutopilotAssignment).where(AutopilotAssignment.task_class == cls,
                                                                    AutopilotAssignment.status == "canary")):
                old.status, old.decided_at = "replaced", utcnow()
            pid = db.scalar(select(ModelRecord.provider_id).where(ModelRecord.name == prog.current_model))
            db.add(AutopilotAssignment(task_class=cls, model=prog.current_model, provider_id=pid,
                                       program_id=prog.id, status="canary", share=share))
            out.append({"trial_started": prog.current_model, "task_class": cls})
        min_n = max(1, int(get_setting("autopilot_min_ratings", db)))
        for a in db.scalars(select(AutopilotAssignment).where(AutopilotAssignment.status == "canary")):
            verdict = _judge_trial(db, a, min_n)
            a.verdict = verdict
            if verdict["decision"] in ("promote", "rollback"):
                _decide(db, a, verdict["decision"], verdict)
                out.append({"trial": a.model, "task_class": a.task_class, "decision": verdict["decision"]})
    for item in out:
        _receipt("trial", **item)
    return out


def _judge_trial(db: Session, a: AutopilotAssignment, min_n: int) -> dict[str, Any]:
    def counts(model_filter) -> tuple[int, int]:  # noqa: ANN001
        rows = db.execute(select(ChatFeedback.rating, func.count()).where(
            ChatFeedback.task_class == a.task_class, ChatFeedback.created_at >= a.started_at, model_filter)
            .group_by(ChatFeedback.rating)).all()
        return sum(n for r, n in rows if r > 0), sum(n for r, n in rows if r < 0)

    cu, cd = counts(ChatFeedback.model == a.model)
    iu, idn = counts(ChatFeedback.model != a.model)
    if iu + idn < min_n:  # few ratings for the others since the trial began: compare with before it
        rows = db.execute(select(ChatFeedback.rating, func.count()).where(
            ChatFeedback.task_class == a.task_class, ChatFeedback.model != a.model,
            ChatFeedback.created_at < a.started_at, ChatFeedback.created_at >= a.started_at - timedelta(days=30))
            .group_by(ChatFeedback.rating)).all()
        iu += sum(n for r, n in rows if r > 0)
        idn += sum(n for r, n in rows if r < 0)
    calls = db.execute(select(LedgerReceipt.status, func.count()).where(
        LedgerReceipt.event_type == "model.call", LedgerReceipt.model == a.model,
        LedgerReceipt.ts >= a.started_at.strftime("%Y-%m-%dT%H:%M:%S")).group_by(LedgerReceipt.status)).all()
    total = sum(n for _, n in calls)
    failed = sum(n for s, n in calls if s == "failed")
    v = {"trial_up": cu, "trial_down": cd, "others_up": iu, "others_down": idn,
         "trial_bad": round(_smoothed_down(cu, cd), 3), "others_bad": round(_smoothed_down(iu, idn), 3),
         "calls": total, "failed": failed}
    if total >= 5 and failed / total > 0.2:
        v["decision"], v["why"] = "rollback", f"{failed} of {total} calls failed"
    elif cu + cd < min_n:
        v["decision"], v["why"] = "wait", f"{cu + cd} of {min_n} ratings so far"
    elif v["trial_bad"] <= v["others_bad"] + 0.05:
        v["decision"], v["why"] = "promote", "rated at least as well as the models it competes with"
    else:
        v["decision"], v["why"] = "rollback", "rated worse than the models it competes with"
    return v


def _decide(db: Session, a: AutopilotAssignment, decision: str, verdict: dict | None = None) -> None:
    if decision == "promote":
        for old in db.scalars(select(AutopilotAssignment).where(AutopilotAssignment.task_class == a.task_class,
                                                                AutopilotAssignment.status == "promoted",
                                                                AutopilotAssignment.id != a.id)):
            old.status, old.decided_at = "replaced", utcnow()
        a.status, a.share = "promoted", 1.0
    else:
        a.status = "rolled_back"
    a.decided_at = utcnow()
    if verdict is not None:
        a.verdict = verdict
    msg = f"Autopilot {a.status.replace('_', ' ')} {a.model} for {a.task_class}"
    action = f"autopilot_{a.status}"
    # audit() writes in its own session: only after this transaction commits (SQLite has one writer)
    event.listen(db, "after_commit", lambda _s: audit("agent", action, msg), once=True)


def decide_manually(assignment_id: int, decision: str) -> dict[str, Any]:
    with session_scope() as db:
        a = db.get(AutopilotAssignment, assignment_id)
        if a is None:
            raise LookupError("assignment not found")
        if decision == "promote" and a.status not in ("canary", "rolled_back", "replaced"):
            raise ValueError(f"cannot promote a model that is {a.status}")
        if decision == "rollback" and a.status not in ("canary", "promoted"):
            raise ValueError(f"cannot roll back a model that is {a.status}")
        _decide(db, a, decision, {**(a.verdict or {}), "decision": decision, "why": "decided by you"})
        out = assignment_dict(a)
    _receipt("trial", trial=out["model"], task_class=out["task_class"], decision=decision, manual=True)
    return out


# --------------------------------------------------------------------------- routing
def routing_for(db: Session, task_class: str) -> dict[str, Any]:
    """What the smart router should do for this task type: promoted model and/or a model on trial."""
    rows = db.scalars(select(AutopilotAssignment).where(AutopilotAssignment.task_class == task_class,
                                                        AutopilotAssignment.status.in_(("canary", "promoted"))))
    out: dict[str, Any] = {}
    for a in rows:
        out[a.status] = {"model": a.model, "provider_id": a.provider_id, "share": a.share}
    return out


def pick_canary(task_class: str, routing: dict[str, Any]) -> str | None:
    c = routing.get("canary")
    if c and random.random() < float(c["share"]):  # noqa: S311 - traffic split, not security
        return c["model"]
    return None


# --------------------------------------------------------------------------- schedule
def due(now: datetime | None = None) -> bool:
    """True once a day, at or after ``autopilot_hour`` local time."""
    if not get_setting("autopilot_enabled"):
        return False
    now = now or datetime.now()
    if now.hour < int(get_setting("autopilot_hour")):
        return False
    return str(get_setting("autopilot_last_cycle") or "") != now.date().isoformat()


def tick() -> dict[str, Any] | None:
    """Called by the maintenance loop every minute: hourly trial checks, the daily cycle when due."""
    if not get_setting("autopilot_enabled"):
        return None
    if due():
        with session_scope() as db:
            set_setting("autopilot_last_cycle", datetime.now().date().isoformat(), db)
        return run_cycle()
    global _last_trials
    if time.monotonic() - _last_trials >= 3600:
        _last_trials = time.monotonic()
        check_trials()
    return None


# --------------------------------------------------------------------------- views
def assignment_dict(a: AutopilotAssignment) -> dict[str, Any]:
    return {"id": a.id, "task_class": a.task_class, "model": a.model, "program_id": a.program_id,
            "status": a.status, "share": a.share, "verdict": a.verdict or {},
            "started_at": a.started_at.isoformat(), "decided_at": a.decided_at.isoformat() if a.decided_at else None}


def overview(db: Session) -> dict[str, Any]:
    keys = ("autopilot_enabled", "autopilot_hour", "autopilot_trainee", "autopilot_judge",
            "autopilot_knowledge_base_id", "autopilot_canary_share", "autopilot_min_ratings", "autopilot_last_cycle")
    trainee = choose_trainee(db)
    activity = db.scalars(select(LedgerReceipt).where(LedgerReceipt.event_type.like("autopilot.%"))
                          .order_by(LedgerReceipt.id.desc()).limit(30)).all()
    totals = dict(db.execute(select(ChatFeedback.rating, func.count()).group_by(ChatFeedback.rating)).all())
    return {"settings": {k: get_setting(k, db) for k in keys},
            "trainee": trainee[1] if trainee else None,
            "local_models": sorted({n for _, n in _local_models(db)}),
            "feedback": {"up": totals.get(1, 0), "down": totals.get(-1, 0)},
            "analysis": analyze(db),
            "assignments": [assignment_dict(a) for a in db.scalars(
                select(AutopilotAssignment).order_by(AutopilotAssignment.id.desc()).limit(50))],
            "programs": [{"id": p.id, "name": p.name, "status": p.status, "current_model": p.current_model,
                          "best_score": p.best_score} for p in db.scalars(
                select(TrainingProgram).where(TrainingProgram.name.like(PROGRAM_PREFIX + "%")))],
            "activity": [ledger.receipt_dict(r) for r in activity]}

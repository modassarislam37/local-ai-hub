"""E4 · Does 👍/👎 feedback route requests to better models?

1. Every candidate model answers every task once (GSM8K maths + MBPP Python), scored objectively;
   MBPP code runs in the sandbox. This is the only part that calls models.
2. Simulation, repeated over ``--seeds`` random orders of the same tasks: for each task the hub's real
   smart router (``smart_router.rank``, with the run's feedback table) picks a model; a simulated user
   rates the reply 👍 if it was right and 👎 if not, exactly as the chat feedback endpoint stores it.

Policies compared: ``hub`` (with feedback), ``static`` (the same router, no feedback), ``random``,
``best_single`` (the best model overall, in hindsight) and ``oracle_class`` (the best model per task
type, in hindsight: the most routing by task type can achieve). Reported: accuracy (mean over seeds,
95% CI), learning curve, and how often the hub picks the per-class best model.
"""
from __future__ import annotations

import random
from typing import Any

from experiments.bench import datasets, harness, metrics, prompts, sandbox
from experiments.bench.harness import Recorder, ask, gather_limited, log


async def _outcomes(args: Any, rec: Recorder, tasks: list) -> None:  # noqa: ANN001
    async def one(m, it):  # noqa: ANN001, ANN202
        key = f"outcome|{m}|{it.id}"
        if key in rec.done:
            return
        if it.id.startswith("gsm8k"):
            r = await ask(m, prompts.math(it.prompt), max_tokens=1024, purpose="exp:e4")
            ok = metrics.gsm8k_correct(r.text, it.answer)
            err = ""
        else:
            r = await ask(m, prompts.code(it.prompt, it.meta["tests"][0]), max_tokens=1024, purpose="exp:e4")
            res = sandbox.run_tests(sandbox.extract_code(r.text), it.meta["tests"], it.meta["imports"],
                                    unsafe=args.unsafe_exec)
            ok, err = bool(res["passed"]), str(res["error"])
        rec.add(key, kind="outcome", model=m, item=it.id, correct=ok, error=err, seconds=round(r.seconds, 2))

    await gather_limited(args.concurrency, [one(m, it) for m in args.models for it in tasks])


def _reset_feedback() -> int:
    from sqlalchemy import delete

    from hub.database.engine import session_scope
    from hub.database.models import ChatFeedback, Conversation

    with session_scope() as db:
        db.execute(delete(ChatFeedback))
        conv = Conversation(title="E4 simulation")
        db.add(conv)
        db.flush()
        return conv.id


def _rate(conv_id: int, provider: str, model: str, task_class: str, good: bool) -> None:
    from hub.database.engine import session_scope
    from hub.database.models import ChatFeedback, Message

    with session_scope() as db:
        m = Message(conversation_id=conv_id, role="assistant", content="(simulated)", model_name=model, meta={})
        db.add(m)
        db.flush()
        db.add(ChatFeedback(message_id=m.id, conversation_id=conv_id, provider=provider, model=model,
                            task_class=task_class, rating=1 if good else -1))


def _pick(prompt: str, candidates: list[str]) -> tuple[str, str, str]:
    """(task class, provider name, model) the hub's smart router chooses among the candidates."""
    from hub.database.engine import session_scope
    from hub.orchestration import smart_router

    with session_scope() as db:
        cls, ranked = smart_router.rank(db, prompt, allow_cloud=False)
        best = next(c for c in ranked if c.model in candidates)
        return cls, best.provider.name, best.model


async def run(args: Any, run_dir) -> None:  # noqa: ANN001
    from hub.orchestration import smart_router

    rec = Recorder(run_dir / "items.jsonl")
    tasks = datasets.gsm8k("test", n=args.n_math, seed=args.seed) + datasets.mbpp(n=args.n_code, seed=args.seed)
    log(f"E4: {len(tasks)} tasks × {len(args.models)} models (answers scored objectively)")
    await _outcomes(args, rec, tasks)
    correct = {(r["model"], r["item"]): r["correct"] for r in rec.where(kind="outcome")}
    text = {it.id: (prompts.math(it.prompt) if it.id.startswith("gsm8k")
                    else prompts.code(it.prompt, it.meta["tests"][0])) for it in tasks}
    cls_of = {it.id: smart_router.classify(text[it.id]) for it in tasks}

    # hindsight baselines
    classes = sorted(set(cls_of.values()))
    best_class = {c: max(args.models, key=lambda m: sum(correct[(m, i)] for i in cls_of if cls_of[i] == c))
                  for c in classes}
    best_single = max(args.models, key=lambda m: sum(correct[(m, i)] for i in cls_of))
    # every model tied for best on a task type counts as a best pick
    tied_best = {c: {m for m in args.models if sum(correct[(m, i)] for i in cls_of if cls_of[i] == c)
                     == sum(correct[(best_class[c], i)] for i in cls_of if cls_of[i] == c)} for c in classes}

    log(f"E4: simulating {args.seeds} random orders")
    _reset_feedback()
    static = {i: _pick(text[i], args.models)[2] for i in cls_of}  # router without any feedback
    runs = []
    for s in range(args.seeds):
        order = [it.id for it in tasks]
        random.Random(args.seed * 1000 + s).shuffle(order)
        conv = _reset_feedback()
        rng = random.Random(s)
        steps = []
        for i in order:
            cls, prov, model = _pick(text[i], args.models)
            ok = correct[(model, i)]
            _rate(conv, prov, model, cls, ok)
            steps.append({"item": i, "class": cls, "hub": model, "hub_ok": ok,
                          "static_ok": correct[(static[i], i)],
                          "random_ok": correct[(rng.choice(args.models), i)],
                          "best_single_ok": correct[(best_single, i)],
                          "oracle_ok": correct[(best_class[cls_of[i]], i)],
                          "picked_best": model in tied_best[cls_of[i]]})
        runs.append(steps)
    rec.add(f"sim|{args.seeds}|{len(tasks)}", kind="sim", runs=runs, best_class=best_class, best_single=best_single,
            classes={c: sum(1 for i in cls_of if cls_of[i] == c) for c in classes})
    summarize(rec, run_dir, args, runs, best_class, best_single, cls_of)


def summarize(rec: Recorder, run_dir, args: Any, runs, best_class, best_single, cls_of) -> dict:  # noqa: ANN001
    pol = ["hub", "static", "random", "best_single", "oracle"]
    acc = {p: metrics.bootstrap_ci([metrics.mean([float(st[f"{p}_ok"]) for st in r]) for r in runs]) for p in pol}
    window = max(10, len(runs[0]) // 10)
    curve = []
    for start in range(0, len(runs[0]), window):
        curve.append({"from": start + 1, "to": min(len(runs[0]), start + window),
                      "hub": metrics.mean([metrics.mean([float(st["hub_ok"]) for st in r[start:start + window]]) for r in runs]),
                      "static": metrics.mean([metrics.mean([float(st["static_ok"]) for st in r[start:start + window]]) for r in runs]),
                      "picked_best": metrics.mean([metrics.mean([float(st["picked_best"]) for st in r[start:start + window]]) for r in runs])})
    per_model = {m: metrics.mean([float(r["correct"]) for r in rec.where(kind="outcome", model=m)]) for m in args.models}
    by_class: dict[str, dict[str, float]] = {}
    for c in sorted(set(cls_of.values())):
        ids = [i for i in cls_of if cls_of[i] == c]
        by_class[c] = {m: metrics.mean([float(r["correct"]) for r in rec.where(kind="outcome", model=m) if r["item"] in ids])
                       for m in args.models}
        by_class[c]["n"] = len(ids)
    out = {"accuracy": acc, "curve": curve, "per_model": per_model, "by_class": by_class,
           "best_class": best_class, "best_single": best_single, "seeds": len(runs), "tasks": len(runs[0])}
    md = ["# E4 · Feedback-driven routing (GSM8K + MBPP, simulated 👍/👎)", "",
          f"{len(runs[0])} tasks, {len(runs)} random orders, models: {', '.join(args.models)}.", "",
          "## Models per task type (accuracy %)", "", "| Task type | n | " + " | ".join(args.models) + " |",
          "|---|---|" + "---|" * len(args.models)]
    for c, row in by_class.items():
        md.append(f"| {c} | {int(row['n'])} | " + " | ".join(f"{100 * row[m]:.1f}" for m in args.models) + " |")
    md += ["", "## Policies (accuracy %, mean over orders, 95% CI)", "", "| Policy | Accuracy |", "|---|---|"]
    names = {"hub": "Hub router with your feedback", "static": "Same router, no feedback", "random": "Random model",
             "best_single": f"Best single model ({best_single}, hindsight)",
             "oracle": "Best model per task type (hindsight upper bound)"}
    for p in pol:
        md.append(f"| {names[p]} | {metrics.fmt_ci(*acc[p])} |")
    md += ["", "## Learning curve", "", "| Requests | Hub accuracy | No-feedback accuracy | Hub picks the per-type best |",
           "|---|---|---|---|"]
    for w in curve:
        md.append(f"| {w['from']}–{w['to']} | {100 * w['hub']:.1f} | {100 * w['static']:.1f} | {100 * w['picked_best']:.1f} |")
    harness.write_summary(run_dir, out, "\n".join(md))
    return out

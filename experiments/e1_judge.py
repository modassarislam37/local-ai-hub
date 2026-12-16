"""E1 · Can a small local judge be trusted?

The Training Center keeps a lesson only if a judge scores it >= ``min_score`` (7), and decides whether
a trained model is kept from judged exam scores. This experiment measures that judge against
objective ground truth:

1. Student models answer GSM8K problems; each answer is objectively right or wrong (exact match).
2. Each judge grades every answer with the Training Center's own prompts:
   * ``exam``  : exam_grade_prompt (question, reference solution, answer), one at a time;
   * ``batch`` : review_prompt, as lessons are reviewed (--review-batch answers per call; default: the
                 Training Center's own setting).
3. Reported per judge and mode: ROC AUC (does a higher score mean "right"?), Spearman correlation,
   accuracy of the 7/10 bar, **false-accept rate** (wrong answers that would enter training data),
   false-reject rate, how often the batch judge skips an item, and self-judging (judge == student).
"""
from __future__ import annotations

import time

import itertools
from typing import Any

from experiments.bench import datasets, harness, metrics, prompts
from experiments.bench.harness import Recorder, ask, gather_limited, log

BAR = 7.0


async def run(args: Any, run_dir) -> None:  # noqa: ANN001
    from hub.training import service as training

    rec = Recorder(run_dir / "items.jsonl")
    items = datasets.gsm8k("test", n=args.n, seed=args.seed)
    students, judges = args.students, args.judges

    # 1. answers (objective)
    log(f"E1: {len(items)} GSM8K problems × {len(students)} students")

    async def answer(it, m):  # noqa: ANN001, ANN202
        key = f"answer|{m}|{it.id}"
        if key in rec.done:
            return
        r = await ask(m, prompts.math(it.prompt), max_tokens=1024, purpose="exp:e1:answer")
        rec.add(key, kind="answer", student=m, item=it.id, output=r.text, correct=metrics.gsm8k_correct(r.text, it.answer),
                seconds=round(r.seconds, 2))

    await gather_limited(args.concurrency, [answer(it, m) for m in students for it in items])
    answers = {(r["student"], r["item"]): r for r in rec.where(kind="answer")}
    by_id = {it.id: it for it in items}

    # 2a. exam-style judging, one at a time
    async def exam(j, a):  # noqa: ANN001, ANN202
        key = f"exam|{j}|{a['student']}|{a['item']}"
        if key in rec.done:
            return
        it = by_id[a["item"]]
        r = await ask(j, training.exam_grade_prompt(it.prompt, it.meta["solution"], a["output"]),
                      system=training.EXAM_GRADE_SYSTEM, json_mode=True, purpose="exp:e1:exam")
        out = training._json(r.text)
        try:
            score = max(0.0, min(10.0, float(out["score"])))
        except (KeyError, TypeError, ValueError):
            score = None
        rec.add(key, kind="exam", judge=j, student=a["student"], item=a["item"], score=score, correct=a["correct"],
                seconds=round(r.seconds, 2))

    log(f"E1: exam-style judging by {', '.join(judges)}")
    await gather_limited(args.concurrency, [exam(j, a) for j in judges for a in answers.values()])

    # 2b. lesson review, exactly as lessons are reviewed (same prompt, same lessons per call)
    async def batch(j, group):  # noqa: ANN001, ANN202
        key = f"batch|{j}|" + ",".join(f"{a['student']}:{a['item']}" for a in group)
        if key in rec.done:
            return
        t0 = time.perf_counter()
        if len(group) == 1:  # the Training Center's default: solve, then grade against that answer
            a = group[0]

            async def judge_ask(system, user, *, json_mode, purpose):  # noqa: ANN001, ANN202
                return (await ask(j, user, system=system, json_mode=json_mode, purpose="exp:e1:" + purpose)).text

            score, _ = await training.grade_lesson(judge_ask, by_id[a["item"]].prompt, a["output"])
            grades = {} if score is None else {0: (score, "")}
        else:
            rows = [("math word problems", by_id[a["item"]].prompt, a["output"]) for a in group]
            r = await ask(j, training.review_prompt("Solve grade-school maths word problems correctly.", rows),
                          system=training.REVIEW_SYSTEM, json_mode=True, purpose="exp:e1:batch")
            grades = training.parse_review(training._json(r.text), len(group))
        rec.add(key, kind="batch", judge=j, seconds=round(time.perf_counter() - t0, 2), results=[
            {"student": a["student"], "item": a["item"], "correct": a["correct"],
             "score": grades[i][0] if i in grades else None} for i, a in enumerate(group)])

    ordered = sorted(answers.values(), key=lambda a: (a["item"], a["student"]))
    size = max(1, int(getattr(args, "review_batch", 0) or training.DEFAULTS["review_batch"]))
    groups = [ordered[i:i + size] for i in range(0, len(ordered), size)]
    log("E1: batch review judging")
    await gather_limited(args.concurrency, [batch(j, g) for j in judges for g in groups])

    summarize(rec, run_dir, args)


def _stats(rows: list[dict]) -> dict[str, Any]:
    graded = [r for r in rows if r["score"] is not None]
    scores = [r["score"] for r in graded]
    labels = [bool(r["correct"]) for r in graded]
    accept = [s >= BAR for s in scores]
    wrong = [a for a, y in zip(accept, labels) if not y]
    right = [a for a, y in zip(accept, labels) if y]
    return {
        "n": len(rows), "graded": len(graded), "skipped": len(rows) - len(graded),
        "skip_rate": (len(rows) - len(graded)) / len(rows) if rows else float("nan"),
        "auc": metrics.roc_auc(scores, labels),
        "spearman": metrics.spearman(scores, [float(x) for x in labels]),
        "bar_accuracy": metrics.mean([float(a == y) for a, y in zip(accept, labels)]),
        "false_accept": metrics.bootstrap_ci([float(a) for a in wrong]),
        "false_reject": metrics.bootstrap_ci([float(not a) for a in right]),
        "wrong_answers": len(wrong), "right_answers": len(right),
    }


def summarize(rec: Recorder, run_dir, args: Any) -> dict[str, Any]:  # noqa: ANN001
    answers = rec.where(kind="answer")
    out: dict[str, Any] = {"students": {}, "judges": {}}
    for m in args.students:
        rows = [r for r in answers if r["student"] == m]
        out["students"][m] = {"accuracy": metrics.bootstrap_ci([float(r["correct"]) for r in rows]), "n": len(rows),
                              "mean_seconds": metrics.mean([r["seconds"] for r in rows])}
    for j in args.judges:
        exam_rows = rec.where(kind="exam", judge=j)
        batch_rows = list(itertools.chain.from_iterable(r["results"] for r in rec.where(kind="batch", judge=j)))
        out["judges"][j] = {
            "exam": _stats(exam_rows), "batch": _stats(batch_rows),
            "exam_self": _stats([r for r in exam_rows if r["student"] == j]),
            "exam_other": _stats([r for r in exam_rows if r["student"] != j]),
        }

    md = ["# E1 · Judge reliability (GSM8K)", "",
          f"{len(set(r['item'] for r in answers))} problems, seed {args.seed}. A lesson is kept when the judge scores ≥ {BAR:g}.", "",
          "## Students (objective accuracy, 95% CI)", "", "| Model | Accuracy | n | s/answer |", "|---|---|---|---|"]
    for m, s in out["students"].items():
        md.append(f"| {m} | {metrics.fmt_ci(*s['accuracy'])}% | {s['n']} | {s['mean_seconds']:.1f} |")
    md += ["", "## Judges", "",
           "| Judge | Mode | AUC | Spearman | Bar accuracy | False accept (wrong kept) | False reject | Skipped |",
           "|---|---|---|---|---|---|---|---|"]
    for j, modes in out["judges"].items():
        for mode in ("exam", "batch", "exam_self", "exam_other"):
            s = modes[mode]
            if not s["n"]:
                continue
            md.append(f"| {j} | {mode} | {s['auc']:.3f} | {s['spearman']:.3f} | {100 * s['bar_accuracy']:.1f}% | "
                      f"{metrics.fmt_ci(*s['false_accept'])}% (of {s['wrong_answers']}) | "
                      f"{metrics.fmt_ci(*s['false_reject'])}% (of {s['right_answers']}) | {100 * s['skip_rate']:.1f}% |")
    md += ["", "*exam_self*: the judge grading its own answers; *exam_other*: answers by other models. "
           "AUC 0.5 = chance, 1.0 = perfect."]
    harness.write_summary(run_dir, out, "\n".join(md))
    return out

"""E3 · Does the Training Center actually improve the model?

Task: GSM8K maths. Every variant is evaluated on the same held-out GSM8K *test* problems, which no
teacher sees, scored objectively (exact match). Variants:

* ``base_ollama``: the trainee as Ollama serves it (what the user had before).
* ``base_mlx``  : the *same MLX weights the fine-tune starts from*, dequantized and imported into Ollama
                  without training. **The primary control**: fine-tunes are imported dequantized, so
                  comparing them with Ollama's 4-bit build would mix up format and training effects.
* ``pipeline``  : one Training Center round: teachers write lessons, the judge keeps those >= 7, LoRA.
* ``no_judge``  : the *same* lessons with none rejected, same hyperparameters (isolates the judge).
* ``gold``      : as many human-written GSM8K *train* solutions as the pipeline kept (a reference).

Also: the hub's own judged exam scores next to objective accuracy, an 8-gram contamination check of
lessons against the test problems, and time / peak memory of training. Created Ollama models are
removed at the end unless --keep-models.
"""
from __future__ import annotations

import asyncio
import re
import shutil
import time
from pathlib import Path
from typing import Any

from experiments.bench import datasets, harness, metrics, prompts
from experiments.bench.harness import Recorder, ask, gather_limited, log

GOAL = "Solve grade-school maths word problems correctly, showing brief working and the final number."
SKILLS = ["multi-step arithmetic word problems", "percentages, fractions and ratios",
          "money, time and rates", "comparisons and totals across several quantities"]


def _gold_lesson(solution: str) -> str:
    text = re.sub(r"<<[^>]*>>", "", solution)  # drop GSM8K calculator annotations
    work, _, ans = text.rpartition("####")
    return f"{work.strip()}\nAnswer: {ans.strip()}"


def _ngrams(text: str, n: int = 8) -> set[tuple[str, ...]]:
    w = re.findall(r"\w+", text.lower())
    return {tuple(w[i:i + n]) for i in range(len(w) - n + 1)}


async def _cli(*argv: str) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    out, _ = await proc.communicate()
    return proc.returncode, out.decode(errors="replace")


async def _unload_ollama() -> None:
    """Unload every model Ollama holds in memory (keep_alive 0), so MLX gets the unified memory."""
    import httpx

    async with httpx.AsyncClient(timeout=30) as client:
        for m in (await client.get(f"{harness.OLLAMA}/api/ps")).json().get("models") or []:
            await client.post(f"{harness.OLLAMA}/api/generate", json={"model": m["name"], "keep_alive": 0})


NO_THINK = "\n/no_think"  # Qwen3 soft switch (see evaluate in _run)


def _thought(text: str | None) -> bool:
    """True if the reply holds a non-empty <think> block (thinking was not really off)."""
    m = re.search(r"<think>(.*?)(</think>|$)", text or "", flags=re.S)
    return bool(m and m.group(1).strip())


def _snapshot(repo: str) -> str:
    from huggingface_hub import snapshot_download

    return snapshot_download(repo)


async def _import_base(base: str, tag: str, work: Path, quant: str = "") -> str:
    """Import the MLX base weights, untrained, into Ollama exactly as the fine-tunes are (the control)."""
    import sys

    from hub.training import ollama_import

    out = work / "base-mlx"
    if not (out / "config.json").exists():
        if quant == "mlx":  # keep the MLX quantization, exactly as the fine-tunes are fused (no 16 GB copy)
            src = Path(base) if Path(base).is_dir() else Path(await asyncio.to_thread(_snapshot, base))
            shutil.rmtree(out, ignore_errors=True)
            shutil.copytree(src, out, symlinks=False)
            ollama_import.mark_mlx_quantization(out)
        else:
            await _unload_ollama()  # dequantizing an 8B model needs the memory Ollama's resident models hold
            rc, txt = await _cli(sys.executable, "-m", "mlx_lm", "convert", "--hf-path", base, "--mlx-path", str(out),
                                 "-d")
            if rc != 0:
                raise RuntimeError(f"mlx_lm convert failed: {txt[-800:]}")
    cli, _ = await ollama_import.find_cli(harness.OLLAMA)
    (work / "Modelfile.base").write_text(f"FROM {out}\n")
    # same import as the fine-tunes (service._train_lora), so format never differs between variants
    rc, txt = await _cli(cli, "create", tag, *(["--quantize", quant] if quant not in ("", "mlx") else []),
                         "-f", str(work / "Modelfile.base"))
    if rc != 0:
        raise RuntimeError(f"ollama create {tag} failed: {txt[-800:]}")
    if quant:
        shutil.rmtree(out, ignore_errors=True)  # Ollama holds its own copy: free ~16 GB of disk
    return tag


def _program(name: str, args: Any, out_name: str, min_score: int) -> int:
    from hub.database.engine import session_scope
    from hub.database.models import TrainingProgram

    with session_scope() as db:
        p = TrainingProgram(
            name=name, goal=GOAL, skills=list(SKILLS), trainee_model=args.trainee, method="lora",
            base_model=args.base, output_name=out_name,
            teachers=[{"type": "model", "model": t} for t in args.teachers],
            judge={"type": "model", "model": args.judge},
            config={"examples_per_skill": args.lessons, "exam_per_skill": 3, "min_score": min_score,
                    "max_rounds": 1, "auto_continue": False, "iters": args.iters, "batch_size": args.batch_size,
                    "num_layers": args.num_layers, "learning_rate": args.lr, "concurrency": args.concurrency,
                    "import_quantize": args.import_quantize})
        db.add(p)
        db.flush()
        return p.id


async def _wait(pid: int) -> dict[str, Any]:
    from sqlalchemy import select

    from hub.database.engine import session_scope
    from hub.database.models import TrainingRun

    while True:
        with session_scope() as db:
            r = db.scalar(select(TrainingRun).where(TrainingRun.program_id == pid).order_by(TrainingRun.id.desc()))
            if r is not None and r.status != "running":
                return {"status": r.status, "error": r.error, "model": r.model_trained, "stats": r.stats,
                        "scores_before": r.scores_before, "scores_after": r.scores_after, "log": r.log}
        await asyncio.sleep(5)


async def _train_on(pid: int, examples: list[tuple[str, str]], out_name: str) -> dict[str, Any]:
    """Train a program on given (prompt, response) pairs with the Training Center's own dataset and LoRA code."""
    from hub.database.engine import session_scope
    from hub.database.models import TrainingExample, TrainingProgram, TrainingRun
    from hub.training import service as training

    with session_scope() as db:
        for p, r in examples:
            training._add_example(db, pid, None, "provided", p, r, "experiment", "train", verdict="accepted")
        run = TrainingRun(program_id=pid, round=1, status="running", phase="training", focus=[], stats={},
                          scores_before={}, scores_after={}, log="")
        db.add(run)
        db.flush()
        run_id = run.id
        c = training.cfg(db.get(TrainingProgram, pid))
        base = db.get(TrainingProgram, pid).base_model
        n = db.query(TrainingExample).filter_by(program_id=pid).count()
    t0 = time.perf_counter()
    work = training.training_dir(pid) / "round-1"
    info = await asyncio.to_thread(training._build_dataset, pid, work / "data", "")
    tag = await training._train_lora(run_id, base, out_name, 1, work, info, c)
    with session_scope() as db:
        r = db.get(TrainingRun, run_id)
        r.status, r.phase, r.model_trained = "completed", "done", tag
        log_text = r.log
    return {"model": tag, "examples": n, "seconds": round(time.perf_counter() - t0), "log": log_text,
            "train": info["train"], "valid": info["valid"]}


def _peak_gb(log_text: str) -> float | None:
    vals = [float(x) for x in re.findall(r"Peak mem[^0-9]*([\d.]+)\s*GB", log_text or "")]
    return max(vals) if vals else None


async def _ollama_models(prefix: str) -> set[str]:
    from hub.training import ollama_import

    cli, _ = await ollama_import.find_cli(harness.OLLAMA)
    code, out = await _cli(cli, "list")
    return {line.split()[0] for line in out.splitlines()[1:] if line.split() and line.split()[0].startswith(prefix)}


async def run(args: Any, run_dir) -> dict:  # noqa: ANN001
    """Runs E3, and removes every model it created from Ollama afterwards, also when it fails
    (unless --keep-models). A resumed run re-creates any model that was removed."""
    tag = f"exp-e3-{run_dir.name.split('-', 2)[-1].replace('-', '')}"
    try:
        return await _run(args, run_dir, tag)
    finally:
        if not args.keep_models:
            from hub.training import ollama_import

            cli, _ = await ollama_import.find_cli(harness.OLLAMA)
            models = await _ollama_models(tag + "-")
            for m in sorted(models):
                await _cli(cli, "rm", m)
            shutil.rmtree(run_dir / "work" / "base-mlx", ignore_errors=True)
            log(f"E3: removed {len(models)} experiment models from Ollama (use --keep-models to keep them)")


async def _run(args: Any, run_dir, tag: str) -> dict:  # noqa: ANN001
    from hub.database.engine import session_scope
    from hub.database.models import TrainingExample
    from hub.training import service as training

    rec = Recorder(run_dir / "items.jsonl")
    present = await _ollama_models(tag + "-")
    resumed = {}  # step -> number of rows recorded before this run started
    for r in rec.where(kind="train"):
        resumed[r["step"]] = resumed.get(r["step"], 0) + 1
    test = datasets.gsm8k("test", n=args.n, seed=args.seed)
    variants: dict[str, str] = {"base_ollama": args.trainee}

    def done(step: str) -> dict | None:
        rows = rec.where(kind="train", step=step)
        # on --resume, a step whose model was since removed from Ollama is done again
        if rows and len(rows) <= resumed.get(step, 0) and rows[-1].get("model") and rows[-1]["model"] not in present and \
                rows[-1]["model"].split(":")[0] + ":latest" not in present:
            return None
        return rows[-1] if rows else None

    # control: same weights, same format, no training
    if not done("base_mlx"):
        log(f"E3: importing untrained MLX weights {args.base} as the control")
        t0 = time.perf_counter()
        name = await _import_base(args.base, f"{tag}-base:latest", run_dir / "work", args.import_quantize)
        rec.add("train|base_mlx", kind="train", step="base_mlx", model=name, seconds=round(time.perf_counter() - t0))
    variants["base_mlx"] = done("base_mlx")["model"]

    # the real pipeline
    if not done("pipeline"):
        log("E3: Training Center round (teachers → judge → LoRA → Ollama). This takes a while.")
        pid = _program(f"E3 pipeline {tag}", args, f"{tag}-pipeline", min_score=7)
        t0 = time.perf_counter()
        training.start_round(pid)
        res = await _wait(pid)
        if res["status"] != "completed" or not res["model"]:
            raise RuntimeError(f"pipeline round {res['status']}: {res['error']}\n{res['log'][-3000:]}")
        with session_scope() as db:
            lessons = [(e.prompt, e.response, e.verdict, e.score) for e in db.query(TrainingExample).filter_by(
                program_id=pid, split="train")]
        rec.add("train|pipeline", kind="train", step="pipeline", model=res["model"], program_id=pid,
                seconds=round(time.perf_counter() - t0), stats=res["stats"], judged_before=res["scores_before"],
                judged_after=res["scores_after"], peak_gb=_peak_gb(res["log"]),
                lessons=[{"prompt": p, "response": r, "verdict": v, "score": s} for p, r, v, s in lessons])
    pipe = done("pipeline")
    variants["pipeline"] = pipe["model"]
    kept = [lsn for lsn in pipe["lessons"] if lsn["verdict"] == "accepted"]

    if not args.skip_ablation and not done("no_judge"):
        log(f"E3: ablation without the judge ({len(pipe['lessons'])} lessons, none rejected)")
        pid = _program(f"E3 no_judge {tag}", args, f"{tag}-nojudge", min_score=0)
        res = await _train_on(pid, [(lsn["prompt"], lsn["response"]) for lsn in pipe["lessons"]], f"{tag}-nojudge")
        rec.add("train|no_judge", kind="train", step="no_judge", model=res["model"], seconds=res["seconds"],
                examples=res["examples"], peak_gb=_peak_gb(res["log"]))
    if done("no_judge"):
        variants["no_judge"] = done("no_judge")["model"]

    if not args.skip_gold and not done("gold"):
        k = max(2, len(kept))
        log(f"E3: reference trained on {k} human-written GSM8K train solutions")
        gold = datasets.gsm8k("train", n=k, seed=args.seed)
        pid = _program(f"E3 gold {tag}", args, f"{tag}-gold", min_score=0)
        res = await _train_on(pid, [(g.prompt, _gold_lesson(g.meta["solution"])) for g in gold], f"{tag}-gold")
        rec.add("train|gold", kind="train", step="gold", model=res["model"], seconds=res["seconds"],
                examples=res["examples"], peak_gb=_peak_gb(res["log"]))
    if done("gold"):
        variants["gold"] = done("gold")["model"]

    # evaluation on held-out test problems
    from hub.providers import discovery

    await discovery.discover()

    async def evaluate(variant, model, it):  # noqa: ANN001, ANN202
        key = f"eval|{variant}|{it.id}"
        if key in rec.done:
            return
        prompt = prompts.math(it.prompt)
        if variant != "base_ollama":
            # Models imported from MLX weights use the model's own chat template, which ignores Ollama's
            # think=False and reasons at length (slower, and long reasoning can hit max_tokens before the
            # answer). Qwen3's documented soft switch turns thinking off in that template, so every
            # variant answers without thinking, as Ollama's own build does with think=False.
            prompt += NO_THINK
        r = await ask(model, prompt, max_tokens=1024, purpose="exp:e3:eval")
        rec.add(key, kind="eval", variant=variant, model=model, item=it.id,
                correct=metrics.gsm8k_correct(r.text, it.answer), seconds=round(r.seconds, 2),
                output_tokens=r.output_tokens, thought=_thought(r.text))

    log(f"E3: evaluating {len(variants)} variants on {len(test)} held-out GSM8K test problems")
    for variant, model in variants.items():  # one model at a time: Ollama keeps one loaded
        await gather_limited(args.concurrency, [evaluate(variant, model, it) for it in test])

    # contamination: do any lessons share an 8-gram with a test problem?
    test_grams = {it.id: _ngrams(it.prompt) for it in test}
    overlaps = sum(1 for lsn in pipe["lessons"] if any(_ngrams(lsn["prompt"]) & g for g in test_grams.values()))

    return summarize(rec, run_dir, args, variants, [it.id for it in test], overlaps)


def summarize(rec: Recorder, run_dir, args: Any, variants: dict[str, str], ids: list[str], overlaps: int) -> dict:  # noqa: ANN001
    ev = {v: {r["item"]: r["correct"] for r in rec.where(kind="eval", variant=v)} for v in variants}
    common = [i for i in ids if all(i in ev[v] for v in variants)]
    acc = {v: metrics.bootstrap_ci([float(ev[v][i]) for i in common]) for v in variants}
    vs_control = {v: metrics.mcnemar([ev["base_mlx"][i] for i in common], [ev[v][i] for i in common])
                  for v in variants if v != "base_mlx"}
    trains = {r["step"]: r for r in rec.where(kind="train")}
    pipe = trains.get("pipeline", {})
    out = {"accuracy": acc, "vs_control": vs_control, "n": len(common), "variants": variants,
           "pipeline_stats": pipe.get("stats"), "judged_exam": {"before": pipe.get("judged_before"),
                                                                "after": pipe.get("judged_after")},
           "contaminated_lessons": overlaps, "lessons": len(pipe.get("lessons", [])),
           "train_seconds": {k: v.get("seconds") for k, v in trains.items()},
           "peak_gb": {k: v.get("peak_gb") for k, v in trains.items()}}
    md = ["# E3 · Training Center effect (GSM8K, held-out test problems)", "",
          f"Trainee {args.trainee} (fine-tuned from {args.base}); teachers {', '.join(args.teachers)}; judge {args.judge}; "
          f"{args.lessons} lessons/skill × {len(SKILLS)} skills; LoRA {args.iters} iters, {args.num_layers} layers, "
          f"lr {args.lr}; {len(common)} test problems; seed {args.seed}.", "",
          "| Variant | Model | Accuracy % (95% CI) | vs control: only control right / only variant right (McNemar p) |",
          "|---|---|---|---|"]
    for v, m in variants.items():
        mc = vs_control.get(v)
        cmp = f"{mc['a_only']} / {mc['b_only']} (p={mc['p']:.3g})" if mc else "control"
        md.append(f"| {v} | `{m}` | {metrics.fmt_ci(*acc[v])} | {cmp} |")
    st = pipe.get("stats") or {}
    md += ["", f"Pipeline: {st.get('lessons_written', '–')} lessons written, {st.get('accepted', '–')} kept by the judge, "
           f"{st.get('rejected', '–')} rejected. Judged exam (hub's own score): {pipe.get('judged_before')} → "
           f"{pipe.get('judged_after')}.",
           f"Contamination: {overlaps} of {len(pipe.get('lessons', []))} lessons share an 8-gram with a test problem.",
           "Training time (s): " + ", ".join(f"{k} {v}" for k, v in out["train_seconds"].items()) +
           "; peak memory (GB): " + ", ".join(f"{k} {v}" for k, v in out["peak_gb"].items() if v)]
    harness.write_summary(run_dir, out, "\n".join(md))
    return out

"""Run an experiment against the hub:  backend/.venv/bin/python -m experiments.run <experiment> [options]

  e1  judge reliability            (GSM8K; minutes to an hour)
  e2  knowledge base / retrieval   (SQuAD; tens of minutes)
  e3  training effect              (GSM8K; one or more hours: LoRA fine-tuning)
  e4  feedback-driven routing      (GSM8K + MBPP; tens of minutes)
  report                           collect the latest summary of each experiment into results/REPORT.md

Every run is isolated (its own hub data folder, Ollama models only) and resumable (--resume <run-folder>).
Run from the repository root. See experiments/README.md.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from experiments.bench import harness  # noqa: E402  (no hub imports yet)


def _list(s: str) -> list[str]:
    return [x.strip() for x in s.split(",") if x.strip()]


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="experiments.run", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="experiment", required=True)

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--seed", type=int, default=0, help="sampling seed (default 0)")
        sp.add_argument("--concurrency", type=int, default=1, help="parallel model calls (Ollama: 1-2)")
        sp.add_argument("--resume", metavar="RUN", help="continue a run (folder name or path under results/)")
        sp.add_argument("--smoke", action="store_true", help="tiny sizes, to check the setup end to end")

    e1 = sub.add_parser("e1", help="judge reliability")
    common(e1)
    e1.add_argument("--n", type=int, default=100, help="GSM8K problems (default 100)")
    e1.add_argument("--students", type=_list, default=["qwen2.5:7b", "qwen3:8b"])
    e1.add_argument("--judges", type=_list, default=["qwen2.5:7b", "qwen3:8b"])
    e1.add_argument("--review-batch", type=int, default=0,
                    help="answers per lesson-review call (default: the Training Center's setting, 1)")

    e2 = sub.add_parser("e2", help="knowledge base / retrieval")
    common(e2)
    e2.add_argument("--articles", type=int, default=8, help="SQuAD articles in the corpus (default 8)")
    e2.add_argument("--n", type=int, default=200, help="questions (default 200)")
    e2.add_argument("--models", type=_list, default=["qwen2.5:7b", "qwen3:8b"])
    e2.add_argument("--k", type=int, default=5, help="passages added to the prompt (default 5)")
    e2.add_argument("--embed-model", default="", help="e.g. nomic-embed-text (empty: auto-detect; none = keyword only)")

    e3 = sub.add_parser("e3", help="training effect")
    common(e3)
    e3.add_argument("--trainee", default="qwen3:8b", help="Ollama model the user has (baseline)")
    e3.add_argument("--base", default="mlx-community/Qwen3-8B-4bit", help="MLX weights to fine-tune")
    e3.add_argument("--teachers", type=_list, default=["qwen2.5:7b", "qwen3:8b"])
    e3.add_argument("--judge", default="qwen3:8b")
    e3.add_argument("--lessons", type=int, default=10, help="lessons per skill (4 skills)")
    e3.add_argument("--iters", type=int, default=200)
    e3.add_argument("--batch-size", type=int, default=2)
    e3.add_argument("--num-layers", type=int, default=8)
    e3.add_argument("--lr", type=float, default=1e-5)
    e3.add_argument("--n", type=int, default=200, help="held-out GSM8K test problems (default 200)")
    e3.add_argument("--skip-ablation", action="store_true", help="skip the no-judge variant")
    e3.add_argument("--skip-gold", action="store_true", help="skip the human-data reference")
    e3.add_argument("--import-quantize", default="mlx",
                    help="how the control and fine-tunes enter Ollama: mlx (keep the base's 4-bit MLX weights, "
                         "~4.6 GB), int4/int8 (Ollama re-quantizes), empty (full precision, ~16 GB)")
    e3.add_argument("--keep-models", action="store_true", help="keep the experiment's models in Ollama")

    e4 = sub.add_parser("e4", help="feedback-driven routing")
    common(e4)
    e4.add_argument("--models", type=_list, default=["qwen2.5:7b", "qwen3:8b"])
    e4.add_argument("--n-math", type=int, default=60)
    e4.add_argument("--n-code", type=int, default=60)
    e4.add_argument("--seeds", type=int, default=20, help="random task orders to simulate (default 20)")
    e4.add_argument("--unsafe-exec", action="store_true", help="run MBPP code without sandbox-exec (VMs only)")

    sub.add_parser("report", help="collect the latest summaries into results/REPORT.md")
    return p


SMOKE = {"e1": {"n": 4}, "e2": {"articles": 1, "n": 6}, "e3": {"lessons": 2, "iters": 10, "n": 6, "num_layers": 2},
         "e4": {"n_math": 3, "n_code": 3, "seeds": 2}}


def main(argv: list[str] | None = None) -> None:
    args = parser().parse_args(argv)
    if args.experiment == "report":
        from experiments import report

        report.build()
        return
    if args.smoke:
        for k, v in SMOKE[args.experiment].items():
            setattr(args, k, v)
    run_dir = harness.new_run_dir(args.experiment + ("-smoke" if args.smoke else ""), args.resume)
    harness.prepare_env(run_dir)
    asyncio.run(_run(args, run_dir))


async def _run(args: argparse.Namespace, run_dir: Path) -> None:
    from experiments import e1_judge, e2_knowledge, e3_training, e4_routing
    from experiments.bench import datasets, prompts

    exp = {"e1": (e1_judge, ["gsm8k_test"]), "e2": (e2_knowledge, ["squad_dev"]),
           "e3": (e3_training, ["gsm8k_test", "gsm8k_train"]), "e4": (e4_routing, ["gsm8k_test", "mbpp"])}
    module, data = exp[args.experiment]
    models = sorted({*getattr(args, "students", []), *getattr(args, "judges", []), *getattr(args, "models", []),
                     *getattr(args, "teachers", []), *([args.judge] if args.experiment == "e3" else []),
                     *([args.trainee] if args.experiment == "e3" else [])})
    if getattr(args, "embed_model", ""):
        models.append(args.embed_model)
    harness.log(f"{args.experiment}: run folder {run_dir}")
    prov = datasets.provenance(data)
    config = {k: v for k, v in vars(args).items() if k not in ("resume",)}
    config["prompts_version"] = prompts.PROMPTS_VERSION
    async with harness.hub_runtime(models):
        harness.write_manifest(run_dir, args.experiment, config, models, prov)
        await module.run(args, run_dir)


if __name__ == "__main__":
    main()

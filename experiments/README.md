# Experiments

Reproducible measurements of Local AI Hub for a paper. Each experiment answers one question, uses
public benchmarks with **objective** scoring, and drives the hub's real code in an isolated data folder.

| | Question | Data | Main metrics |
|---|---|---|---|
| **E1** | Can a small local judge be trusted to filter training data and grade exams? | GSM8K test | ROC AUC, false-accept rate at the 7/10 bar, batch skip rate, self-judging |
| **E2** | Does the knowledge base improve answers? | SQuAD v1.1 dev | Recall@k / MRR (keyword, semantic, hybrid); EM/F1 closed-book vs hub context vs gold paragraph |
| **E3** | Does the Training Center actually improve the model? | GSM8K train/test | Held-out accuracy: control vs pipeline vs no-judge ablation vs human data; McNemar tests; time, memory, contamination |
| **E4** | Does 👍/👎 feedback route requests to better models? | GSM8K + MBPP | Accuracy of hub routing vs no feedback, random, best single model, per-type oracle; learning curve |

## Running

From the repository root, with Ollama running and the models pulled:

```bash
backend/.venv/bin/python -m experiments.run e1 --smoke      # check the setup in a minute
backend/.venv/bin/python -m experiments.run e1              # full run
backend/.venv/bin/python -m experiments.run e2 --embed-model nomic-embed-text
backend/.venv/bin/python -m experiments.run e3              # hours: LoRA fine-tuning (downloads ~4.6 GB once)
backend/.venv/bin/python -m experiments.run e4
backend/.venv/bin/python -m experiments.run report          # results/REPORT.md
```

`--help` on each experiment lists its options (sizes, models, seed, concurrency). Interrupted? Run the
same command with `--resume <run-folder>`: finished items are skipped.

Typical durations on an M-series Mac with 7–8B models (sequential): E1 (100 problems) ~1–2 h,
E2 (200 questions) ~30–60 min, E3 2–4 h, E4 (120 tasks) ~30–60 min. Start with `--smoke`.

## What a run produces

`results/<experiment>-<timestamp>/`
- `manifest.json`: command, configuration, seed, machine, OS, Python, Ollama version and **model
  digests**, dataset URLs and **SHA-256**, hub schema revision, mlx-lm version.
- `items.jsonl`: one line per measured item (answers, scores, timings). Everything in the summary can
  be recomputed from it.
- `summary.json`, `summary.md`: tables with 95% bootstrap confidence intervals and paired tests.
- `hub/`: the run's private hub database (its own ledger records every model call).

## Methodological notes (for the paper)

- **Isolation.** Each run has its own hub data folder with only Ollama discovered: no cloud models, no
  keychain access, and the user's real hub and chats are never read.
- **Same prompts as the product.** E1 imports the Training Center's judge prompts
  (`review_prompt`, `exam_grade_prompt`), so results describe the shipped system. Task prompts are
  fixed in `bench/prompts.py` (`PROMPTS_VERSION`).
- **Deterministic decoding.** Temperature 0 and "thinking" off for all evaluated answers. Ollama
  quantised models are not bit-exact across versions: the manifest records digests and versions.
- **E3 control.** Fine-tunes keep the base's 4-bit MLX quantization when fused and are imported
  into Ollama's MLX runner as they are (`--import-quantize mlx`, the default: ~4.6 GB instead of
  ~16 GB full precision, so an 8B model fits a 24 GB Mac), while Ollama's own build is GGUF 4-bit. Comparing those directly would confuse format with training,
  so `base_mlx` (the same weights, untrained, imported the same way) is the primary control.
  Imported models use the model's own chat template, which ignores Ollama's `think=False`, so E3
  appends Qwen3's `/no_think` switch to their prompts; each eval item records `thought` (a non-empty
  `<think>` block came back anyway) and `output_tokens`, to check that thinking really was off.
- **E3 contamination.** Teachers never see test problems, but they may reproduce well-known problems
  from memory. Lessons sharing an 8-gram with a test problem are counted and reported.
- **E4 simulation.** The simulated user rates correct replies 👍 and wrong ones 👎. Real users are
  noisier; this bounds what feedback routing can do with an attentive user.
- **Statistics.** Percentile bootstrap (2,000 resamples, fixed seed) for CIs; paired bootstrap for
  F1 differences; exact McNemar for paired right/wrong outcomes.
- **Executing model code.** MBPP solutions run under macOS `sandbox-exec`: no network, writes only to
  a temp folder, private folders unreadable, CPU and wall-clock limits. Without it the harness refuses
  to run them (`--unsafe-exec` is for throwaway VMs only).

## Datasets and licences

Downloaded on first use from the original sources into `data/` (not committed):
GSM8K (MIT, Cobbe et al. 2021), MBPP sanitized (CC BY 4.0, Austin et al. 2021),
SQuAD v1.1 (CC BY-SA 4.0, Rajpurkar et al. 2016). Cite them in the paper.

## Tests

```bash
backend/.venv/bin/python -m pytest -q experiments/tests
```
Unit tests cover answer extraction, SQuAD normalisation, the statistics and the code sandbox.

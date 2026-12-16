# Local AI Hub · experiment report

Generated 2026-12-16 20:45.

## E1 · Judge reliability

Run `e1-20261216-203451` · Apple M5, 24.0 GB · Ollama 0.40.22 · hub schema ['0013', '0013']
10 problems, seed 0. A lesson is kept when the judge scores ≥ 7.

## Students (objective accuracy, 95% CI)

| Model | Accuracy | n | s/answer |
|---|---|---|---|
| qwen2.5:7b | 80.0 [50.0, 100.0]% | 10 | 6.2 |
| qwen3:8b | 90.0 [70.0, 100.0]% | 10 | 7.1 |

## Judges

| Judge | Mode | AUC | Spearman | Bar accuracy | False accept (wrong kept) | False reject | Skipped |
|---|---|---|---|---|---|---|---|
| qwen2.5:7b | exam | 0.980 | 0.851 | 95.0% | 0.0 [0.0, 0.0]% (of 3) | 5.9 [0.0, 17.6]% (of 17) | 0.0% |
| qwen2.5:7b | batch | 0.784 | 0.566 | 85.0% | 66.7 [0.0, 100.0]% (of 3) | 5.9 [0.0, 17.6]% (of 17) | 0.0% |
| qwen2.5:7b | exam_self | 1.000 | 0.994 | 100.0% | 0.0 [0.0, 0.0]% (of 2) | 0.0 [0.0, 0.0]% (of 8) | 0.0% |
| qwen2.5:7b | exam_other | 1.000 | 0.745 | 90.0% | 0.0 [0.0, 0.0]% (of 1) | 11.1 [0.0, 33.3]% (of 9) | 0.0% |
| qwen3:8b | exam | 1.000 | 1.000 | 100.0% | 0.0 [0.0, 0.0]% (of 3) | 0.0 [0.0, 0.0]% (of 17) | 0.0% |
| qwen3:8b | batch | 0.833 | 0.792 | 95.0% | 33.3 [0.0, 100.0]% (of 3) | 0.0 [0.0, 0.0]% (of 17) | 0.0% |
| qwen3:8b | exam_self | 1.000 | 1.000 | 100.0% | 0.0 [0.0, 0.0]% (of 1) | 0.0 [0.0, 0.0]% (of 9) | 0.0% |
| qwen3:8b | exam_other | 1.000 | 1.000 | 100.0% | 0.0 [0.0, 0.0]% (of 2) | 0.0 [0.0, 0.0]% (of 8) | 0.0% |

*exam_self*: the judge grading its own answers; *exam_other*: answers by other models. AUC 0.5 = chance, 1.0 = perfect.

## E2 · Knowledge base

Run `e2-20261216-193453` · Apple M5, 24.0 GB · Ollama 0.40.22 · hub schema ['0013', '0013']
8 articles → 336 passages; embedding model: none (keyword only); seed 0; top-k 5.

## Retrieval (a passage contains a gold answer)

| Search | Recall@1 | Recall@3 | Recall@5 | MRR | ms |
|---|---|---|---|---|---|
| keyword | 80.0 [50.0, 100.0] | 90.0 [70.0, 100.0] | 90.0 [70.0, 100.0] | 0.850 | 1.1 |

## Answers (SQuAD EM / F1, %, 95% CI)

| Model | Closed-book F1 | With hub knowledge F1 | Gold paragraph F1 | Hub − closed (F1, p) | EM closed → hub (McNemar p) |
|---|---|---|---|---|---|
| qwen2.5:7b | 11.5 [0.0, 23.0] | 65.7 [35.7, 91.4] | 85.7 [65.7, 100.0] | +54.2 [+18.4, +90.0], p=0.002 | 0.0 → 60.0, p=0.0312 |
| qwen3:8b | 14.0 [0.0, 36.0] | 56.7 [26.7, 86.7] | 65.0 [35.0, 90.0] | +42.7 [-2.0, +82.7], p=0.0505 | 10.0 → 50.0, p=0.219 |

## E3 · Training effect

Run `e3-20261216-195530` · Apple M5, 24.0 GB · Ollama 0.40.22 · hub schema ['0013', '0013']
Trainee qwen3:8b (fine-tuned from mlx-community/Qwen3-8B-4bit); teachers qwen2.5:7b, qwen3:8b; judge qwen3:8b; 5 lessons/skill × 4 skills; LoRA 100 iters, 8 layers, lr 1e-05; 10 test problems; seed 0.

| Variant | Model | Accuracy % (95% CI) | vs control: only control right / only variant right (McNemar p) |
|---|---|---|---|
| base_ollama | `qwen3:8b` | 90.0 [70.0, 100.0] | 1 / 0 (p=1) |
| base_mlx | `exp-e3-195530-base:latest` | 100.0 [100.0, 100.0] | control |
| pipeline | `exp-e3-195530-pipeline:r1` | 100.0 [100.0, 100.0] | 0 / 0 (p=1) |
| no_judge | `exp-e3-195530-nojudge:r1` | 100.0 [100.0, 100.0] | 0 / 0 (p=1) |
| gold | `exp-e3-195530-gold:r1` | 100.0 [100.0, 100.0] | 0 / 0 (p=1) |

Pipeline: 20 lessons written, 20 kept by the judge, 0 rejected. Judged exam (hub's own score): {'multi-step arithmetic word problems': 10.0, 'percentages, fractions and ratios': 10.0, 'money, time and rates': 10.0, 'comparisons and totals across several quantities': 8.33} → {'multi-step arithmetic word problems': 10.0, 'percentages, fractions and ratios': 10.0, 'money, time and rates': 10.0, 'comparisons and totals across several quantities': 8.33}.
Contamination: 0 of 20 lessons share an 8-gram with a test problem.
Training time (s): base_mlx 6, pipeline 955, no_judge 46, gold 73; peak memory (GB):

## E4 · Feedback routing

Run `e4-20261216-194830` · Apple M5, 24.0 GB · Ollama 0.40.22 · hub schema ['0013', '0013']
20 tasks, 20 random orders, models: qwen2.5:7b, qwen3:8b.

## Models per task type (accuracy %)

| Task type | n | qwen2.5:7b | qwen3:8b |
|---|---|---|---|
| coding | 10 | 70.0 | 80.0 |
| general | 10 | 80.0 | 90.0 |

## Policies (accuracy %, mean over orders, 95% CI)

| Policy | Accuracy |
|---|---|
| Hub router with your feedback | 84.7 [84.2, 85.0] |
| Same router, no feedback | 85.0 [85.0, 85.0] |
| Random model | 79.5 [78.2, 81.0] |
| Best single model (qwen3:8b, hindsight) | 85.0 [85.0, 85.0] |
| Best model per task type (hindsight upper bound) | 85.0 [85.0, 85.0] |

## Learning curve

| Requests | Hub accuracy | No-feedback accuracy | Hub picks the per-type best |
|---|---|---|---|
| 1–10 | 86.5 | 87.0 | 97.5 |
| 11–20 | 83.0 | 83.0 | 98.0 |

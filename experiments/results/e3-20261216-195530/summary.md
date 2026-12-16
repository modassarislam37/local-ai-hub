# E3 · Training Center effect (GSM8K, held-out test problems)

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
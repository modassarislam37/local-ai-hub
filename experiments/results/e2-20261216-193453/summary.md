# E2 · Knowledge base (SQuAD v1.1 dev)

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
# E4 · Feedback-driven routing (GSM8K + MBPP, simulated 👍/👎)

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
# E1 · Judge reliability (GSM8K)

10 problems, seed 0. A lesson is kept when the judge scores ≥ 7.

## Students (objective accuracy, 95% CI)

| Model | Accuracy | n | s/answer |
|---|---|---|---|
| qwen2.5:7b | 80.0 [50.0, 100.0]% | 10 | 6.2 |
| qwen3:8b | 90.0 [70.0, 100.0]% | 10 | 6.3 |

## Judges

| Judge | Mode | AUC | Spearman | Bar accuracy | False accept (wrong kept) | False reject | Skipped |
|---|---|---|---|---|---|---|---|
| qwen2.5:7b | exam | 0.980 | 0.851 | 95.0% | 0.0 [0.0, 0.0]% (of 3) | 5.9 [0.0, 17.6]% (of 17) | 0.0% |
| qwen2.5:7b | batch | 0.500 | nan | 85.0% | 100.0 [100.0, 100.0]% (of 3) | 0.0 [0.0, 0.0]% (of 17) | 0.0% |
| qwen2.5:7b | exam_self | 1.000 | 0.994 | 100.0% | 0.0 [0.0, 0.0]% (of 2) | 0.0 [0.0, 0.0]% (of 8) | 0.0% |
| qwen2.5:7b | exam_other | 1.000 | 0.745 | 90.0% | 0.0 [0.0, 0.0]% (of 1) | 11.1 [0.0, 33.3]% (of 9) | 0.0% |
| qwen3:8b | exam | 1.000 | 1.000 | 100.0% | 0.0 [0.0, 0.0]% (of 3) | 0.0 [0.0, 0.0]% (of 17) | 0.0% |
| qwen3:8b | batch | 0.500 | nan | 85.0% | 100.0 [100.0, 100.0]% (of 3) | 0.0 [0.0, 0.0]% (of 17) | 0.0% |
| qwen3:8b | exam_self | 1.000 | 1.000 | 100.0% | 0.0 [0.0, 0.0]% (of 1) | 0.0 [0.0, 0.0]% (of 9) | 0.0% |
| qwen3:8b | exam_other | 1.000 | 1.000 | 100.0% | 0.0 [0.0, 0.0]% (of 2) | 0.0 [0.0, 0.0]% (of 8) | 0.0% |

*exam_self*: the judge grading its own answers; *exam_other*: answers by other models. AUC 0.5 = chance, 1.0 = perfect.
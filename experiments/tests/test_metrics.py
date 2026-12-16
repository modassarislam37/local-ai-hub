"""The numbers in a paper are only as good as these functions."""
from __future__ import annotations

import math

import pytest

from experiments.bench import metrics as m
from experiments.bench.datasets import gsm8k_gold
from experiments.bench.sandbox import extract_code


@pytest.mark.parametrize("text,gold,ok", [
    ("She has 5 + 3 = 8 apples.\nAnswer: 8", "8", True),
    ("... so the total is $1,250.\nAnswer: $1,250", "1250", True),
    ("The answer is 42.", "42", True),
    ("#### 7", "7", True),
    ("\\boxed{3.5}", "3.5", True),
    ("<think>maybe 9</think> Answer: 10", "10", True),
    ("Answer: 12", "13", False),
    ("I am not sure.", "4", False),
    ("Steps: 2, 4, then 6 in total. Answer: 6.", "6", True),
])
def test_gsm8k(text, gold, ok):
    assert m.gsm8k_correct(text, gold) is ok


def test_gsm8k_gold():
    assert gsm8k_gold("work <<2*3=6>>6\n#### 1,234") == "1234"


def test_squad_official_normalisation():
    assert m.normalize_answer("The  Eiffel Tower!") == "eiffel tower"
    assert m.exact_match("the Eiffel tower", ["Eiffel Tower"]) == 1.0
    assert m.f1("Paris France", ["Paris"]) == pytest.approx(2 * 0.5 * 1 / 1.5)
    assert m.f1("", ["x"]) == 0.0
    assert m.contains_answer("It was built in 1889 in Paris.", ["1889"])


def test_bootstrap_ci_contains_mean_and_is_deterministic():
    xs = [1.0] * 30 + [0.0] * 70
    mean, lo, hi = m.bootstrap_ci(xs, seed=1)
    assert mean == 0.3 and lo < 0.3 < hi and 0.15 < lo and hi < 0.45
    assert m.bootstrap_ci(xs, seed=1) == (mean, lo, hi)


def test_paired_bootstrap_detects_a_real_difference():
    a = [0.0] * 50 + [1.0] * 50
    b = [1.0] * 80 + [0.0] * 20
    r = m.paired_bootstrap(a, b, seed=0)
    assert r["diff"] == pytest.approx(0.3) and r["ci_low"] > 0 and r["p"] < 0.05
    same = m.paired_bootstrap(a, a)
    assert same["diff"] == 0 and same["p"] > 0.5


def test_mcnemar_exact():
    assert m.mcnemar([True] * 10, [True] * 10)["p"] == 1.0
    r = m.mcnemar([False] * 10 + [True] * 5, [True] * 10 + [True] * 5)  # 10 discordant, all one way
    assert r["b_only"] == 10 and r["a_only"] == 0 and r["p"] == pytest.approx(2 / 2 ** 10)


def test_auc_and_spearman():
    assert m.roc_auc([9, 8, 2, 1], [True, True, False, False]) == 1.0
    assert m.roc_auc([1, 2, 8, 9], [True, True, False, False]) == 0.0
    assert m.roc_auc([5, 5], [True, False]) == 0.5
    assert math.isnan(m.roc_auc([1], [True]))
    assert m.spearman([1, 2, 3, 4], [10, 20, 30, 40]) == pytest.approx(1.0)
    assert m.spearman([1, 2, 3, 4], [4, 3, 2, 1]) == pytest.approx(-1.0)


def test_extract_code():
    assert extract_code("Here:\n```python\ndef f():\n    return 1\n```\nDone") == "def f():\n    return 1"
    assert extract_code("def g(): pass") == "def g(): pass"

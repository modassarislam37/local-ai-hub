"""Scoring and statistics. Pure functions, unit-tested in experiments/tests.

Answer scoring follows the benchmarks' usual definitions: GSM8K final-number exact match, SQuAD v1.1
EM/F1 with the official normalisation. Statistics: percentile bootstrap CIs, paired bootstrap for
differences, exact McNemar test for paired binary outcomes, ROC AUC and Spearman correlation.
"""
from __future__ import annotations

import math
import random
import re
import string
from collections import Counter
from collections.abc import Sequence

# --------------------------------------------------------------------------- GSM8K
_NUM = re.compile(r"-?\d[\d,]*(?:\.\d+)?")


def _num(s: str) -> float | None:
    try:
        return float(s.replace(",", "").rstrip("."))
    except ValueError:
        return None


def extract_number(text: str) -> str | None:
    """The model's final numeric answer: after 'Answer:' / '####' / \\boxed{}, else the last number."""
    text = re.sub(r"<think>.*?</think>", " ", text or "", flags=re.S)
    for pat in (r"####\s*(" + _NUM.pattern + ")", r"\\boxed\{\s*\$?(" + _NUM.pattern + r")",
                r"[Aa]nswer\s*(?:is)?\s*[:=]?\s*\$?\s*(" + _NUM.pattern + ")"):
        m = re.findall(pat, text)
        if m:
            return m[-1].replace(",", "")
    nums = _NUM.findall(text)
    return nums[-1].replace(",", "") if nums else None


def gsm8k_correct(output: str, gold: str) -> bool:
    got = extract_number(output)
    if got is None:
        return False
    a, b = _num(got), _num(gold)
    return a is not None and b is not None and abs(a - b) < 1e-6


# --------------------------------------------------------------------------- SQuAD (official v1.1)
def normalize_answer(s: str) -> str:
    s = s.lower()
    s = "".join(ch for ch in s if ch not in set(string.punctuation))
    s = re.sub(r"\b(a|an|the)\b", " ", s)
    return " ".join(s.split())


def exact_match(pred: str, golds: Sequence[str]) -> float:
    return float(max(normalize_answer(pred) == normalize_answer(g) for g in golds))


def f1(pred: str, golds: Sequence[str]) -> float:
    def one(p: str, g: str) -> float:
        pt, gt = normalize_answer(p).split(), normalize_answer(g).split()
        common = Counter(pt) & Counter(gt)
        same = sum(common.values())
        if not pt or not gt:
            return float(pt == gt)
        if same == 0:
            return 0.0
        prec, rec = same / len(pt), same / len(gt)
        return 2 * prec * rec / (prec + rec)

    return max(one(pred, g) for g in golds)


def contains_answer(text: str, golds: Sequence[str]) -> bool:
    t = normalize_answer(text)
    return any(normalize_answer(g) and normalize_answer(g) in t for g in golds)


# --------------------------------------------------------------------------- statistics
def mean(xs: Sequence[float]) -> float:
    return sum(xs) / len(xs) if xs else float("nan")


def bootstrap_ci(xs: Sequence[float], *, n: int = 2000, alpha: float = 0.05, seed: int = 0) -> tuple[float, float, float]:
    """(mean, low, high): percentile bootstrap confidence interval of the mean."""
    if not xs:
        return (float("nan"),) * 3
    rng = random.Random(seed)
    k = len(xs)
    means = sorted(sum(xs[rng.randrange(k)] for _ in range(k)) / k for _ in range(n))
    return mean(xs), means[int(alpha / 2 * n)], means[min(n - 1, int((1 - alpha / 2) * n))]


def paired_bootstrap(a: Sequence[float], b: Sequence[float], *, n: int = 2000, seed: int = 0) -> dict[str, float]:
    """Difference b - a on the same items: mean, 95% CI and a two-sided bootstrap p-value."""
    assert len(a) == len(b), "paired samples must have equal length"
    d = [y - x for x, y in zip(a, b)]
    m, lo, hi = bootstrap_ci(d, n=n, seed=seed)
    rng = random.Random(seed + 1)
    k = len(d)
    centered = [x - m for x in d]
    extreme = sum(abs(sum(centered[rng.randrange(k)] for _ in range(k)) / k) >= abs(m) for _ in range(n)) if k else 0
    return {"diff": m, "ci_low": lo, "ci_high": hi, "p": (extreme + 1) / (n + 1)}


def mcnemar(a: Sequence[bool], b: Sequence[bool]) -> dict[str, float]:
    """Exact (binomial) McNemar test for paired right/wrong outcomes. b10: a right & b wrong."""
    b10 = sum(1 for x, y in zip(a, b) if x and not y)
    b01 = sum(1 for x, y in zip(a, b) if y and not x)
    n = b10 + b01
    if n == 0:
        return {"a_only": 0, "b_only": 0, "p": 1.0}
    k = min(b10, b01)
    p = min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n)
    return {"a_only": b10, "b_only": b01, "p": p}


def roc_auc(scores: Sequence[float], labels: Sequence[bool]) -> float:
    """P(score of a random positive > score of a random negative), ties count half (Mann-Whitney)."""
    pos = [s for s, y in zip(scores, labels) if y]
    neg = [s for s, y in zip(scores, labels) if not y]
    if not pos or not neg:
        return float("nan")
    wins = sum(1.0 if p > q else 0.5 if p == q else 0.0 for p in pos for q in neg)
    return wins / (len(pos) * len(neg))


def _ranks(xs: Sequence[float]) -> list[float]:
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    ranks = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def spearman(x: Sequence[float], y: Sequence[float]) -> float:
    if len(x) < 3:
        return float("nan")
    rx, ry = _ranks(x), _ranks(y)
    mx, my = mean(rx), mean(ry)
    cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    vx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    vy = math.sqrt(sum((b - my) ** 2 for b in ry))
    return cov / (vx * vy) if vx and vy else float("nan")


def fmt_ci(m: float, lo: float, hi: float, pct: bool = True) -> str:
    if math.isnan(m):
        return "–"
    f = (lambda v: f"{100 * v:.1f}") if pct else (lambda v: f"{v:.3f}")
    return f"{f(m)} [{f(lo)}, {f(hi)}]"

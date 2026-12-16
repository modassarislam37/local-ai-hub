"""Public benchmarks, downloaded once from their original sources and cached in experiments/data/.

Every file's SHA-256 is recorded in the run manifest, and samples are drawn with a fixed seed, so a run
can be repeated exactly. Nothing here is user data.

* GSM8K (Cobbe et al., 2021): grade-school maths word problems; numeric answers -> exact match.
* MBPP sanitized (Austin et al., 2021): short Python tasks with unit tests -> pass@1 by execution.
* SQuAD v1.1 dev (Rajpurkar et al., 2016): Wikipedia paragraphs and questions -> retrieval and QA (EM/F1).
"""
from __future__ import annotations

import hashlib
import json
import random
import re
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DATA = Path(__file__).resolve().parents[1] / "data"

SOURCES = {
    "gsm8k_test": "https://raw.githubusercontent.com/openai/grade-school-math/master/grade_school_math/data/test.jsonl",
    "gsm8k_train": "https://raw.githubusercontent.com/openai/grade-school-math/master/grade_school_math/data/train.jsonl",
    "mbpp": "https://raw.githubusercontent.com/google-research/google-research/master/mbpp/sanitized-mbpp.json",
    "squad_dev": "https://rajpurkar.github.io/SQuAD-explorer/dataset/dev-v1.1.json",
}
FILES = {"gsm8k_test": "gsm8k_test.jsonl", "gsm8k_train": "gsm8k_train.jsonl", "mbpp": "mbpp_sanitized.json",
         "squad_dev": "squad_dev_v1.1.json"}


@dataclass
class Item:
    id: str
    prompt: str
    answer: str  # gold answer (number, reference solution, or answer text)
    meta: dict[str, Any] = field(default_factory=dict)


def fetch(name: str) -> Path:
    """Download a dataset file once (atomic write); returns its path."""
    DATA.mkdir(parents=True, exist_ok=True)
    path = DATA / FILES[name]
    if not path.exists():
        tmp = path.with_suffix(".part")
        req = urllib.request.Request(SOURCES[name], headers={"User-Agent": "local-ai-hub-experiments"})
        with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:  # noqa: S310 - fixed https URLs
            while chunk := r.read(1 << 20):
                f.write(chunk)
        tmp.replace(path)
    return path


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def provenance(names: list[str]) -> dict[str, dict[str, str]]:
    return {n: {"url": SOURCES[n], "sha256": sha256(fetch(n))} for n in names}


def _sample(items: list[Item], n: int | None, seed: int) -> list[Item]:
    if n is None or n >= len(items):
        return items
    return random.Random(seed).sample(items, n)


# --------------------------------------------------------------------------- GSM8K
def gsm8k_gold(solution: str) -> str:
    """The final answer after '####', normalised (no thousands separators)."""
    return solution.split("####")[-1].strip().replace(",", "")


def gsm8k(split: str = "test", n: int | None = None, seed: int = 0) -> list[Item]:
    rows = [json.loads(line) for line in fetch(f"gsm8k_{split}").read_text().splitlines() if line.strip()]
    items = [Item(f"gsm8k-{split}-{i}", r["question"], gsm8k_gold(r["answer"]), {"solution": r["answer"]})
             for i, r in enumerate(rows)]
    return _sample(items, n, seed)


# --------------------------------------------------------------------------- MBPP
def mbpp(n: int | None = None, seed: int = 0) -> list[Item]:
    rows = json.loads(fetch("mbpp").read_text())
    items = []
    for r in rows:
        fn = re.search(r"assert\s+(?:not\s+)?\(?\s*(?:math\.isclose\()?\s*(?:set\()?\s*([A-Za-z_]\w*)\s*\(", r["test_list"][0])
        items.append(Item(f"mbpp-{r['task_id']}", r["prompt"], r["code"],
                          {"tests": r["test_list"], "imports": r.get("test_imports") or [],
                           "entry_point": fn.group(1) if fn else None}))
    return _sample(items, n, seed)


# --------------------------------------------------------------------------- SQuAD
def squad(n_articles: int = 8, n_questions: int | None = 200, seed: int = 0) -> tuple[list[dict], list[Item]]:
    """(documents, questions). Documents are whole Wikipedia articles (paragraphs joined); every question
    comes from one of these articles, so the answer is somewhere in the corpus."""
    data = json.loads(fetch("squad_dev").read_text())["data"]
    articles = random.Random(seed).sample(data, min(n_articles, len(data)))
    docs, qs = [], []
    for a in articles:
        title = a["title"].replace("_", " ")
        paras = [p["context"] for p in a["paragraphs"]]
        docs.append({"title": title, "text": f"# {title}\n\n" + "\n\n".join(paras)})
        for pi, p in enumerate(a["paragraphs"]):
            for q in p["qas"]:
                qs.append(Item(f"squad-{q['id']}", q["question"], q["answers"][0]["text"],
                               {"answers": sorted({x["text"] for x in q["answers"]}), "title": title,
                                "context": p["context"], "paragraph": pi}))
    return docs, _sample(qs, n_questions, seed + 1)

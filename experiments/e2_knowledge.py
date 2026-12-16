"""E2 · Does the knowledge base make answers better?

Corpus: whole Wikipedia articles from SQuAD v1.1 dev, indexed through the hub's own knowledge base
(the same extraction, chunking, FTS5 index and embeddings a user gets). Questions come from those
articles, so every answer is somewhere in the corpus.

* **Retrieval**: recall@1/3/5 (a retrieved passage contains a gold answer) and MRR, for keyword,
  semantic (needs a local embedding model) and hybrid search, plus search latency.
* **Answers**: each model answers (a) closed-book, (b) with the passages the hub actually adds to a chat
  (``context_block``), and (c) with the gold paragraph (upper bound). SQuAD EM / F1; paired tests of
  hub vs closed-book.
"""
from __future__ import annotations

import time
from typing import Any

from experiments.bench import datasets, harness, metrics, prompts
from experiments.bench.harness import Recorder, ask, gather_limited, log


async def _index(docs: list[dict], embed_model: str | None) -> dict[str, Any]:
    from sqlalchemy import func, select

    from hub.core.settings_store import set_setting
    from hub.database.engine import session_scope
    from hub.database.models import Embedding, KnowledgeBase, KnowledgeChunk
    from hub.knowledge import service as kb
    from hub.memory import semantic

    with session_scope() as db:
        k = db.scalar(select(KnowledgeBase).where(KnowledgeBase.name == "E2 SQuAD"))
        if k is None:
            k = KnowledgeBase(name="E2 SQuAD", auto_use=True)
            db.add(k)
            db.flush()
        kb_id = k.id
        have = db.scalar(select(func.count(KnowledgeChunk.id)).where(KnowledgeChunk.kb_id == kb_id))
        if embed_model:
            set_setting("embedding_model", embed_model, db)
    t0 = time.perf_counter()
    if not have:
        for d in docs:
            kb.add_document(kb_id, "text", f"{d['title']}.md", d["text"].encode(), title=d["title"])
    ingest = time.perf_counter() - t0
    t0 = time.perf_counter()
    model = None
    with session_scope() as db:
        target = semantic.embedding_target(db)
        model = target[1] if target else None
    if model:
        while (await kb.index_pending(limit=256)).get("indexed"):
            pass
    with session_scope() as db:
        chunks = db.scalar(select(func.count(KnowledgeChunk.id)))
        embedded = db.scalar(select(func.count(Embedding.id)).where(Embedding.kind == "chunk"))
    return {"kb_id": kb_id, "documents": len(docs), "chunks": chunks, "embedded": embedded, "embedding_model": model,
            "ingest_seconds": round(ingest, 2), "embed_seconds": round(time.perf_counter() - t0, 2)}


async def run(args: Any, run_dir) -> None:  # noqa: ANN001
    from hub.database.engine import session_scope
    from hub.knowledge import service as kb

    rec = Recorder(run_dir / "items.jsonl")
    docs, qs = datasets.squad(n_articles=args.articles, n_questions=args.n, seed=args.seed)
    log(f"E2: indexing {len(docs)} articles")
    index = await _index(docs, args.embed_model)
    log(f"E2: {index['chunks']} passages, {index['embedded']} embedded ({index['embedding_model'] or 'no embedding model'})")
    modes = ["keyword"] + (["semantic", "hybrid"] if index["embedding_model"] else [])

    # retrieval
    for mode in modes:
        for q in qs:
            key = f"retrieve|{mode}|{q.id}"
            if key in rec.done:
                continue
            t0 = time.perf_counter()
            with session_scope() as db:
                hits = kb.search(db, q.prompt, limit=5, mode=mode)
            ms = (time.perf_counter() - t0) * 1000
            ranks = [i + 1 for i, h in enumerate(hits) if metrics.contains_answer(h["text"], q.meta["answers"])]
            rec.add(key, kind="retrieve", mode=mode, item=q.id, first_hit=ranks[0] if ranks else None, ms=round(ms, 1))

    # answers
    async def qa(m, q, cond):  # noqa: ANN001, ANN202
        key = f"qa|{m}|{cond}|{q.id}"
        if key in rec.done:
            return
        system, context = "", None
        if cond == "hub":
            with session_scope() as db:
                block, sources, _ = kb.context_block(db, q.prompt, user=None, cloud=False, limit=args.k)
            system = f"{prompts.RAG_SYSTEM}\n\n{block}" if block else ""
        elif cond == "oracle":
            context = q.meta["context"]
        r = await ask(m, prompts.short_answer(q.prompt, context), system=system, max_tokens=64, purpose="exp:e2")
        pred = r.text.strip().splitlines()[0] if r.text.strip() else ""
        rec.add(key, kind="qa", model=m, cond=cond, item=q.id, pred=pred[:300],
                em=metrics.exact_match(pred, q.meta["answers"]), f1=metrics.f1(pred, q.meta["answers"]),
                seconds=round(r.seconds, 2))

    log(f"E2: answering {len(qs)} questions × {len(args.models)} models × 3 conditions")
    await gather_limited(args.concurrency, [qa(m, q, c) for m in args.models for c in ("closed", "hub", "oracle")
                                            for q in qs])
    summarize(rec, run_dir, args, index, modes, [q.id for q in qs])


def summarize(rec: Recorder, run_dir, args: Any, index: dict, modes: list[str], ids: list[str]) -> dict:  # noqa: ANN001
    out: dict[str, Any] = {"index": index, "retrieval": {}, "qa": {}}
    for mode in modes:
        rows = [r for r in rec.where(kind="retrieve", mode=mode) if r["item"] in ids]
        out["retrieval"][mode] = {
            **{f"recall@{k}": metrics.bootstrap_ci([float(r["first_hit"] is not None and r["first_hit"] <= k) for r in rows])
               for k in (1, 3, 5)},
            "mrr": metrics.mean([1 / r["first_hit"] if r["first_hit"] else 0.0 for r in rows]),
            "ms_mean": metrics.mean([r["ms"] for r in rows]), "n": len(rows)}
    for m in args.models:
        per = {c: {r["item"]: r for r in rec.where(kind="qa", model=m, cond=c)} for c in ("closed", "hub", "oracle")}
        common = [i for i in ids if all(i in per[c] for c in per)]
        res: dict[str, Any] = {"n": len(common)}
        for c in per:
            res[c] = {"em": metrics.bootstrap_ci([per[c][i]["em"] for i in common]),
                      "f1": metrics.bootstrap_ci([per[c][i]["f1"] for i in common]),
                      "seconds": metrics.mean([per[c][i]["seconds"] for i in common])}
        res["hub_vs_closed_f1"] = metrics.paired_bootstrap([per["closed"][i]["f1"] for i in common],
                                                           [per["hub"][i]["f1"] for i in common])
        res["hub_vs_closed_em"] = metrics.mcnemar([per["closed"][i]["em"] > 0 for i in common],
                                                  [per["hub"][i]["em"] > 0 for i in common])
        out["qa"][m] = res

    md = ["# E2 · Knowledge base (SQuAD v1.1 dev)", "",
          f"{index['documents']} articles → {index['chunks']} passages; embedding model: "
          f"{index['embedding_model'] or 'none (keyword only)'}; seed {args.seed}; top-k {args.k}.", "",
          "## Retrieval (a passage contains a gold answer)", "",
          "| Search | Recall@1 | Recall@3 | Recall@5 | MRR | ms |", "|---|---|---|---|---|---|"]
    for mode, r in out["retrieval"].items():
        md.append(f"| {mode} | {metrics.fmt_ci(*r['recall@1'])} | {metrics.fmt_ci(*r['recall@3'])} | "
                  f"{metrics.fmt_ci(*r['recall@5'])} | {r['mrr']:.3f} | {r['ms_mean']:.1f} |")
    md += ["", "## Answers (SQuAD EM / F1, %, 95% CI)", "",
           "| Model | Closed-book F1 | With hub knowledge F1 | Gold paragraph F1 | Hub − closed (F1, p) | EM closed → hub (McNemar p) |",
           "|---|---|---|---|---|---|"]
    for m, r in out["qa"].items():
        d, mc = r["hub_vs_closed_f1"], r["hub_vs_closed_em"]
        md.append(f"| {m} | {metrics.fmt_ci(*r['closed']['f1'])} | {metrics.fmt_ci(*r['hub']['f1'])} | "
                  f"{metrics.fmt_ci(*r['oracle']['f1'])} | {100 * d['diff']:+.1f} [{100 * d['ci_low']:+.1f}, "
                  f"{100 * d['ci_high']:+.1f}], p={d['p']:.3g} | {100 * r['closed']['em'][0]:.1f} → "
                  f"{100 * r['hub']['em'][0]:.1f}, p={mc['p']:.3g} |")
    harness.write_summary(run_dir, out, "\n".join(md))
    return out

"""Evaluate retrieval and optionally Groq answers on the bundled grocery catalog."""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
from pathlib import Path
from statistics import mean

from dotenv import load_dotenv

from .pipeline import CATALOG, DEFAULT_INDEX_DIR, PROJECT_ROOT, Hit, RAGPipeline
from .rag_eval_prompt import CASES, Case


FOODS = Path(__file__).with_name("benchmark") / "foods.csv"


def benchmark_cases(split):
    with FOODS.open(encoding="utf-8") as file:
        names = {r["fdc_id"]: r["Product Name"] for r in csv.DictReader(file)}
    cases = []
    with FOODS.with_name("relevance.csv").open(encoding="utf-8") as file:
        rows = csv.reader(file)
        ids = next(rows)[2:]
        if set(ids) != names.keys() or len(ids) != len(names):
            raise ValueError("Relevance columns must match unique food IDs")
        for partition, question, *labels in rows:
            if partition == split:
                products = tuple(names[i] for i, flag in zip(ids, labels, strict=True) if int(flag))
                cases.append(Case(question, products, "\n".join(products)))
    return cases


def score_retrieval(case: Case, hits: list[Hit], metrics, *, cutoff=3) -> dict:
    from ragas import SingleTurnSample

    hits = hits[:cutoff]
    products = [hit.product for hit in hits]
    sample = SingleTurnSample(
        user_input=case.question, reference=case.reference,
        reference_context_ids=list(case.products), retrieved_context_ids=products,
        retrieved_contexts=[hit.text for hit in hits],
    )
    scores = {metric.name: metric.single_turn_score(sample) if hits else 0.0 for metric in metrics}
    scores["top_1_hit"] = int(bool(products) and products[0] in case.products)
    # Each relevant product earns credit only at its first original rank.
    remaining = set(case.products)
    ideal = sum(1 / math.log2(i + 2) for i in range(min(cutoff, len(remaining))))
    ranks = []
    for rank, product in enumerate(products, 1):
        if product in remaining:
            ranks.append(rank)
            remaining.remove(product)
    scores["mrr"] = 1 / ranks[0] if ranks else 0.0
    dcg = sum(1 / math.log2(rank + 1) for rank in ranks)
    scores["ndcg"] = dcg / ideal if ideal else 0.0
    return {"products": products, "scores": scores}


def score_answer(rag: RAGPipeline, case: Case, judges) -> dict:
    rag.memory.reset()
    answer, hits = rag.query_with_sources(case.question, use_cache=False)
    contexts = [hit.text for hit in hits]
    faithfulness, accuracy = judges
    scores = {
        "faithfulness": faithfulness.score(user_input=case.question, response=answer,
                                           retrieved_contexts=contexts).value,
        "answer_accuracy": accuracy.score(user_input=case.question, response=answer,
                                          reference=case.reference).value,
    }
    return {"answer": answer, "contexts": contexts,
            "scores": {name: score if math.isfinite(score) else None for name, score in scores.items()}}


def evaluate(rag: RAGPipeline, judges=None, *, split="smoke") -> dict:
    from ragas.metrics import IDBasedContextPrecision, IDBasedContextRecall

    metrics = (IDBasedContextPrecision(), IDBasedContextRecall())
    results = []
    k = rag.top_n_rerank
    cases = CASES if split == "smoke" else benchmark_cases(split)
    for case in cases:
        hybrid, reranked = rag.compare_reranker(case.question)
        row = {
            "question": case.question, "reference": case.reference, "expected_products": case.products,
            "hybrid": score_retrieval(case, hybrid, metrics, cutoff=k),
            "reranked": score_retrieval(case, reranked, metrics, cutoff=k),
        }
        if judges:
            row["generation"] = score_answer(rag, case, judges)
        results.append(row)

    summary = {}
    for stage in ("hybrid", "reranked", "generation"):
        if stage not in results[0]:
            continue
        summary[stage] = {}
        for metric in results[0][stage]["scores"]:
            values = [row[stage]["scores"][metric] for row in results if row[stage]["scores"][metric] is not None]
            summary[stage][metric] = mean(values) if values else None
    return {"split": split, "catalog": CATALOG.name if split == "smoke" else FOODS.name, "candidate_count": rag.top_k, "cutoff": k,
            "generation_model": rag.llm_model if judges else None, "summary": summary, "cases": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=PROJECT_ROOT / "rag_results.json")
    parser.add_argument("--live", action="store_true", help="Generate and judge answers with Groq.")
    parser.add_argument("--split", choices=("dev", "test", "smoke"))
    args = parser.parse_args()
    load_dotenv(PROJECT_ROOT / ".env")
    if args.live and not os.getenv("GROQ_API_KEY"):
        parser.error("--live requires GROQ_API_KEY.")
    os.environ.setdefault("RAGAS_DO_NOT_TRACK", "true")
    rag = RAGPipeline()
    split = args.split or ("smoke" if args.live else "dev")
    catalog = CATALOG if split == "smoke" else FOODS
    rag.ingest([catalog], index_dir=DEFAULT_INDEX_DIR / "evaluation" / catalog.stem)
    if args.live:
        from openai import OpenAI
        from ragas.llms import llm_factory
        from ragas.metrics.collections import AnswerAccuracy, Faithfulness

        with OpenAI(api_key=os.environ["GROQ_API_KEY"], base_url="https://api.groq.com/openai/v1") as client:
            llm = llm_factory(rag.llm_model, provider="groq", client=client)
            report = evaluate(rag, (Faithfulness(llm=llm), AnswerAccuracy(llm=llm)), split=split)
    else:
        report = evaluate(rag, split=split)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(json.dumps(report["summary"], indent=2))
    print(f"Saved {len(report['cases'])} cases to {args.output}")


if __name__ == "__main__":
    main()

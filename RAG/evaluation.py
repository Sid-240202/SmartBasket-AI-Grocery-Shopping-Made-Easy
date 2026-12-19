"""Evaluate retrieval and optionally Groq answers on the bundled grocery catalog."""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
from dataclasses import dataclass
from pathlib import Path
from statistics import mean

from dotenv import load_dotenv

from .pipeline import CATALOG, DEFAULT_INDEX_DIR, PROJECT_ROOT, Hit, RAGPipeline


@dataclass(frozen=True)
class Case:
    question: str
    products: tuple[str, ...]
    reference: str


CASES = (
    Case("Which brand carries 10 kg atta?", ("Chapati Atta",), "Aashirvaad lists 10 kg Chapati Atta."),
    Case("What sizes of extra hot chilli powder are listed?", ("Chilli Powder",),
         "Aekshea Chilli Powder comes in 100 g, 400 g and 1 kg packs."),
    Case("What pairs with chana dal?", ("Chana Dal",),
         "Cumin seeds (jeera), ghee and turmeric powder."),
    Case("Which spice blend is described as authentic?", ("Garam Masala",),
         "Aekshea Garam Masala is described as an authentic blend."),
    Case("Which biscuits made from gram flour go with tea?", ("Besan Cookies",),
         "Aekshea Besan Cookies pair with masala chai."),
    Case("Which spices come in 400 g packs?", ("Chilli Powder", "Garam Masala"),
         "Chilli Powder and Garam Masala both come in 400 g packs."),
    Case("Which products list coriander powder as a pairing?", ("Chilli Powder", "Garam Masala"),
         "Chilli Powder and Garam Masala both list coriander powder."),
    Case("Which split peas are sold in a 2 kg bag?", ("Chana Dal",),
         "Aekshea Chana Dal is listed in a 2 kg pack."),
)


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


def score_retrieval(case: Case, hits: list[Hit], metrics) -> dict:
    from ragas import SingleTurnSample

    products = [hit.product for hit in hits]
    sample = SingleTurnSample(
        user_input=case.question, reference=case.reference,
        reference_context_ids=list(case.products), retrieved_context_ids=products,
        retrieved_contexts=[hit.text for hit in hits],
    )
    scores = {metric.name: metric.single_turn_score(sample) if hits else 0.0 for metric in metrics}
    scores["top_1_hit"] = int(bool(products) and products[0] in case.products)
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
            "hybrid": score_retrieval(case, hybrid[:k], metrics),
            "reranked": score_retrieval(case, reranked, metrics),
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

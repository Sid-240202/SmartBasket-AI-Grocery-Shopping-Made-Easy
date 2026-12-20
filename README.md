# SmartBasket AI – Grocery Shopping Made Easy

SmartBasket AI combines a FastAPI grocery store with a conversational catalog search. Shoppers can compare pack sizes, check live stock and place orders. Staff can manage inventory, sync products from Google Sheets and explore purchasing patterns in the [Market Basket web app](basket_app/README.md).

The [LlamaIndex pipeline](RAG/pipeline.py) combines vector search and BM25, then reranks the results. The terminal shows the source rows behind each answer. A [Ragas benchmark](#evaluate-with-ragas) compares retrieval before and after reranking across 320 questions about 631 USDA foods.

## Quick start

Search the 408-product bundled catalog without a database, API key or model download.

Use Python 3.11 or later. For a fresh checkout, clone the repository and enter its directory.

```bash
git clone https://github.com/Sid-240202/SmartBasket-AI-Grocery-Shopping-Made-Easy.git
cd SmartBasket-AI-Grocery-Shopping-Made-Easy
```

Install the [dependencies](requirements.txt) and try a product lookup.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python main.py search --offline "Which brands carry 10 kg atta?"
```

The bundled catalog lists Aashirvaad Chapati Atta in 1 kg, 5 kg and 10 kg packs. These are listed sizes. Connect Supabase to check current stock.

Run `python main.py --help` to list commands. After [database setup](basket_app/README.md), run `python main.py` or `python main.py serve` to start the web app.

## How the commands fit together

[main.py](main.py) routes each command to its implementation. Run `python main.py COMMAND --help` for the available options.

| Command | Implementation | Purpose |
| --- | --- | --- |
| `serve` | [Web server](basket_app/server.py) | Start the FastAPI shop and analytics dashboard |
| `setup` | [Database setup](basket_app/setup.py) | Create an administrator, seed data, or sync a Google Sheet |
| `search` | [Catalog search](RAG/pipeline.py) | Ask one question or chat about products, brands, stock and pack sizes |
| `pipeline` | [Hybrid pipeline](RAG/pipeline.py) | Retrieve and rerank document chunks, then optionally generate an answer |
| `evaluate` | [Ragas evaluation](RAG/evaluation.py) | Compare retrieval rankings and optionally score generated answers |

`search` and `pipeline` use [RAGPipeline](RAG/pipeline.py) for LlamaIndex chunking, retrieval, reranking, chat memory and caching. The [CLI](RAG/cli.py) renders sources, answers and elapsed time with Rich. Edit [rag_prompts.py](RAG/rag_prompts.py) for generation templates and [rag_eval_prompt.py](RAG/rag_eval_prompt.py) for evaluation questions, references, benchmark templates and the fact-checking prompt. Keep the `{evidence}` and `{question}` placeholders in the user template.

## Search the catalog

Start a conversation with the [bundled catalog](basket_app/data/RAG_grocery_products.csv). Ask `Show me chapati atta`, then `What about 5 kg?`.

```bash
python main.py search --offline
```

Use `/reset` to clear chat and cached answers or `/quit` to leave. Catalog search keeps four turns. Inactive chat history and cached answers expire after one hour by default. Use `--no-rerank` to skip the cross-encoder. Offline search uses cached models, falling back to LlamaIndex BM25 if the embedding model is missing. See the [Market Basket guide](basket_app/README.md) for Google Sheets, live stock, and web app setup.

## Run the hybrid RAG pipeline

```bash
python main.py pipeline --retrieve-only "What pairs with chana dal?"
python main.py pipeline --retrieve-only --no-rerank "What pairs with chana dal?"
```

The first run downloads two Hugging Face models if needed. Set `HF_HUB_OFFLINE=1` to use cached models offline.

1. **Chunking** starts with one document per CSV or XLSX row. LlamaIndex splits documents at 1,024, 256, and 128 tokens with zero overlap and indexes the leaf chunks.
2. **Retrieval** combines MiniLM vector similarity (70%) and BM25 (30%) using relative scores.
3. **Reranking** uses a MiniLM cross-encoder to select three of the five candidates. Use `--no-rerank` to see the original five.

The [pipeline](RAG/pipeline.py) defaults to the bundled CSV. Pass `--source path/to/file.pdf` to use a different local file, or repeat `--source` for several files. The pipeline reuses the index in `rag_index/` until the inputs change. Use `--force` to rebuild it.

## Evaluate with Ragas

### Retrieval results

Reranking the five hybrid candidates put a relevant product first on **74 of 80 USDA development queries**, up from 70. On the expanded grocery catalog, the first result matched a labeled product on **5 of 8 queries**, up from 4.

| Dataset | Ranking | Top-1 hit rate | Precision@3 | Recall@3 | MRR@3 | nDCG@3 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| USDA development · 631 foods | Hybrid | 87.50% | 69.17% | 83.98% | 91.46% | 90.01% |
| USDA development · 631 foods | Reranked | 92.50% | 72.08% | 86.52% | 94.38% | 93.89% |
| Grocery smoke · 408 products | Hybrid | 50.00% | 20.83% | 62.50% | 54.17% | 56.25% |
| Grocery smoke · 408 products | Reranked | 62.50% | 20.83% | 62.50% | 62.50% | 62.50% |

These offline scores measure retrieval only. Top-1 counts questions where the first product was relevant. Ragas computes precision and recall from product names, averaged across questions. MRR@3 averages the reciprocal rank of the first relevant product, with zero for a miss. nDCG@3 rewards relevant products more at earlier ranks and normalizes against the ideal ordering. Duplicate products occupy a rank but earn credit only once. The [eight grocery cases](RAG/rag_eval_prompt.py) still use the original labels, so other relevant products added during the expansion can count as misses. The 240 held-out questions were excluded.

### Reproduce the evaluation

```bash
python main.py evaluate --split dev --output rag_index/dev.json
python main.py evaluate --split smoke --output rag_index/smoke.json
```

The [evaluation](RAG/evaluation.py) compares the top three results before and after reranking. It saves per-question rankings and averages to `rag_results.json`. Use `--output path/to/report.json` to choose a different file.

Retrieval evaluation defaults to 80 development questions over 631 unique foods. Tune on development, then run the 240 held-out questions once with the chosen settings. Both splits search all foods. Each food family appears in only one split.

```bash
python main.py evaluate --split test --output rag_index/test.json
```

The [relevance matrix](RAG/benchmark/relevance.csv) has one row per question and one binary column per USDA food ID. Only [food records](RAG/benchmark/foods.csv) enter the index. Ragas scores unique product names. A family is the first comma-separated field of a USDA description. Family questions match all sampled members. Attribute questions require an additional exact field match within the family. These generated labels measure structured lookup. The questions reuse USDA wording and templates, so scores may overstate performance on natural shopper queries. Some families have more than three members, which limits recall at three.

Rebuild the seeded sample from [USDA FoodData Central SR Legacy](https://fdc.nal.usda.gov/download-datasets/) with `python RAG/benchmark/build.py FoodData_Central_sr_legacy_food_csv_2018-04.zip`. The original eight grocery questions remain available as the smoke check. Live mode defaults to that smaller check to limit API calls. Specify a split explicitly for larger live runs.

## Generate and evaluate answers with Groq

Set `GROQ_API_KEY` in the environment or the repository's local `.env` file. These commands send questions and retrieved evidence to Groq. The live evaluation also sends answers and references to the same model for Ragas faithfulness and answer accuracy scoring.

```bash
python main.py pipeline "What pairs with chana dal?"
python main.py evaluate --live --output rag_index/live-results.json
```

## Run tests

```bash
python -m unittest discover -s tests -v
```

PostgreSQL integration tests require a separate disposable database configured through `SUPABASE_TEST_DB_URL`. See the [verification guide](basket_app/README.md#verification).

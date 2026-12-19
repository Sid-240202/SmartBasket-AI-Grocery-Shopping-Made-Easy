# SmartBasket AI – Grocery Shopping Made Easy

SmartBasket AI lets shoppers search an Asian grocery catalog, ask product questions, and place orders. Store staff can manage stock and explore basket analytics in the [Market Basket web app](basket_app/README.md). Developers can [compare retrieval methods with Ragas](#evaluate-with-ragas) using 320 questions across 631 USDA foods.

## Install

Use Python 3.11 or later. For a fresh checkout, clone the repository and enter its directory.

```bash
git clone https://github.com/Sid-240202/SmartBasket-AI-Grocery-Shopping-Made-Easy.git
cd SmartBasket-AI-Grocery-Shopping-Made-Easy
```

From the repository root, install the [dependencies](requirements.txt) for the app, search agent, RAG pipeline, evaluation, and tests.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

Run `python main.py --help` to list commands. After [database setup](basket_app/README.md), run `python main.py` or `python main.py serve` to start the web app.

## How the commands fit together

[main.py](main.py) routes each command to its implementation. Run `python main.py COMMAND --help` for the available options.

| Command | Implementation | Purpose |
| --- | --- | --- |
| `serve` | [Web server](basket_app/server.py) | Start the FastAPI shop and analytics dashboard |
| `setup` | [Database setup](basket_app/setup.py) | Create an administrator, seed data, or sync a Google Sheet |
| `search` | [Catalog agent](RAG/rag_search_agent.py) | Search product records by keyword, brand, and pack size |
| `pipeline` | [Hybrid pipeline](RAG/pipeline.py) | Retrieve and rerank document chunks, then optionally generate an answer |
| `evaluate` | [Ragas evaluation](RAG/evaluation.py) | Compare retrieval rankings and optionally score generated answers |

Edit [RAG/prompt.py](RAG/prompt.py) to change the model instructions. The catalog agent uses `SEARCH_SYSTEM_PROMPT`. The hybrid pipeline uses `PIPELINE_SYSTEM_PROMPT` and `PIPELINE_USER_PROMPT`. Keep the `{evidence}` and `{question}` placeholders in the user template so each request includes its sources and question.

## Search the catalog

Try the [bundled catalog](basket_app/data/RAG_grocery_products.csv) without an API key or database.

```bash
python main.py search --offline "Which brands carry 10 kg atta?"
```

Omit the question to start an interactive session. See the [Market Basket guide](basket_app/README.md) for Google Sheets, live stock, and web app setup.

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

```bash
python main.py evaluate
```

The [evaluation](RAG/evaluation.py) compares the top three results before and after reranking. It saves per-question rankings and averages to `rag_results.json`. Use `--output path/to/report.json` to choose a different file.

Retrieval evaluation defaults to 80 development questions over 631 unique foods. Tune on development, then run the 240 held-out questions once with the chosen settings. Both splits search all foods. Each food family appears in only one split.

```bash
python main.py evaluate --split test --output rag_index/test.json
python main.py evaluate --split smoke --output rag_index/smoke.json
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

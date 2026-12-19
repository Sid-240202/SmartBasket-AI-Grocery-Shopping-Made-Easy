# Asian Grocery AI Assistant

Search an Asian grocery catalog, ask questions about products, and compare retrieval methods with Ragas. The [Market Basket web app](basket_app/README.md) also supports customer orders, stock management, and basket analytics with FastAPI and Supabase PostgreSQL.

## Install

Use Python 3.11 or later. Run these commands from the repository root. The single [requirements.txt](requirements.txt) covers the app, search agent, RAG pipeline, evaluation, and tests.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

Run `python main.py --help` to list commands. After [database setup](basket_app/README.md), run `python main.py` or `python main.py serve` to start the web app.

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

On eight questions about the five bundled products, both methods returned a relevant product first every time. Ragas uses the unique product names as IDs for precision and recall.

| Retrieval method | Precision at 3 | Recall at 3 | Top-one hit rate |
| --- | ---: | ---: | ---: |
| Hybrid | 41.7% | 100% | 100% |
| Hybrid with reranking | 41.7% | 100% | 100% |

Each question has one or two relevant products, so returning three results includes some unrelated items. This small sample showed no measurable improvement from reranking.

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

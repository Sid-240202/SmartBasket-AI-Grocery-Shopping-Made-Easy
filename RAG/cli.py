"""Commands for document queries and interactive catalog search."""

import argparse
import os
import re
from contextlib import ExitStack
from pathlib import Path
from time import perf_counter

from dotenv import load_dotenv
from rich.markdown import Markdown
from rich.panel import Panel

from basket_app.config import CATALOG, ROOT


def ask(rag, question, retrieve_only=False):
    from .pipeline import console, print_sources

    start = perf_counter()
    if retrieve_only:
        print_sources(rag.retrieve(question))
    else:
        answer, hits = rag.query_with_sources(question)
        print_sources(hits)
        console.print(Panel(Markdown(answer), title="Answer"))
    console.print(f"[dim]Response time: {perf_counter() - start:.2f}s[/]")


def main(argv=None):
    from .pipeline import DEFAULT_INDEX_DIR, RAGPipeline

    parser = argparse.ArgumentParser(description="Hybrid RAG over the grocery catalog or local documents.")
    parser.add_argument("question")
    parser.add_argument("--source", type=Path, action="append", help="Repeat for multiple input files.")
    parser.add_argument("--index-dir", type=Path, default=DEFAULT_INDEX_DIR)
    parser.add_argument("--force", action="store_true", help="Rebuild the index.")
    parser.add_argument("--no-rerank", action="store_true")
    parser.add_argument("--retrieve-only", action="store_true", help="Show evidence without calling Groq.")
    args = parser.parse_args(argv)
    load_dotenv(ROOT.parent / ".env")
    if not args.retrieve_only and not os.getenv("GROQ_API_KEY"):
        parser.error("Set GROQ_API_KEY or use --retrieve-only.")
    rag = RAGPipeline(use_reranker=not args.no_rerank)
    rag.ingest(args.source or [CATALOG], force=args.force, index_dir=args.index_dir)
    ask(rag, args.question, args.retrieve_only)


def offline_models(no_rerank):
    """Resolve local snapshots only. LlamaIndex BM25 needs no model files."""
    from huggingface_hub import snapshot_download
    from huggingface_hub.errors import LocalEntryNotFoundError
    from llama_index.core.utils import get_cache_dir
    from .pipeline import DEFAULT_EMBEDDING, DEFAULT_RERANKER, errors

    try:
        embedding = snapshot_download(DEFAULT_EMBEDDING, cache_dir=get_cache_dir(), local_files_only=True)
    except LocalEntryNotFoundError:
        errors.print("No cached embedding model. Using BM25 only.")
        return {"embedding_model": None, "use_reranker": False}
    settings = {"embedding_model": embedding, "use_reranker": False}
    if not no_rerank:
        try:
            reranker = snapshot_download(DEFAULT_RERANKER, local_files_only=True)
            settings.update(reranker_model=reranker, use_reranker=True)
        except LocalEntryNotFoundError:
            errors.print("No cached reranker. Using hybrid results.")
    return settings


def search_main(argv=None):
    parser = argparse.ArgumentParser(description="Search the grocery catalog interactively or ask one question.")
    parser.add_argument("question", nargs="*")
    parser.add_argument("--source", help="CSV/XLSX path, Google Sheet URL, or 'supabase'.")
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--offline", action="store_true", help="Use a local catalog and skip external providers.")
    parser.add_argument("--no-web", action="store_true", help="Disable Tavily fallback.")
    parser.add_argument("--no-rerank", action="store_true")
    args = parser.parse_args(argv)
    load_dotenv(ROOT.parent / ".env")
    if args.env_file:
        load_dotenv(args.env_file)
    if args.offline:
        os.environ["HF_HUB_OFFLINE"] = "1"

    from . import catalog
    from .pipeline import RAGPipeline, console, errors

    source = args.source or catalog.default_source(args.offline)
    if args.offline and catalog.remote(source):
        parser.error("--offline requires a local catalog file.")
    model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]+", model):
        parser.error("GEMINI_MODEL must be a model ID.")
    settings = offline_models(args.no_rerank) if args.offline else {"use_reranker": not args.no_rerank}
    rag = RAGPipeline(
        llm_model=model, max_tokens=600,
        gemini_key="" if args.offline else os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY", ""),
        tavily_key="" if args.offline or args.no_web else os.getenv("TAVILY_API_KEY", ""),
        **settings,
    )
    with ExitStack() as stack:
        try:
            label, load_rows = stack.enter_context(catalog.open_catalog(source))
            rows = load_rows()
        except Exception as error:
            if args.source or source == str(CATALOG):
                parser.exit(1, f"Could not open the selected catalog ({type(error).__name__}).\n")
            errors.print(f"Configured catalog unavailable ({type(error).__name__}). Using the bundled snapshot.")
            source = str(CATALOG)
            label, load_rows = stack.enter_context(catalog.open_catalog(source))
            rows = load_rows()
        rag.ingest_catalog(rows, label)
        if args.question:
            ask(rag, " ".join(args.question))
            return 0
        console.print("Market Basket assistant. Type /reset to clear context or /quit to exit.")
        while True:
            try:
                question = console.input("\n[bold]You:[/] ").strip()
            except (EOFError, KeyboardInterrupt):
                console.print()
                return 0
            if question.casefold() in {"/quit", "/exit"}:
                return 0
            if question.casefold() == "/reset":
                rag.reset()
                console.print("Conversation context cleared.")
            elif question:
                if source == "supabase":
                    try:
                        current = load_rows()
                        if current != rows:
                            rag.ingest_catalog(current, label, refresh=True)
                            rows = current
                    except Exception as error:
                        errors.print(f"Live catalog unavailable ({type(error).__name__}).")
                        continue
                ask(rag, question)

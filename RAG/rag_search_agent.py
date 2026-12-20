"""Compatibility entry point for python -m RAG.rag_search_agent."""

from .cli import search_main as main

if __name__ == "__main__":
    raise SystemExit(main())

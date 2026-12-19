"""Compatibility entry point for the original catalog search command."""

from RAG.rag_search_agent import *  # noqa: F403
from RAG.rag_search_agent import main

if __name__ == "__main__":
    raise SystemExit(main())

"""Run Market Basket, search the catalog, or evaluate the RAG pipeline."""

import argparse
import sys

from basket_app.main import app

__all__ = ["app", "main"]


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog="Use COMMAND --help for command options.")
    parser.add_argument("command", nargs="?", default="serve",
                        choices=["serve", "setup", "search", "pipeline", "evaluate"],
                        help="Defaults to serve.")
    command = parser.parse_args(sys.argv[1:2]).command

    # Forward the remaining options to each module's own argument parser.
    if len(sys.argv) > 1:
        sys.argv[0] += " " + sys.argv.pop(1)
    if command == "serve":
        argparse.ArgumentParser(description="Start the Market Basket web server.").parse_args()
        from basket_app.server import main as run
    elif command == "setup":
        from basket_app.setup import main as run
    elif command == "search":
        from RAG.rag_search_agent import main as run
    elif command == "pipeline":
        from RAG.pipeline import main as run
    else:
        from RAG.evaluation import main as run
    return run()


if __name__ == "__main__":
    raise SystemExit(main())

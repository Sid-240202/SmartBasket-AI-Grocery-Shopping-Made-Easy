# Asian Grocery AI Assistant

Market Basket is a FastAPI grocery shop and basket analytics dashboard backed by PostgreSQL. Customers can search the catalog, ask about availability and pairings, and place orders. Staff can manage stock and orders, import data, and explore historical shopping patterns.

## Run a catalog search locally

Use Python 3.11 or later. The standalone assistant can search the bundled catalog without an API key or database.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python rag_search_agent.py --offline "Which brands carry 10 kg atta?"
```

See the [Market Basket guide](basket_app/README.md) for Supabase setup, the browser app, Google Sheets imports, and tests.

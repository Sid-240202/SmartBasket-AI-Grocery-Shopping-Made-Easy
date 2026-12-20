# SmartBasket AI – Market Basket web app

Market Basket uses FastAPI and Supabase PostgreSQL. The historical PAI dashboard and live grocery shop share a browser workspace, with access controlled by the signed-in account's role.

## Run locally

Use Python 3.11 or later. Keep database credentials and the application signing secret in the repository-root `.env`. For a fresh checkout, create `.env` and set `SUPABASE_DB_URL` and `PAI_SECRET_KEY`. Get the PostgreSQL URI from **Connect** in Supabase. The **Session pooler** URI works on IPv4-only networks. Download the database CA from **Database Settings → SSL Configuration**, save it as `.supabase-ca.crt` and set `PGSSLROOTCERT=.supabase-ca.crt` in `.env`. Generate a signing secret with `openssl rand -hex 32`. [Supabase connection guide](https://supabase.com/docs/guides/database/connecting-to-postgres)

From the repository root, install the dependencies and set up your first administrator. The setup command prompts for a password when it creates an account. It also accepts the username of an existing account to promote it.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python main.py setup --admin your_admin_username
python main.py serve
```

Open `http://127.0.0.1:8000`. Open `/docs` for the API reference. You can also start the app with `uvicorn main:app --reload`. The schema migration creates the app's private `basketly` schema with row-level security. The FastAPI database role owns the schema and handles all browser access. Sign-in uses app accounts, hashed passwords, and short-lived session cookies. Set `ALLOW_REGISTRATION=false` to close customer signup. Set `COOKIE_SECURE=true` when serving the app over HTTPS.

## Bring in your data

Admins can load either bundled dataset in **Data tools**. For a fresh database, use one of the following setup commands to seed the empty tables. The legacy option reads the existing SQLite database and retains edits, aggregated quantities and synthetic-member labels.

```bash
python main.py setup --seed
python main.py setup --legacy-sqlite basket_app/data/baskets.sqlite3
```

The basket importer accepts the original PAI headers `Member_number`, `Date`, and `itemDescription`, with dates in `DD-MM-YYYY`. It also accepts the app's basket CSV export, including its `quantity` and `record_source` columns. A valid basket upload replaces the historical dataset. The catalog importer accepts the bundled grocery sheet's columns and updates products by name while preserving stock and visibility. UTF-8 uploads can be up to 5 MiB. Set `RAG_PRODUCT_SOURCE` before running `--seed` to use a local CSV, XLSX or published Google Sheet.

Set `GOOGLE_SHEET_URL` in `.env` to use a readable Google Sheet. When the link includes a worksheet ID, imports use that tab. In the app, use **Data tools → Sync from Google Sheets** to merge the sheet into Supabase. The store and its assistant then use the updated catalog with Supabase stock. Each sync appears in **Resource history**. To sync from the terminal, run `python main.py setup --sync-google-sheet`.

## Roles and workflows

| Profile | Access |
| --- | --- |
| Admin | Create accounts, assign roles, block or unblock accounts, review the account audit history, and view analytics. Fulfill or cancel orders, review inventory and dataset history, and edit historical basket records, import data, export CSV and Excel, and edit the assistant's catalog, keywords, pairings and stock. |
| Data analyst | View and filter live customer orders by username. Explore historical basket records, item rankings, monthly trends, basket sizes and co-purchases. Download the filtered historical records as CSV. |
| Customer | Sign up, browse and search active products, build a basket, place orders and see their own order history. Ask the basket assistant about stock, popularity and pairings. |

Changing an account's access or password revokes its existing sessions. As in the Basketly reference, admins can change another administrator's role and must demote that account before blocking it. Admins update stock from **Products → Edit**. Imported products start at zero stock until an admin sets their quantities. Checkout saves the order and deducts stock in one transaction. A retry with the same request ID returns the existing order. Customers and staff can filter orders by **Placed**, **Fulfilled**, or **Cancelled**. An admin can fulfill a placed order or cancel it to return its units to stock. Cancelled quantities are excluded from popularity and ordered-unit totals.

**Resource history** records opening stock, manual adjustments, and order-related deductions and returns. Order movements link to the order ID. Dataset loads record the basket or catalog source, the account that loaded it, and the rows written or skipped. Existing datasets and stock have an opening snapshot dated when tracking was enabled. Existing orders start with the **Placed** status.

The assistant checks availability against the active catalog. It uses aggregate live order quantities for popularity and labels historical PAI rankings when it uses those instead. Recommendations cite catalog pairings or historical co-purchases. Optional `GEMINI_API_KEY` enables summaries of recommendation evidence. The assistant answers directly from the retrieved evidence when that option is unset. Catalog edits apply to the assistant in this app. The standalone search agent reads the live catalog when Supabase is configured and neither `--source` nor `RAG_PRODUCT_SOURCE` overrides it.

Historical baskets group purchases by member and date. Repeated product rows contribute to quantity. The bundled sample includes 200 explicitly labelled synthetic records for member 5001. The historical dataset has no prices or revenue. The shop records inventory quantities and order history.

## Standalone grocery search agent

Run a single question or start an interactive session. Follow-up questions can refer to the previous product or brand. The agent keeps at most four recent turns for the current topic in memory. Type `/reset` to clear that context.

```bash
python main.py search "Which brands carry 10 kg atta?"
python main.py search --offline
python main.py search --source supabase "Is chapati atta in stock?"
```

Set `RAG_PRODUCT_SOURCE` to a local CSV or XLSX, or set `GOOGLE_SHEET_URL` for a published sheet. `--source` overrides the configured catalog. When both are configured, Supabase takes priority over `GOOGLE_SHEET_URL`. All sources use the same in-memory LlamaIndex pipeline. Supabase mode checks active rows before each question and reindexes when the catalog changes. Chat expires after one idle hour and `/reset` also clears the answer cache. `--offline` uses a local file, skips Gemini and Tavily, and uses BM25 alone if the embedding model is unavailable. Without a Gemini key, the CLI answers with the retrieved evidence. Set `TAVILY_API_KEY` to enable web lookup when the catalog has no relevant results or a question asks about online listings. The LlamaIndex Tavily adapter requests advanced search with up to two results. Use `--no-web` to disable that lookup.

## Verification

```bash
python -m unittest discover -s tests -v
```

Set `SUPABASE_TEST_DB_URL` to a separate, disposable PostgreSQL database to include the API integration suite. The tests refuse to run if that database already has a `basketly` schema. They create and remove their test schema during the run.

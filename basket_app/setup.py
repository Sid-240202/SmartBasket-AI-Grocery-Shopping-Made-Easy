from __future__ import annotations

import argparse
import json
import os
import sqlite3
from getpass import getpass
from pathlib import Path

import psycopg
from pydantic import TypeAdapter, ValidationError
from psycopg_pool import PoolTimeout

from basket_app.config import CATALOG, DATASET, ROOT, Settings
from basket_app.postgres import PostgresStore
from basket_app.schemas import Password, Username
from basket_app.security import HASHER
from basket_app.sources import read_google_catalog, read_tabular_source


def import_legacy(database, path):
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as source:
        source.row_factory = sqlite3.Row
        member_fields = {row["name"] for row in source.execute("PRAGMA table_info(members)")}
        origin = "'original'"
        if "is_synthetic" in member_fields:
            origin = "CASE WHEN m.is_synthetic = 1 THEN 'synthetic' ELSE 'original' END"
        baskets = [dict(row) for row in source.execute(
            f"""
            SELECT b.member_number, b.purchase_date, i.description AS item, bi.quantity,
                   {origin} AS record_source
            FROM baskets b JOIN basket_items bi USING(basket_id) JOIN items i USING(item_id)
            JOIN members m ON m.member_number = b.member_number
            """
        )]
        tables = {row["name"] for row in source.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        catalog = []
        if "rag_products" in tables:
            for row in source.execute("SELECT * FROM rag_products"):
                catalog.append(json.loads(row["attributes_json"]) | dict(row))
    loaded = database.replace_baskets(baskets, source=path.name, initial=True) if baskets else False
    report = database.import_catalog(catalog, source=path.name, initial=True) if catalog else None
    print(f"Legacy migration finished. Imported {len(baskets) if loaded else 0} basket lines and "
          f"{report['imported_products'] if report else 0} catalog products into empty datasets.")


def main():
    parser = argparse.ArgumentParser(description="Initialize the Market Basket database.")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--seed", action="store_true", help="Load the bundled samples into empty datasets.")
    source.add_argument("--legacy-sqlite", type=Path, help="Copy an existing local SQLite dataset into empty datasets.")
    source.add_argument("--sync-google-sheet", action="store_true", help="Merge the configured Google Sheet into the live product catalog.")
    parser.add_argument("--admin", metavar="USERNAME", help="Create or promote an administrator.")
    args = parser.parse_args()
    database = None
    try:
        settings = Settings.load()
        database = PostgresStore(settings.database_url)
        database.open()
        database.migrate()
        if args.seed:
            rows, basket_report = database.clean_csv(DATASET)
            loaded = database.replace_baskets(
                rows, source=DATASET.name, skipped_rows=basket_report["rejected_rows"], initial=True,
            )
            location = os.getenv("RAG_PRODUCT_SOURCE") or settings.google_sheet_url
            if not location or "your_sheet_id" in location:
                location = str(CATALOG)
            source_label = "Configured remote catalog"
            if not location.startswith(("http://", "https://")):
                location = str(ROOT.parent / location)
                source_label = Path(location).name
            catalog = database.import_catalog(read_tabular_source(location), source=source_label, initial=True)
            print(f"Imported {len(rows) if loaded else 0} basket lines and "
                  f"{catalog['imported_products'] if catalog else 0} catalog products into empty datasets.")
        if args.legacy_sqlite:
            import_legacy(database, args.legacy_sqlite)
        if args.sync_google_sheet:
            report = database.import_catalog(read_google_catalog(settings.google_sheet_url), source="Google Sheets catalog")
            print(f"Synced {report['imported_products']} products from Google Sheets. {report['skipped_rows']} rows skipped.")
        if args.admin:
            username = TypeAdapter(Username).validate_python(args.admin)
            password_hash = None
            if database.account(username=username) is None:
                password = getpass("Administrator password (12+ characters): ")
                if not 12 <= len(password) <= 256:
                    parser.exit(1, "Password must be 12–256 characters.\n")
                if password != getpass("Confirm password: "):
                    parser.exit(1, "Passwords must match.\n")
                password_hash = HASHER.hash(TypeAdapter(Password).validate_python(password))
            database.bootstrap_admin(username, password_hash)
            print(f"Administrator ready: {username}")
        print("Market Basket schema is ready.")
    except ValidationError:
        parser.exit(1, "Use a username of 3–32 letters, digits, dots, underscores or hyphens.\n")
    except (psycopg.Error, PoolTimeout):
        parser.exit(1, "PostgreSQL setup failed. Check the connection details, TLS certificate and database role.\n")
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as error:
        parser.exit(1, f"Setup failed: {error}\n")
    finally:
        if database:
            database.close()


if __name__ == "__main__":
    main()

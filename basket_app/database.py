from __future__ import annotations

import csv
import json
import logging
import sqlite3
from collections import Counter, defaultdict, deque
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from basket_app.sources import normalized_fields, read_tabular_source


LOGGER = logging.getLogger(__name__)
REQUIRED_COLUMNS = {"Member_number", "Date", "itemDescription"}
DATE_FORMAT = "%d-%m-%Y"


def csv_text(value: str) -> str:
    # Protect spreadsheet users while allowing exported text to round-trip.
    if value.startswith("'") or value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


class BasketQueries:
    """Queries shared by the PostgreSQL app and the legacy SQLite store."""

    def write_connection(self):
        return self.connect()

    @staticmethod
    def clean_csv(path: str | Path) -> tuple[list[dict[str, Any]], dict[str, int]]:
        with Path(path).open("r", encoding="utf-8-sig", newline="") as file:
            return BasketQueries.clean_basket_rows(csv.DictReader(file))

    @staticmethod
    def clean_basket_rows(reader: csv.DictReader) -> tuple[list[dict[str, Any]], dict[str, int]]:
        columns = set(reader.fieldnames or ())
        exported = {"member_number", "purchase_date", "item"}.issubset(columns)
        missing = REQUIRED_COLUMNS - columns
        if not exported and missing:
            raise ValueError(f"CSV is missing required columns: {', '.join(sorted(missing))}")
        member_field, date_field, item_field = (
            ("member_number", "purchase_date", "item") if exported else
            ("Member_number", "Date", "itemDescription")
        )
        date_format = "%Y-%m-%d" if exported else DATE_FORMAT
        cleaned: dict[tuple[int, str, str, str], int] = {}
        rejected = 0
        accepted = 0
        for row in reader:
            try:
                member = int(row[member_field].strip())
                date = datetime.strptime(row[date_field].strip(), date_format).date().isoformat()
                value = row[item_field]
                if exported and value.startswith("'") and csv_text(value[1:]) == value:
                    value = value[1:]
                item = " ".join(value.split()).casefold()
                quantity = int(row.get("quantity") or 1)
                source = (row.get("record_source") or "original").strip().casefold()
                if (
                    not 1 <= member <= 2**31 - 1 or not 1 <= quantity <= 2**31 - 1
                    or not item or "\x00" in item or source not in {"original", "synthetic"}
                ):
                    raise ValueError("Invalid basket line")
            except (AttributeError, TypeError, ValueError):
                rejected += 1
                continue
            key = (member, date, item, source)
            cleaned[key] = cleaned.get(key, 0) + quantity
            accepted += 1

        records = [
            {
                "member_number": member,
                "purchase_date": date,
                "item": item,
                "quantity": quantity,
                "record_source": source,
            }
            for (member, date, item, source), quantity in cleaned.items()
        ]
        return records, {
            "source_rows": accepted + rejected,
            "cleaned_rows": accepted,
            "unique_basket_items": len(records),
            "duplicate_rows_aggregated": accepted - len(records),
            "rejected_rows": rejected,
        }

    def _filters(self, filters: dict[str, Any] | None) -> tuple[str, list[Any]]:
        filters = filters or {}
        clauses: list[str] = []
        params: list[Any] = []
        member = filters.get("member_number")
        if member not in (None, ""):
            try:
                params.append(int(member))
            except (TypeError, ValueError) as error:
                raise ValueError("Member number must be an integer.") from error
            clauses.append("b.member_number = ?")
        item = str(filters.get("item", "")).strip()
        if item:
            clauses.append("lower(i.description) LIKE ?")
            params.append(f"%{item.casefold()}%")
        dates: dict[str, str] = {}
        for field, operator in (("date_from", ">="), ("date_to", "<=")):
            value = str(filters.get(field, "")).strip()
            if value:
                try:
                    datetime.strptime(value, "%Y-%m-%d")
                except ValueError as error:
                    raise ValueError(f"{field.replace('_', ' ').title()} must be YYYY-MM-DD.") from error
                clauses.append(f"b.purchase_date {operator} ?")
                params.append(value)
                dates[field] = value
        if (
            "date_from" in dates
            and "date_to" in dates
            and dates["date_from"] > dates["date_to"]
        ):
            raise ValueError("Start date cannot be after end date.")
        for field, operator in (("month", "substr(b.purchase_date, 6, 2)"), ("year", "substr(b.purchase_date, 1, 4)")):
            value = str(filters.get(field, "")).strip()
            if value:
                if not value.isdigit() or (field == "month" and not 1 <= int(value) <= 12):
                    raise ValueError(f"{field.title()} filter is invalid.")
                clauses.append(f"{operator} = ?")
                params.append(f"{int(value):02d}" if field == "month" else value)
        minimum = filters.get("min_basket_size")
        maximum = filters.get("max_basket_size")
        if minimum not in (None, ""):
            try:
                minimum = int(minimum)
            except (TypeError, ValueError) as error:
                raise ValueError("Minimum basket size must be an integer.") from error
            if minimum < 1:
                raise ValueError("Minimum basket size must be positive.")
            clauses.append(
                "(SELECT COUNT(*) FROM basket_items bi WHERE bi.basket_id = b.basket_id) >= ?"
            )
            params.append(minimum)
        if maximum not in (None, ""):
            try:
                maximum = int(maximum)
            except (TypeError, ValueError) as error:
                raise ValueError("Maximum basket size must be an integer.") from error
            if maximum < 1:
                raise ValueError("Maximum basket size must be positive.")
            clauses.append(
                "(SELECT COUNT(*) FROM basket_items bi WHERE bi.basket_id = b.basket_id) <= ?"
            )
            params.append(maximum)
        if minimum not in (None, "") and maximum not in (None, "") and minimum > maximum:
            raise ValueError("Minimum basket size cannot exceed maximum basket size.")
        return (" WHERE " + " AND ".join(clauses) if clauses else ""), params

    def list_records(
        self, filters: dict[str, Any] | None = None, *, limit: int = 100, offset: int = 0
    ) -> list[dict[str, Any]]:
        where, params = self._filters(filters)
        limit = min(max(int(limit), 1), 500)
        offset = max(int(offset), 0)
        query = f"""
            SELECT b.basket_id, b.member_number, m.is_synthetic, b.purchase_date,
                   i.item_id, i.description AS item, bi.quantity
            FROM baskets b
            JOIN basket_items bi ON bi.basket_id = b.basket_id
            JOIN items i ON i.item_id = bi.item_id
            JOIN members m ON m.member_number = b.member_number
            {where}
            ORDER BY b.purchase_date DESC, b.member_number, i.description
            LIMIT ? OFFSET ?
        """
        with self.connect() as connection:
            return [dict(row) for row in connection.execute(query, [*params, limit, offset])]

    def create_record(self, member_number: int, purchase_date: str, item: str, quantity: int = 1) -> None:
        try:
            member = int(member_number)
            date = datetime.strptime(purchase_date, "%Y-%m-%d").date().isoformat()
            count = int(quantity)
        except (TypeError, ValueError) as error:
            raise ValueError("Provide a valid member number, date, and quantity.") from error
        if not isinstance(item, str):
            raise ValueError("Item description must be text.")
        description = " ".join(item.split()).casefold()
        if member < 1 or count < 1 or not description:
            raise ValueError("Member number and quantity must be positive; item is required.")
        with self.write_connection() as connection:
            connection.execute("INSERT INTO members(member_number) VALUES (?) ON CONFLICT DO NOTHING", (member,))
            connection.execute("INSERT INTO items(description) VALUES (?) ON CONFLICT DO NOTHING", (description,))
            connection.execute(
                """
                INSERT INTO baskets(member_number, purchase_date) VALUES (?, ?)
                ON CONFLICT(member_number, purchase_date) DO NOTHING
                """,
                (member, date),
            )
            connection.execute(
                """
                INSERT INTO basket_items(basket_id, item_id, quantity)
                SELECT b.basket_id, i.item_id, ?
                FROM baskets b JOIN items i ON i.description = ?
                WHERE b.member_number = ? AND b.purchase_date = ?
                ON CONFLICT(basket_id, item_id) DO UPDATE SET quantity = basket_items.quantity + excluded.quantity
                """,
                (count, description, member, date),
            )

    def update_record(self, basket_id: int, item_id: int, values: dict[str, Any]) -> None:
        allowed = {"member_number", "purchase_date", "item", "quantity"}
        if not values or set(values) - allowed:
            raise ValueError("Provide one or more valid fields to update.")
        with self.write_connection() as connection:
            exists = connection.execute(
                "SELECT 1 FROM basket_items WHERE basket_id = ? AND item_id = ?",
                (basket_id, item_id),
            ).fetchone()
            if not exists:
                raise ValueError("Basket item was not found.")
            if "member_number" in values or "purchase_date" in values:
                current = connection.execute(
                    "SELECT member_number, purchase_date FROM baskets WHERE basket_id = ?",
                    (basket_id,),
                ).fetchone()
                member = int(values.get("member_number", current["member_number"]))
                if member < 1:
                    raise ValueError("Member number must be positive.")
                date = str(values.get("purchase_date", current["purchase_date"]))
                date = datetime.strptime(date, "%Y-%m-%d").date().isoformat()
                connection.execute("INSERT INTO members(member_number) VALUES (?) ON CONFLICT DO NOTHING", (member,))
                connection.execute(
                    "UPDATE baskets SET member_number = ?, purchase_date = ? WHERE basket_id = ?",
                    (member, date, basket_id),
                )
            if "quantity" in values:
                quantity = int(values["quantity"])
                if quantity < 1:
                    raise ValueError("Quantity must be positive.")
                connection.execute(
                    "UPDATE basket_items SET quantity = ? WHERE basket_id = ? AND item_id = ?",
                    (quantity, basket_id, item_id),
                )
            if "item" in values:
                if not isinstance(values["item"], str):
                    raise ValueError("Item description must be text.")
                description = " ".join(values["item"].split()).casefold()
                if not description:
                    raise ValueError("Item description cannot be empty.")
                connection.execute("INSERT INTO items(description) VALUES (?) ON CONFLICT DO NOTHING", (description,))
                new_item_id = connection.execute(
                    "SELECT item_id FROM items WHERE description = ?", (description,)
                ).fetchone()["item_id"]
                connection.execute(
                    "UPDATE basket_items SET item_id = ? WHERE basket_id = ? AND item_id = ?",
                    (new_item_id, basket_id, item_id),
                )

    def delete_record(self, basket_id: int, item_id: int) -> None:
        with self.write_connection() as connection:
            result = connection.execute(
                "DELETE FROM basket_items WHERE basket_id = ? AND item_id = ?",
                (basket_id, item_id),
            )
            if result.rowcount == 0:
                raise ValueError("Basket item was not found.")
            connection.execute(
                "DELETE FROM baskets WHERE basket_id = ? AND NOT EXISTS "
                "(SELECT 1 FROM basket_items WHERE basket_id = ?)",
                (basket_id, basket_id),
            )

    def summary(self) -> dict[str, Any]:
        with self.connect() as connection:
            totals = connection.execute(
                """
                SELECT COUNT(DISTINCT b.basket_id) AS baskets,
                       COUNT(bi.item_id) AS unique_basket_items,
                       COALESCE(SUM(bi.quantity), 0) AS total_purchases,
                       COUNT(DISTINCT b.member_number) AS members,
                       COUNT(DISTINCT bi.item_id) AS items,
                       COUNT(DISTINCT CASE WHEN m.is_synthetic = 1 THEN b.member_number END)
                           AS synthetic_members
                FROM baskets b
                JOIN members m ON m.member_number = b.member_number
                LEFT JOIN basket_items bi ON bi.basket_id = b.basket_id
                """
            ).fetchone()
            top_items = connection.execute(
                """
                SELECT i.description AS item, SUM(bi.quantity) AS count
                FROM basket_items bi JOIN items i USING(item_id)
                GROUP BY i.item_id ORDER BY count DESC, item LIMIT 10
                """
            ).fetchall()
            monthly = connection.execute(
                "SELECT substr(purchase_date,1,7) AS month, COUNT(*) AS baskets "
                "FROM baskets GROUP BY month ORDER BY month"
            ).fetchall()
            sizes = connection.execute(
                """
                SELECT basket_size AS size, COUNT(*) AS baskets
                FROM (
                    SELECT basket_id, COUNT(*) AS basket_size
                    FROM basket_items GROUP BY basket_id
                ) AS sizes
                GROUP BY basket_size ORDER BY basket_size
                """
            ).fetchall()
            return {
                **dict(totals),
                "top_items": [dict(row) for row in top_items],
                "monthly_activity": [dict(row) for row in monthly],
                "basket_sizes": [dict(row) for row in sizes],
            }

    def item_graph(self) -> dict[str, Counter[str]]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT bi.basket_id, i.description
                FROM basket_items bi JOIN items i USING(item_id)
                ORDER BY bi.basket_id
                """
            ).fetchall()
        baskets: dict[int, set[str]] = defaultdict(set)
        for row in rows:
            baskets[row["basket_id"]].add(row["description"])
        graph: dict[str, Counter[str]] = defaultdict(Counter)
        for basket_items in baskets.values():
            items = sorted(basket_items)
            for index, first in enumerate(items):
                for second in items[index + 1 :]:
                    graph[first][second] += 1
                    graph[second][first] += 1
        return graph

    def related_items(self, item: str, limit: int = 5) -> list[dict[str, Any]]:
        graph = self.item_graph()
        requested = " ".join(item.split()).casefold()
        match = next((name for name in graph if name == requested), None)
        if match is None:
            return []
        # Traverse graph neighbors by breadth-first search, then rank by edge weight.
        visited = {match}
        queue = deque([match])
        candidates: list[tuple[str, int]] = []
        while queue:
            current = queue.popleft()
            for neighbor, weight in graph[current].items():
                if neighbor not in visited:
                    visited.add(neighbor)
                    queue.append(neighbor)
                    shared_baskets = graph[match].get(neighbor, 0)
                    if shared_baskets:
                        candidates.append((neighbor, shared_baskets))
        return [
            {"item": name, "basket_count": weight}
            for name, weight in sorted(candidates, key=lambda pair: (-pair[1], pair[0]))[:limit]
        ]

    def export_csv(self, filters: dict[str, Any] | None = None) -> str:
        where, params = self._filters(filters)
        with self.connect() as connection:
            rows = connection.execute(
                f"""
                SELECT b.basket_id, b.member_number, b.purchase_date, i.description AS item,
                       bi.quantity,
                       CASE WHEN m.is_synthetic = 1 THEN 'synthetic' ELSE 'original' END
                           AS record_source
                FROM baskets b JOIN basket_items bi USING(basket_id)
                JOIN items i USING(item_id)
                JOIN members m ON m.member_number = b.member_number {where}
                ORDER BY b.purchase_date, b.member_number, i.description
                """,
                params,
            ).fetchall()
        import io

        output = io.StringIO()
        writer = csv.DictWriter(
            output,
            fieldnames=[
                "basket_id",
                "member_number",
                "purchase_date",
                "item",
                "quantity",
                "record_source",
            ],
        )
        writer.writeheader()
        writer.writerows(dict(row) | {"item": csv_text(row["item"])} for row in rows)
        return output.getvalue()

    def excel_records(self, filters: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        where, params = self._filters(filters)
        with self.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    f"""
                    SELECT b.basket_id, b.member_number, b.purchase_date,
                           i.description AS item, bi.quantity,
                           CASE WHEN m.is_synthetic = 1 THEN 'synthetic' ELSE 'original' END
                               AS record_source
                    FROM baskets b JOIN basket_items bi USING(basket_id)
                    JOIN items i USING(item_id)
                    JOIN members m ON m.member_number = b.member_number
                    {where}
                    ORDER BY b.purchase_date, b.member_number, i.description
                    """,
                    params,
                )
            ]


class BasketDatabase(BasketQueries):
    """Owns the SQLite schema and operations for basket transactions."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        with self.connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS members (
                    member_number INTEGER PRIMARY KEY,
                    is_synthetic INTEGER NOT NULL DEFAULT 0 CHECK(is_synthetic IN (0, 1))
                );
                CREATE TABLE IF NOT EXISTS items (
                    item_id INTEGER PRIMARY KEY,
                    description TEXT NOT NULL UNIQUE COLLATE NOCASE
                );
                CREATE TABLE IF NOT EXISTS rag_products (
                    product_id INTEGER PRIMARY KEY,
                    product_name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    brand TEXT NOT NULL DEFAULT '',
                    variant TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT '',
                    subcategory TEXT NOT NULL DEFAULT '',
                    pack_sizes TEXT NOT NULL DEFAULT '',
                    keywords TEXT NOT NULL DEFAULT '',
                    cross_sell TEXT NOT NULL DEFAULT '',
                    attributes_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS baskets (
                    basket_id INTEGER PRIMARY KEY,
                    member_number INTEGER NOT NULL REFERENCES members(member_number),
                    purchase_date TEXT NOT NULL,
                    UNIQUE(member_number, purchase_date)
                );
                CREATE TABLE IF NOT EXISTS basket_items (
                    basket_id INTEGER NOT NULL REFERENCES baskets(basket_id) ON DELETE CASCADE,
                    item_id INTEGER NOT NULL REFERENCES items(item_id),
                    quantity INTEGER NOT NULL DEFAULT 1 CHECK(quantity > 0),
                    PRIMARY KEY(basket_id, item_id)
                );
                CREATE INDEX IF NOT EXISTS idx_baskets_member ON baskets(member_number);
                CREATE INDEX IF NOT EXISTS idx_baskets_date ON baskets(purchase_date);
                CREATE INDEX IF NOT EXISTS idx_basket_items_item ON basket_items(item_id);
                """
            )
            member_columns = {
                row["name"] for row in connection.execute("PRAGMA table_info(members)")
            }
            if "is_synthetic" not in member_columns:
                connection.execute(
                    "ALTER TABLE members ADD COLUMN is_synthetic INTEGER NOT NULL DEFAULT 0"
                )

    def import_csv(self, path: str | Path, *, replace: bool = True) -> dict[str, int]:
        records, report = self.clean_csv(path)
        with self.connect() as connection:
            if replace:
                connection.execute("DELETE FROM baskets")
                connection.execute("DELETE FROM items")
                connection.execute("DELETE FROM members")
            for record in records:
                connection.execute(
                    """
                    INSERT INTO members(member_number, is_synthetic) VALUES (?, ?)
                    ON CONFLICT(member_number) DO UPDATE SET
                        is_synthetic = MAX(members.is_synthetic, excluded.is_synthetic)
                    """,
                    (
                        record["member_number"],
                        int(record["record_source"] == "synthetic"),
                    ),
                )
                connection.execute(
                    "INSERT INTO items(description) VALUES (?) ON CONFLICT DO NOTHING", (record["item"],)
                )
                connection.execute(
                    """
                    INSERT INTO baskets(member_number, purchase_date) VALUES (?, ?)
                    ON CONFLICT(member_number, purchase_date) DO NOTHING
                    """,
                    (record["member_number"], record["purchase_date"]),
                )
                connection.execute(
                    """
                    INSERT INTO basket_items(basket_id, item_id, quantity)
                    SELECT baskets.basket_id, items.item_id, ?
                    FROM baskets, items
                    WHERE baskets.member_number = ? AND baskets.purchase_date = ?
                      AND items.description = ?
                    ON CONFLICT(basket_id, item_id) DO UPDATE
                    SET quantity = excluded.quantity
                    """,
                    (
                        record["quantity"],
                        record["member_number"],
                        record["purchase_date"],
                        record["item"],
                    ),
                )
        LOGGER.info("Imported basket dataset: %s", report)
        return report

    def import_rag_catalog(
        self, source: str | Path, *, replace: bool = True
    ) -> dict[str, int]:
        rows = read_tabular_source(source)
        rejected = 0
        products: list[tuple[str, dict[str, str]]] = []
        for row in rows:
            fields = normalized_fields(row)
            name = (
                fields.get("product name (clean)")
                or fields.get("product name")
                or fields.get("original product name")
            )
            if not name:
                rejected += 1
                continue
            products.append((name, fields))
        if not products:
            raise ValueError("The RAG catalog contains no rows with a usable product name.")

        imported = 0
        with self.connect() as connection:
            if replace:
                connection.execute("DELETE FROM rag_products")
            for name, fields in products:
                try:
                    connection.execute(
                        """
                        INSERT INTO rag_products(
                            product_name, brand, variant, category, subcategory,
                            pack_sizes, keywords, cross_sell, attributes_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(product_name) DO UPDATE SET
                            brand = excluded.brand,
                            variant = excluded.variant,
                            category = excluded.category,
                            subcategory = excluded.subcategory,
                            pack_sizes = excluded.pack_sizes,
                            keywords = excluded.keywords,
                            cross_sell = excluded.cross_sell,
                            attributes_json = excluded.attributes_json
                        """,
                        (
                            name,
                            fields.get("brand", ""),
                            fields.get("variant/type", ""),
                            fields.get("primary category", fields.get("category (clean)", "")),
                            fields.get("sub-category", fields.get("subcategory", "")),
                            fields.get("pack size options", ""),
                            " ".join(
                                value
                                for value in (
                                    fields.get("tags", ""),
                                    fields.get("seo keywords", ""),
                                )
                                if value
                            ),
                            fields.get("cross-sell items", ""),
                            json.dumps(fields, ensure_ascii=False),
                        ),
                    )
                    imported += 1
                except sqlite3.IntegrityError:
                    rejected += 1
        LOGGER.info("Imported RAG grocery catalog: source=%s rows=%s", source, imported)
        return {
            "source_rows": len(rows),
            "imported_products": imported,
            "rejected_rows": rejected,
        }

    def search_rag_products(self, query: str, *, limit: int = 8) -> list[dict[str, Any]]:
        tokens = [token for token in query.split() if len(token) > 1]
        if not tokens:
            return []
        conditions = " OR ".join(
            "(product_name LIKE ? OR brand LIKE ? OR category LIKE ? "
            "OR keywords LIKE ? OR cross_sell LIKE ?)"
            for _ in tokens
        )
        params = [
            pattern
            for token in tokens
            for pattern in (f"%{token}%",) * 5
        ]
        with self.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    f"""
                    SELECT product_name, brand, variant, category, subcategory,
                           pack_sizes, keywords, cross_sell
                    FROM rag_products WHERE {conditions}
                    ORDER BY product_name LIMIT ?
                    """,
                    [*params, min(max(limit, 1), 50)],
                )
            ]

    def catalog_products(
        self, search: str = "", *, limit: int = 100, offset: int = 0
    ) -> list[dict[str, Any]]:
        search = search.strip()
        where = ""
        params: list[Any] = []
        if search:
            where = (
                "WHERE product_name LIKE ? OR brand LIKE ? OR category LIKE ? "
                "OR subcategory LIKE ? OR keywords LIKE ? OR cross_sell LIKE ?"
            )
            params.extend([f"%{search}%"] * 6)
        with self.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    "SELECT product_name, brand, variant, category, subcategory, "
                    "pack_sizes, keywords, cross_sell FROM rag_products "
                    f"{where} ORDER BY product_name LIMIT ? OFFSET ?",
                    [*params, min(max(int(limit), 1), 500), max(int(offset), 0)],
                )
            ]

    def count_catalog_products(self, search: str = "") -> int:
        search = search.strip()
        if not search:
            with self.connect() as connection:
                return connection.execute("SELECT COUNT(*) FROM rag_products").fetchone()[0]
        with self.connect() as connection:
            return connection.execute(
                """
                SELECT COUNT(*) FROM rag_products
                WHERE product_name LIKE ? OR brand LIKE ? OR category LIKE ?
                  OR subcategory LIKE ? OR keywords LIKE ? OR cross_sell LIKE ?
                """,
                [f"%{search}%"] * 6,
            ).fetchone()[0]

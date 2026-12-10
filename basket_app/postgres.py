from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from basket_app.config import ROOT
from basket_app.database import BasketQueries
from basket_app.sources import normalized_fields

PUBLIC_ACCOUNT = "id, username, role, blocked, created_at"
PRODUCT_FIELDS = (
    "product_name", "brand", "variant", "category", "subcategory", "pack_sizes",
    "keywords", "cross_sell", "stock", "active",
)
PRODUCT_COLUMNS = "product_id, " + ", ".join(PRODUCT_FIELDS)
DATA_LOCK = 714001
CATALOG_LOCK = 714002
ACCOUNTS_LOCK = 714003


class MissingRecord(ValueError):
    pass


class Conflict(ValueError):
    pass


class AccountChanged(ValueError):
    pass


class BasketConnection:
    """Bind the shared basket queries' qmark placeholders with psycopg."""

    def __init__(self, connection):
        self.connection = connection

    def execute(self, query, params=None):
        return self.connection.execute(query.replace("?", "%s"), params)


class PostgresStore(BasketQueries):
    def __init__(self, url: str):
        options = conninfo_to_dict(url)
        if options.get("host", "") not in {"", "localhost", "127.0.0.1", "::1"}:
            options.setdefault("sslmode", "verify-full")
            if options["sslmode"] == "verify-full":
                certificate = os.getenv("PGSSLROOTCERT", "system")
                if certificate != "system":
                    certificate = str(ROOT.parent / Path(certificate).expanduser())
                options.setdefault("sslrootcert", certificate)
        options.setdefault("connect_timeout", "5")
        self.pool = ConnectionPool(
            psycopg.conninfo.make_conninfo(**options), open=False, min_size=1, max_size=5,
            timeout=8, kwargs={"row_factory": dict_row, "prepare_threshold": None},
        )

    def open(self):
        self.pool.open(wait=True, timeout=8)

    def close(self):
        self.pool.close()

    def migrate(self):
        with self.pool.connection() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(714000)")
            connection.execute("CREATE SCHEMA IF NOT EXISTS basketly")
            connection.execute("SET LOCAL search_path TO basketly, pg_catalog")
            connection.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY)")
            connection.execute("ALTER TABLE schema_migrations ENABLE ROW LEVEL SECURITY")
            applied = {row["name"] for row in connection.execute("SELECT name FROM schema_migrations")}
            for migration in sorted((ROOT / "migrations").glob("*.sql")):
                if migration.name not in applied:
                    connection.execute(migration.read_text(encoding="utf-8"))
                    connection.execute("INSERT INTO schema_migrations(name) VALUES (%s)", (migration.name,))

    @contextmanager
    def transaction(self):
        with self.pool.connection() as connection:
            connection.execute("SET LOCAL search_path TO basketly, pg_catalog")
            yield connection

    @contextmanager
    def connect(self):
        with self.transaction() as connection:
            yield BasketConnection(connection)

    @contextmanager
    def write_connection(self):
        with self.transaction() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(%s)", (DATA_LOCK,))
            yield BasketConnection(connection)

    def replace_baskets(self, records, *, source, skipped_rows=0, actor=None, initial=False):
        if not records:
            raise ValueError("The basket CSV has no valid rows.")
        with self.write_connection() as basket_connection:
            connection = basket_connection.connection
            if actor:
                self.assert_actor(connection, actor)
            if initial and not connection.execute(
                "INSERT INTO data_loads VALUES ('baskets') ON CONFLICT DO NOTHING RETURNING source"
            ).fetchone():
                return False
            if initial and connection.execute("SELECT 1 FROM baskets LIMIT 1").fetchone():
                return False
            connection.execute(
                "CREATE TEMP TABLE basket_import (member integer, day text, item text, "
                "quantity bigint, synthetic integer) ON COMMIT DROP"
            )
            with connection.cursor().copy("COPY basket_import FROM STDIN") as copy:
                for record in records:
                    copy.write_row((
                        record["member_number"], record["purchase_date"], record["item"],
                        record["quantity"], int(record["record_source"] == "synthetic"),
                    ))
            connection.execute("DELETE FROM baskets")
            connection.execute("DELETE FROM members")
            connection.execute("DELETE FROM items")
            connection.execute(
                "INSERT INTO members SELECT member, max(synthetic) FROM basket_import GROUP BY member"
            )
            connection.execute("INSERT INTO items(description) SELECT DISTINCT item FROM basket_import")
            connection.execute(
                "INSERT INTO baskets(member_number, purchase_date) SELECT DISTINCT member, day FROM basket_import"
            )
            written = connection.execute(
                """
                INSERT INTO basket_items (basket_id, item_id, quantity)
                SELECT b.basket_id, i.item_id, sum(s.quantity)
                FROM basket_import s JOIN baskets b ON b.member_number = s.member AND b.purchase_date = s.day
                JOIN items i ON i.description = s.item GROUP BY b.basket_id, i.item_id
                """
            ).rowcount
            self.record_resource_load(connection, "baskets", source, written, skipped_rows, actor)
            return True

    def import_catalog(self, rows, *, source, actor=None, initial=False):
        products = {}
        for row in rows:
            if None in row:
                continue
            fields = normalized_fields(row)
            name = (fields.get("product_name") or fields.get("product name (clean)")
                    or fields.get("product name") or fields.get("original product name"))
            if not name or any("\x00" in value for value in fields.values()):
                continue
            products[name.lower()] = (
                name, fields.get("brand (clean)") or fields.get("brand", ""),
                fields.get("variant", fields.get("variant/type", "")),
                fields.get("category", fields.get("primary category", fields.get("category (clean)", ""))),
                fields.get("subcategory", fields.get("sub-category", "")),
                fields.get("pack_sizes", fields.get("pack size options", "")),
                fields.get("keywords", " ".join(filter(None, (fields.get("tags"), fields.get("seo keywords"))))),
                fields.get("cross_sell", fields.get("cross-sell items", "")), Jsonb(fields),
            )
        if not products:
            raise ValueError("The catalog has no rows with a valid product name.")
        with self.transaction() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(%s)", (CATALOG_LOCK,))
            if actor:
                self.assert_actor(connection, actor)
            if initial and not connection.execute(
                "INSERT INTO data_loads VALUES ('catalog') ON CONFLICT DO NOTHING RETURNING source"
            ).fetchone():
                return None
            if initial and connection.execute("SELECT 1 FROM rag_products LIMIT 1").fetchone():
                return None
            # Match checkout's stock lock order before updating existing catalog rows.
            connection.execute(
                "SELECT product_id FROM rag_products WHERE lower(product_name) = ANY (%s) ORDER BY product_id FOR UPDATE",
                (sorted(products),),
            )
            with connection.cursor() as cursor:
                cursor.executemany(
                    """
                    INSERT INTO rag_products(product_name, brand, variant, category, subcategory,
                        pack_sizes, keywords, cross_sell, attributes_json)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (lower(product_name)) DO UPDATE SET
                        product_name = excluded.product_name, brand = excluded.brand, variant = excluded.variant,
                        category = excluded.category, subcategory = excluded.subcategory, pack_sizes = excluded.pack_sizes,
                        keywords = excluded.keywords, cross_sell = excluded.cross_sell, attributes_json = excluded.attributes_json
                    """, products.values(),
                )
            connection.execute(
                """
                INSERT INTO inventory_movements (product_id, kind, change, stock_after, actor_id)
                SELECT product_id, 'opening_balance', stock, stock, %s FROM rag_products p
                WHERE lower(p.product_name) = ANY (%s)
                ON CONFLICT (product_id) WHERE kind = 'opening_balance' DO NOTHING
                """, (actor["id"] if actor else None, sorted(products)),
            )
            skipped = len(rows) - len(products)
            self.record_resource_load(connection, "catalog", source, len(products), skipped, actor)
        return {"source_rows": len(rows), "imported_products": len(products), "skipped_rows": skipped}

    @staticmethod
    def record_resource_load(connection, resource, source, written, skipped, actor):
        connection.execute(
            "INSERT INTO resource_loads(resource, source, rows_written, skipped_rows, actor_id) VALUES (%s, %s, %s, %s, %s)",
            (resource, source, written, skipped, actor["id"] if actor else None),
        )

    def resource_loads(self, limit, offset):
        with self.transaction() as connection:
            return connection.execute(
                """
                SELECT r.id, r.resource, r.source, r.rows_written, r.skipped_rows, r.is_baseline,
                       r.created_at, a.username AS actor
                FROM resource_loads r LEFT JOIN accounts a ON a.id = r.actor_id
                ORDER BY r.id DESC LIMIT %s OFFSET %s
                """, (limit, offset),
            ).fetchall()

    @staticmethod
    def record_stock(connection, product_id, kind, change, stock_after, actor_id, order_id=None):
        connection.execute(
            """
            INSERT INTO inventory_movements(product_id, kind, change, stock_after, actor_id, order_id)
            VALUES (%s, %s, %s, %s, %s, %s)
            """, (product_id, kind, change, stock_after, actor_id, order_id),
        )

    def inventory_history(self, product_id, order_id, limit, offset):
        with self.transaction() as connection:
            return connection.execute(
                """
                SELECT m.id, m.product_id, p.product_name, m.kind, m.change, m.stock_after,
                       m.order_id, m.created_at, a.username AS actor
                FROM inventory_movements m JOIN rag_products p ON p.product_id = m.product_id
                LEFT JOIN accounts a ON a.id = m.actor_id
                WHERE (cast(%s AS integer) IS NULL OR m.product_id = %s)
                  AND (cast(%s AS uuid) IS NULL OR m.order_id = %s)
                ORDER BY m.id DESC LIMIT %s OFFSET %s
                """, (product_id, product_id, order_id, order_id, limit, offset),
            ).fetchall()

    def catalog(self, search="", *, limit=25, offset=0, include_inactive=False, all_rows=False):
        with self.transaction() as connection:
            query = """
                FROM rag_products WHERE (active OR %s)
                  AND strpos(lower(concat_ws(' ', product_name, brand, category, subcategory, keywords, cross_sell)), lower(%s)) > 0
            """
            params = (include_inactive, search.strip())
            if all_rows:
                return connection.execute(
                    f"SELECT {PRODUCT_COLUMNS} {query} ORDER BY product_name", params
                ).fetchall()
            total = connection.execute(f"SELECT count(*) AS total {query}", params).fetchone()["total"]
            products = connection.execute(
                f"SELECT {PRODUCT_COLUMNS} {query} ORDER BY product_name LIMIT %s OFFSET %s",
                (*params, limit, offset),
            ).fetchall()
            return {"products": products, "total": total}

    def save_product(self, actor, values, product_id=None):
        with self.transaction() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(%s)", (CATALOG_LOCK,))
            self.assert_actor(connection, actor)
            # The stock observed by the editor lets metadata changes coexist with checkout.
            expected_stock = values.pop("expected_stock", None)
            columns = [field for field in PRODUCT_FIELDS if field in values]
            try:
                if product_id is None:
                    placeholders = ", ".join(["%s"] * len(columns))
                    product = connection.execute(
                        f"INSERT INTO rag_products ({', '.join(columns)}) VALUES ({placeholders}) RETURNING {PRODUCT_COLUMNS}",
                        [values[field] for field in columns],
                    ).fetchone()
                    self.record_stock(connection, product["product_id"], "opening_balance", product["stock"], product["stock"], actor["id"])
                    return product
                current = connection.execute("SELECT stock FROM rag_products WHERE product_id = %s FOR UPDATE", (product_id,)).fetchone()
                if not current:
                    raise MissingRecord("Product not found.")
                if "stock" in values and current["stock"] != expected_stock:
                    raise Conflict("Stock changed while you were editing. Reload the product and try again.")
                assignments = ", ".join(f"{field} = %s" for field in columns)
                product = connection.execute(
                    f"UPDATE rag_products SET {assignments} WHERE product_id = %s RETURNING {PRODUCT_COLUMNS}",
                    [*(values[field] for field in columns), product_id],
                ).fetchone()
                change = product["stock"] - current["stock"]
                if change:
                    self.record_stock(connection, product_id, "stock_adjustment", change, product["stock"], actor["id"])
                return product
            except UniqueViolation:
                raise Conflict("A product with that name already exists.") from None

    def account(self, *, account_id=None, username=None):
        column, value = ("id", account_id) if account_id is not None else ("username", username)
        with self.transaction() as connection:
            return connection.execute(f"SELECT * FROM accounts WHERE {column} = %s", (value,)).fetchone()

    @staticmethod
    def assert_actor(connection, actor, *, lock="SHARE"):
        account = connection.execute(
            f"SELECT role, blocked, session_version FROM accounts WHERE id = %s FOR {lock}",
            (actor["id"],),
        ).fetchone()
        if (not account or account["blocked"] or account["role"] != actor["role"]
                or account["session_version"] != actor["session_version"]):
            raise AccountChanged("Your session has ended. Sign in again.")

    def list_accounts(self, search, limit, offset):
        with self.transaction() as connection:
            return connection.execute(
                f"SELECT {PUBLIC_ACCOUNT} FROM accounts WHERE strpos(username, %s) > 0 "
                "ORDER BY username LIMIT %s OFFSET %s", (search.strip().lower(), limit, offset),
            ).fetchall()

    @staticmethod
    def audit(connection, action, actor=None, target=None, detail=""):
        connection.execute(
            "INSERT INTO audit_events(actor_id, target_id, action, detail) VALUES (%s, %s, %s, %s)",
            (actor, target, action, detail),
        )

    def list_audit(self, limit, offset):
        with self.transaction() as connection:
            return connection.execute(
                """
                SELECT e.id, e.created_at, e.action, e.detail, a.username AS actor, t.username AS target
                FROM audit_events e LEFT JOIN accounts a ON a.id = e.actor_id
                LEFT JOIN accounts t ON t.id = e.target_id
                ORDER BY e.id DESC LIMIT %s OFFSET %s
                """, (limit, offset),
            ).fetchall()

    def create_account(self, username, password_hash, role="customer", actor=None):
        with self.transaction() as connection:
            if actor:
                self.assert_actor(connection, actor)
            try:
                user = connection.execute(
                    f"INSERT INTO accounts(id, username, password_hash, role) VALUES (%s, %s, %s, %s) RETURNING {PUBLIC_ACCOUNT}",
                    (uuid4(), username, password_hash, role),
                ).fetchone()
            except UniqueViolation:
                raise Conflict("That username is already in use.") from None
            if actor:
                self.audit(connection, "account_created", actor["id"], user["id"], role)
            return user

    def bootstrap_admin(self, username, password_hash=None):
        with self.transaction() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(%s)", (ACCOUNTS_LOCK,))
            user = connection.execute("SELECT * FROM accounts WHERE username = %s FOR UPDATE", (username,)).fetchone()
            if not user:
                if password_hash is None:
                    raise MissingRecord("Account not found. Provide a password to create it.")
                user = connection.execute(
                    "INSERT INTO accounts(id, username, password_hash, role) VALUES (%s, %s, %s, 'admin') RETURNING id",
                    (uuid4(), username, password_hash),
                ).fetchone()
            elif user["blocked"]:
                raise Conflict("Unblock the account before granting admin access.")
            elif user["role"] == "admin":
                return
            else:
                connection.execute("UPDATE accounts SET role = 'admin', session_version = session_version + 1 WHERE id = %s", (user["id"],))
            self.audit(connection, "admin_bootstrapped", target=user["id"])

    def modify_account(self, actor, account_id, *, role, blocked, reason):
        with self.transaction() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(%s)", (ACCOUNTS_LOCK,))
            self.assert_actor(connection, actor)
            if account_id == actor["id"]:
                raise Conflict("You cannot change your own account access.")
            target = connection.execute("SELECT role, blocked FROM accounts WHERE id = %s FOR UPDATE", (account_id,)).fetchone()
            if not target:
                raise MissingRecord("Account not found.")
            new_role = target["role"] if role is None else role
            new_blocked = target["blocked"] if blocked is None else blocked
            if (new_role == "admin" or target["role"] == "admin") and new_blocked:
                raise Conflict("Unblock a user before granting admin access. Demote an admin before blocking their account.")
            if (new_role, new_blocked) != (target["role"], target["blocked"]):
                connection.execute(
                    "UPDATE accounts SET role = %s, blocked = %s, session_version = session_version + 1 WHERE id = %s",
                    (new_role, new_blocked, account_id),
                )
                changed = f"Role {target['role']} → {new_role}. Blocked {target['blocked']} → {new_blocked}. {reason}"
                self.audit(connection, "access_changed", actor["id"], account_id, changed)
            return connection.execute(f"SELECT {PUBLIC_ACCOUNT} FROM accounts WHERE id = %s", (account_id,)).fetchone()

    def change_password(self, actor, new_hash):
        with self.transaction() as connection:
            self.assert_actor(connection, actor, lock="UPDATE")
            connection.execute(
                "UPDATE accounts SET password_hash = %s, session_version = session_version + 1 WHERE id = %s",
                (new_hash, actor["id"]),
            )

    def checkout(self, customer, request_id: UUID, lines):
        requested = {line.product_id: line.quantity for line in lines}
        with self.transaction() as connection:
            self.assert_actor(connection, customer)
            order = connection.execute(
                """
                INSERT INTO orders(id, customer_id, request_id) VALUES (%s, %s, %s)
                ON CONFLICT (customer_id, request_id) DO NOTHING RETURNING id, created_at, status, status_updated_at
                """, (uuid4(), customer["id"], request_id),
            ).fetchone()
            if not order:
                prior = self.orders(customer_id=customer["id"], request_id=request_id, connection=connection)[0]
                if {line["product_id"]: line["quantity"] for line in prior["items"]} != requested:
                    raise Conflict("That checkout request was already used for different items.")
                return prior
            items = []
            # Acquire stock locks in product-ID order for every checkout.
            for product_id, quantity in sorted(requested.items()):
                line = connection.execute(
                    """
                    UPDATE rag_products SET stock = stock - %s
                    WHERE product_id = %s AND active AND stock >= %s
                    RETURNING product_name, stock
                    """, (quantity, product_id, quantity),
                ).fetchone()
                if not line:
                    product = connection.execute(
                        "SELECT product_name FROM rag_products WHERE product_id = %s", (product_id,)
                    ).fetchone()
                    name = product["product_name"] if product else "This product"
                    raise Conflict(f"{name} is unavailable in the requested quantity.")
                connection.execute(
                    "INSERT INTO order_items(order_id, product_id, product_name, quantity) VALUES (%s, %s, %s, %s)",
                    (order["id"], product_id, line["product_name"], quantity),
                )
                self.record_stock(connection, product_id, "order_placed", -quantity, line["stock"], customer["id"], order["id"])
                items.append({"product_id": product_id, "product_name": line["product_name"], "quantity": quantity})
            return order | {"items": items}

    def update_order_status(self, actor, order_id, status):
        with self.transaction() as connection:
            self.assert_actor(connection, actor)
            order = connection.execute(
                "SELECT id, status, status_updated_at FROM orders WHERE id = %s FOR UPDATE", (order_id,)
            ).fetchone()
            if not order:
                raise MissingRecord("Order not found.")
            if order["status"] == status:
                return order
            if order["status"] != "placed":
                raise Conflict("Only placed orders can be fulfilled or cancelled.")
            if status == "cancelled":
                lines = connection.execute(
                    "SELECT product_id, quantity FROM order_items WHERE order_id = %s ORDER BY product_id", (order_id,)
                ).fetchall()
                for line in lines:
                    product_id, quantity = line["product_id"], line["quantity"]
                    stock = connection.execute(
                        """
                        UPDATE rag_products SET stock = stock + %s
                        WHERE product_id = %s AND stock <= 2147483647 - %s RETURNING stock
                        """, (quantity, product_id, quantity),
                    ).fetchone()
                    if not stock:
                        raise Conflict("Returning stock would exceed the inventory limit for an item.")
                    self.record_stock(connection, product_id, "order_cancelled", quantity, stock["stock"], actor["id"], order_id)
            return connection.execute(
                """
                UPDATE orders SET status = %s, status_updated_at = now(), status_updated_by = %s
                WHERE id = %s RETURNING id, status, status_updated_at
                """, (status, actor["id"], order_id),
            ).fetchone()

    def orders(self, *, customer_id=None, username="", request_id=None, status=None, limit=25, offset=0, connection=None):
        if connection is None:
            with self.transaction() as session:
                return self.orders(customer_id=customer_id, username=username, request_id=request_id,
                                   status=status, limit=limit, offset=offset, connection=session)
        filters = []
        params: list[Any] = []
        if customer_id is not None:
            filters.append("o.customer_id = %s")
            params.append(customer_id)
        if username:
            filters.append("strpos(a.username, %s) > 0")
            params.append(username.strip().lower())
        if request_id is not None:
            filters.append("o.request_id = %s")
            params.append(request_id)
        if status:
            filters.append("o.status = %s")
            params.append(status)
        account_columns = ", username" if customer_id is None else ""
        where = "WHERE " + " AND ".join(filters) if filters else ""
        return connection.execute(
            f"""
            SELECT id, created_at, status, status_updated_at{account_columns},
                (SELECT jsonb_agg(jsonb_build_object('product_id', li.product_id,
                    'product_name', li.product_name, 'quantity', li.quantity) ORDER BY li.product_id)
                 FROM order_items li WHERE li.order_id = result.id) AS items
            FROM (
                SELECT o.id, o.created_at, o.status, o.status_updated_at{', a.username' if account_columns else ''}
                FROM orders o JOIN accounts a ON a.id = o.customer_id
                {where} ORDER BY o.created_at DESC, o.id DESC LIMIT %s OFFSET %s
            ) AS result ORDER BY created_at DESC, id DESC
            """, (*params, limit, offset),
        ).fetchall()

    def popularity(self, limit=10):
        with self.transaction() as connection:
            return connection.execute(
                """
                SELECT p.product_name AS item, sum(li.quantity) AS units,
                    count(*) AS orders, p.stock, p.active
                FROM order_items li JOIN rag_products p USING (product_id) JOIN orders o ON o.id = li.order_id
                WHERE o.status <> 'cancelled' GROUP BY p.product_id ORDER BY units DESC, item LIMIT %s
                """, (limit,),
            ).fetchall()

    def order_summary(self):
        with self.transaction() as connection:
            totals = connection.execute(
                """
                SELECT count(*) AS orders, count(*) FILTER (WHERE status = 'placed') AS placed,
                    count(*) FILTER (WHERE status = 'fulfilled') AS fulfilled,
                    count(*) FILTER (WHERE status = 'cancelled') AS cancelled,
                    count(DISTINCT customer_id) FILTER (WHERE status <> 'cancelled') AS customers,
                    coalesce((SELECT sum(li.quantity) FROM order_items li JOIN orders o ON o.id = li.order_id
                              WHERE o.status <> 'cancelled'), 0) AS units
                FROM orders
                """
            ).fetchone()
            daily = connection.execute(
                """
                SELECT (created_at AT TIME ZONE 'UTC')::date AS day, count(*) AS orders
                FROM orders GROUP BY day ORDER BY day DESC LIMIT 30
                """
            ).fetchall()
        return totals | {"daily_activity": daily[::-1], "top_items": self.popularity()}

    def basket_popularity(self, terms=(), limit=10):
        with self.transaction() as connection:
            patterns = [f"%{term}%" for term in terms] or ["%"]
            return connection.execute(
                """
                SELECT i.description AS item, sum(bi.quantity) AS units, count(*) AS baskets
                FROM basket_items bi JOIN items i USING (item_id)
                WHERE i.description LIKE ANY (%s)
                GROUP BY i.item_id ORDER BY units DESC, item LIMIT %s
                """, (patterns, limit),
            ).fetchall()

    def item_names(self):
        with self.transaction() as connection:
            return [row["description"] for row in connection.execute("SELECT description FROM items ORDER BY description")]

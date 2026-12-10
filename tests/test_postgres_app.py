import io
import os
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient

from basket_app.config import Settings
from basket_app.main import create_app
from basket_app.security import COOKIE, HASHER


PASSWORD = "basketly-integration-password"
TEST_DATABASE_URL = os.getenv("SUPABASE_TEST_DB_URL")


@unittest.skipUnless(TEST_DATABASE_URL, "Set SUPABASE_TEST_DB_URL to an empty, disposable PostgreSQL database")
class PostgresAppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Refuse to start if the target already has application data.
        with psycopg.connect(TEST_DATABASE_URL) as db:
            if db.execute("SELECT to_regnamespace('basketly')").fetchone()[0] is not None:
                raise RuntimeError("Integration tests need an empty database without a basketly schema.")
        cls.addClassCleanup(cls.drop_test_schema)
        cls.app = create_app(Settings(TEST_DATABASE_URL, "t" * 64,
                                      google_sheet_url="https://docs.google.com/spreadsheets/d/catalog-test/edit#gid=17"))
        cls.server = TestClient(cls.app)
        cls.server.__enter__()
        cls.addClassCleanup(cls.server.__exit__, None, None, None)
        cls.app.state.store.bootstrap_admin("testadmin", HASHER.hash(PASSWORD))

    @classmethod
    def drop_test_schema(cls):
        with psycopg.connect(TEST_DATABASE_URL) as db:
            db.execute("DROP SCHEMA IF EXISTS basketly CASCADE")

    def setUp(self):
        self.admin = self.login("testadmin")

    def login(self, username):
        client = TestClient(self.app)
        self.addCleanup(client.close)
        result = client.post("/api/auth/login", json={"username": username, "password": PASSWORD})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertIn("HttpOnly", result.headers["set-cookie"])
        return client

    def account(self, username, role):
        result = self.admin.post("/api/admin/accounts", json={"username": username, "password": PASSWORD, "role": role})
        self.assertEqual(result.status_code, 201, result.text)
        return result.json()

    def product(self, name, stock, **fields):
        result = self.admin.post("/api/admin/catalog", json={"product_name": name, "stock": stock, **fields})
        self.assertEqual(result.status_code, 201, result.text)
        return result.json()["product_id"]

    def change_access(self, account, **values):
        result = self.admin.patch(f"/api/admin/accounts/{account['id']}", json={"reason": "Integration test", **values})
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def test_signup_privilege_escalation_and_cross_origin_write_denied(self):
        self.assertEqual(TestClient(self.app).get("/api/records").status_code, 401)
        signup = {"username": "PublicCustomer", "password": PASSWORD}
        invalid = self.admin.post("/api/auth/register", json={**signup, "role": "admin"})
        self.assertEqual(invalid.status_code, 422)
        self.assertNotIn(PASSWORD, invalid.text)
        public = self.admin.post("/api/auth/register", json=signup)
        self.assertEqual(public.status_code, 201)
        self.assertEqual(public.json()["role"], "customer")
        self.assertEqual(public.json()["username"], "publiccustomer")
        customer = self.login("publiccustomer")
        for path in ("/api/orders", "/api/summary", "/api/admin/accounts", "/api/export.csv", "/api/admin/audit"):
            self.assertEqual(customer.get(path).status_code, 403, path)
        self.assertEqual(self.admin.post("/api/import", headers={"Origin": "https://elsewhere.invalid"}).status_code, 403)
        response = customer.post("/api/auth/logout")
        self.assertEqual(response.status_code, 204)
        self.assertEqual(customer.get("/api/auth/me").status_code, 401)

    def test_admin_promotion_blocking_and_password_changes_revoke_sessions(self):
        analyst = self.account("accessanalyst", "analyst")
        old = self.login("accessanalyst")
        self.assertEqual(old.get("/api/summary").status_code, 200)
        self.assertEqual(old.get("/api/admin/accounts").status_code, 403)
        self.assertEqual(old.post("/api/records", json={}).status_code, 403)
        self.change_access(analyst, role="admin")
        self.assertEqual(old.get("/api/auth/me").status_code, 401)
        promoted = self.login("accessanalyst")
        self.assertEqual(promoted.get("/api/admin/accounts").status_code, 200)
        self.assertEqual(promoted.patch(f"/api/admin/accounts/{analyst['id']}", json={"role": "customer", "reason": "Test"}).status_code, 409)
        self.change_access(analyst, role="analyst")
        self.assertEqual(promoted.get("/api/auth/me").status_code, 401)
        demoted = self.login("accessanalyst")
        self.change_access(analyst, blocked=True)
        self.assertEqual(demoted.get("/api/auth/me").status_code, 401)
        self.assertEqual(demoted.post("/api/auth/login", json={"username": "accessanalyst", "password": PASSWORD}).status_code, 401)
        self.change_access(analyst, blocked=False)
        first = self.login("accessanalyst")
        another = self.login("accessanalyst")
        self.assertEqual(first.post("/api/auth/password", json={"current_password": PASSWORD, "new_password": PASSWORD + "-changed"}).status_code, 204)
        self.assertEqual(another.get("/api/auth/me").status_code, 401)
        events = self.admin.get("/api/admin/audit").json()["events"]
        self.assertTrue(any(row["action"] == "access_changed" and row["target"] == "accessanalyst" for row in events))

    def test_idempotent_checkout_history_and_atomic_stock(self):
        self.account("orderalice", "customer")
        self.account("orderbob", "customer")
        self.account("orderanalyst", "analyst")
        alice, bob, analyst = [self.login(name) for name in ("orderalice", "orderbob", "orderanalyst")]
        milk = self.product("Order test milk", 4)
        bread = self.product("Order test bread", 0)
        first = {"product_id": milk, "quantity": 2}
        second = {"product_id": bread, "quantity": 1}
        key = str(uuid4())
        self.assertEqual(alice.post("/api/orders", json={"request_id": key, "items": [first, second]}).status_code, 409)
        self.assertEqual(alice.get("/api/orders/me").json()["orders"], [])
        self.assertEqual(alice.get("/api/catalog?search=Order+test+milk").json()["products"][0]["stock"], 4)
        payload = {"request_id": key, "items": [first]}
        order = alice.post("/api/orders", json=payload)
        self.assertEqual(order.status_code, 201, order.text)
        retry = alice.post("/api/orders", json=payload)
        self.assertEqual(retry.json()["id"], order.json()["id"])
        reuse = alice.post("/api/orders", json={**payload, "items": [{**first, "quantity": 1}]})
        self.assertEqual(reuse.status_code, 409)
        self.assertEqual(alice.get("/api/catalog?search=Order+test+milk").json()["products"][0]["stock"], 2)
        self.assertEqual(bob.get("/api/orders/me").json()["orders"], [])
        self.assertEqual(bob.get("/api/orders?username=orderalice").status_code, 403)
        self.assertEqual(analyst.get("/api/orders?username=orderalice").json()["orders"][0]["username"], "orderalice")
        self.assertEqual(analyst.post("/api/orders", json=payload).status_code, 403)
        live = alice.post("/api/ask", json={"question": "What are the most ordered products?"}).json()
        self.assertIn("Order test milk", live["answer"])
        self.assertEqual(live["sources"][0]["source"], "Live customer orders")

    def test_simultaneous_checkouts_do_not_oversell(self):
        self.account("parallelone", "customer")
        self.account("paralleltwo", "customer")
        product = self.product("Limited checkout product", 1)
        clients = [self.login(name) for name in ("parallelone", "paralleltwo")]
        def purchase(client):
            return client.post("/api/orders", json={"request_id": str(uuid4()), "items": [{"product_id": product, "quantity": 1}]}).status_code
        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertEqual(sorted(workers.map(purchase, clients)), [201, 409])

    def test_catalog_edits_and_csv_import_preserve_stock_and_ground_assistant(self):
        self.account("catalogcustomer", "customer")
        customer = self.login("catalogcustomer")
        product = self.product("Bramley apples", 7, brand="Original Orchard")
        stale = self.admin.patch(f"/api/admin/catalog/{product}", json={"stock": 10, "expected_stock": 4})
        self.assertEqual(stale.status_code, 409)
        imported = self.admin.put("/api/admin/catalog/import", headers={"Content-Type": "text/csv"},
                                  content="Product Name (Clean),Brand,Cross-Sell Items\nBramley apples,New Orchard,Vanilla custard\n")
        self.assertEqual(imported.status_code, 200, imported.text)
        row = customer.get("/api/catalog?search=New+Orchard").json()["products"][0]
        self.assertEqual((row["product_id"], row["stock"], row["cross_sell"]), (product, 7, "Vanilla custard"))
        availability = customer.post("/api/ask", json={"question": "Are Bramley apples available?"}).json()
        self.assertIn("7 in stock", availability["answer"])
        pairing = customer.post("/api/ask", json={"question": "What goes with Bramley apples?"}).json()
        self.assertIn("Vanilla custard", pairing["answer"])
        self.assertEqual(self.admin.patch(f"/api/admin/catalog/{product}", json={"active": False}).status_code, 200)
        self.assertEqual(customer.get("/api/catalog?search=Bramley+apples").json()["products"], [])
        self.assertNotIn("7 in stock", customer.post("/api/ask", json={"question": "Are Bramley apples in stock?"}).json()["answer"])

    def test_filtered_basket_analytics_export_roundtrip_and_excel(self):
        self.account("basketanalyst", "analyst")
        analyst = self.login("basketanalyst")
        headers = {"Content-Type": "text/csv"}
        file = "Member_number,Date,itemDescription,record_source\n50,01-06-2025,milk,synthetic\n50,01-06-2025,MILK,synthetic\n50,01-06-2025,bread,synthetic\n"
        imported = self.admin.put("/api/admin/baskets/import", headers=headers, content=file)
        self.assertEqual(imported.status_code, 200, imported.text)
        summary = analyst.get("/api/summary")
        self.assertEqual(summary.status_code, 200, summary.text)
        self.assertEqual(summary.json()["total_purchases"], 3)
        record = analyst.get("/api/records?member_number=50&item=MILK&year=2025&month=6").json()["records"][0]
        self.assertEqual((record["quantity"], record["is_synthetic"]), (2, 1))
        self.assertEqual(analyst.get("/api/related?item=milk").json()["recommendations"][0]["item"], "bread")
        exported = analyst.get("/api/export.csv")
        self.assertIn("synthetic", exported.text)
        rejected = self.admin.put("/api/admin/baskets/import", headers=headers, content="Member_number,Date,itemDescription\n50,bad,milk\n")
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(analyst.get("/api/summary").json()["total_purchases"], 3)
        self.assertEqual(self.admin.put("/api/admin/baskets/import", headers=headers, content=exported.content).status_code, 200)
        self.assertEqual(analyst.get("/api/summary").json()["total_purchases"], 3)
        self.assertEqual(analyst.get("/api/export.xlsx").status_code, 403)
        excel = self.admin.get("/api/export.xlsx")
        self.assertEqual(excel.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(excel.content)) as workbook:
            self.assertIn(b"RAG Product Catalog", workbook.read("xl/workbook.xml"))

    def test_order_status_tracks_inventory_and_cancellation_is_idempotent(self):
        self.account("trackedcustomer", "customer")
        self.account("trackedanalyst", "analyst")
        customer, analyst = [self.login(name) for name in ("trackedcustomer", "trackedanalyst")]
        product = self.product("Tracked pears", 6)
        adjusted = self.admin.patch(f"/api/admin/catalog/{product}", json={"stock": 9, "expected_stock": 6})
        self.assertEqual(adjusted.status_code, 200, adjusted.text)
        payload = {"request_id": str(uuid4()), "items": [{"product_id": product, "quantity": 2}]}
        purchase = customer.post("/api/orders", json=payload)
        self.assertEqual(purchase.status_code, 201, purchase.text)
        self.assertEqual(purchase.json()["status"], "placed")
        order = purchase.json()["id"]
        endpoint = f"/api/admin/orders/{order}"
        self.assertEqual(analyst.patch(endpoint, json={"status": "cancelled"}).status_code, 403)
        self.assertEqual(customer.get("/api/admin/resources/inventory").status_code, 403)
        for _ in range(2):
            cancelled = self.admin.patch(endpoint, json={"status": "cancelled"})
            self.assertEqual(cancelled.status_code, 200, cancelled.text)
            self.assertTrue(cancelled.json()["status_updated_at"])
        self.assertEqual(customer.post("/api/orders", json=payload).json()["status"], "cancelled")
        self.assertEqual(customer.get("/api/orders/me?status=placed").json()["orders"], [])
        self.assertEqual(analyst.get("/api/orders?status=cancelled").json()["orders"][0]["id"], order)
        history = self.admin.get(f"/api/admin/resources/inventory?product_id={product}").json()["movements"]
        self.assertEqual([(row["kind"], row["change"], row["stock_after"]) for row in history], [
            ("order_cancelled", 2, 9), ("order_placed", -2, 7), ("stock_adjustment", 3, 9), ("opening_balance", 6, 6),
        ])
        self.assertEqual([row["order_id"] for row in history[:2]], [order, order])
        self.assertEqual(history[0]["actor"], "testadmin")
        self.assertEqual(history[1]["actor"], "trackedcustomer")
        self.assertNotIn("Tracked pears", [row["item"] for row in analyst.get("/api/orders/summary").json()["top_items"]])
        self.assertEqual(self.admin.patch(endpoint, json={"status": "fulfilled"}).status_code, 409)
        placed = customer.post("/api/orders", json=payload | {"request_id": str(uuid4())}).json()
        next_order = f"/api/admin/orders/{placed['id']}"
        self.assertEqual(self.admin.patch(next_order, json={"status": "fulfilled"}).json()["status"], "fulfilled")
        self.assertEqual(self.admin.patch(next_order, json={"status": "cancelled"}).status_code, 409)

    def test_resource_loads_record_actor_source_and_successful_rows(self):
        headers = {"Content-Type": "text/csv", "X-Source-Name": "folder%2Fcatalog%20example.csv"}
        catalog = 'Product Name (Clean),Brand\nTracked banana,Orchard\n"",Invalid\n'
        result = self.admin.put("/api/admin/catalog/import", headers=headers, content=catalog)
        self.assertEqual(result.status_code, 200, result.text)
        before = self.admin.get("/api/admin/resources/imports").json()["loads"][0]
        self.assertEqual((before["actor"], before["resource"], before["source"], before["rows_written"], before["skipped_rows"]),
                         ("testadmin", "catalog", "catalog example.csv", 1, 1))
        failed = self.admin.put("/api/admin/baskets/import", headers=headers, content="Member_number,Date,itemDescription\n42,bad,fruit\n")
        self.assertEqual(failed.status_code, 400)
        self.assertEqual(self.admin.get("/api/admin/resources/imports").json()["loads"][0]["id"], before["id"])
        product = self.admin.get("/api/catalog?search=Tracked+banana").json()["products"][0]
        movements = self.admin.get(f"/api/admin/resources/inventory?product_id={product['product_id']}").json()["movements"]
        self.assertEqual([(row["kind"], row["stock_after"]) for row in movements], [("opening_balance", 0)])
        self.app.state.store.migrate()
        self.assertEqual(self.admin.get("/api/admin/resources/imports").json()["loads"][0]["id"], before["id"])
        self.assertEqual(self.admin.get(f"/api/admin/resources/inventory?product_id={product['product_id']}").json()["movements"], movements)

    def test_google_sheet_admin_sync_preserves_stock_and_records_source(self):
        product = self.product("Sheet test milk", 8)
        rows = [{"Product Name (Clean)": "Sheet test milk", "Brand (Clean)": "Sheet Orchard"}]
        with patch("basket_app.main.read_google_catalog", return_value=rows) as fetch:
            self.assertEqual(TestClient(self.app).post("/api/admin/catalog/google-sheet").status_code, 401)
            fetch.assert_not_called()
            response = self.admin.post("/api/admin/catalog/google-sheet")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["imported_products"], 1)
        fetch.assert_called_once_with(self.app.state.settings.google_sheet_url)
        row = self.admin.get("/api/catalog?search=Sheet+test+milk").json()["products"][0]
        self.assertEqual((row["product_id"], row["stock"], row["brand"]), (product, 8, "Sheet Orchard"))
        load = self.admin.get("/api/admin/resources/imports").json()["loads"][0]
        self.assertEqual((load["source"], load["actor"]), ("Google Sheets catalog", "testadmin"))

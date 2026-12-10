import csv
import tempfile
import unittest
from pathlib import Path

from basket_app.database import BasketDatabase
from basket_app.excel_export import create_workbook
from basket_app.sources import read_tabular_source


class BasketDatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        root = Path(self.temporary_directory.name)
        self.database = BasketDatabase(root / "test.sqlite3")
        self.csv_path = root / "baskets.csv"
        with self.csv_path.open("w", newline="", encoding="utf-8") as file:
            writer = csv.writer(file)
            writer.writerow(["Member_number", "Date", "itemDescription"])
            writer.writerows(
                [
                    [1808, "21-07-2015", "  Whole   Milk "],
                    [1808, "21-07-2015", "whole milk"],
                    [1808, "21-07-2015", "tropical fruit"],
                    [2552, "05-01-2015", "whole milk"],
                    [2552, "bad-date", "rolls/buns"],
                ]
            )
        self.report = self.database.import_csv(self.csv_path)

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_import_cleans_rows_and_preserves_repeat_purchases_as_quantity(self) -> None:
        self.assertEqual(self.report["source_rows"], 5)
        self.assertEqual(self.report["rejected_rows"], 1)
        self.assertEqual(self.report["duplicate_rows_aggregated"], 1)
        records = self.database.list_records({"member_number": "1808"})
        milk = next(record for record in records if record["item"] == "whole milk")
        self.assertEqual(milk["purchase_date"], "2015-07-21")
        self.assertEqual(milk["quantity"], 2)

    def test_csv_header_validation(self) -> None:
        invalid = Path(self.temporary_directory.name) / "invalid.csv"
        invalid.write_text("member,item\n1,milk\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "missing required columns"):
            self.database.import_csv(invalid)

    def test_date_item_and_member_filters_and_csv_export(self) -> None:
        results = self.database.list_records(
            {
                "member_number": "1808",
                "item": "fruit",
                "date_from": "2015-07-01",
                "date_to": "2015-07-31",
                "month": "7",
                "year": "2015",
                "min_basket_size": "2",
            }
        )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["item"], "tropical fruit")
        exported = self.database.export_csv({"item": "tropical"})
        self.assertIn("tropical fruit", exported)
        self.assertNotIn("rolls/buns", exported)
        with self.assertRaisesRegex(ValueError, "cannot exceed"):
            self.database.list_records({"min_basket_size": "4", "max_basket_size": "2"})

    def test_create_update_and_delete_records(self) -> None:
        self.database.create_record(42, "2015-03-11", "  WHITE   BREAD ", 2)
        created = self.database.list_records({"member_number": "42"})
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["item"], "white bread")
        self.database.update_record(
            created[0]["basket_id"],
            created[0]["item_id"],
            {"item": "rye bread", "quantity": 3},
        )
        updated = self.database.list_records({"member_number": "42"})
        self.assertEqual(updated[0]["item"], "rye bread")
        self.assertEqual(updated[0]["quantity"], 3)
        self.database.delete_record(updated[0]["basket_id"], updated[0]["item_id"])
        self.assertEqual(self.database.list_records({"member_number": "42"}), [])

    def test_item_graph_returns_co_basket_products(self) -> None:
        self.database.create_record(42, "2015-03-11", "tropical fruit")
        self.database.create_record(42, "2015-03-11", "zucchini")
        related = self.database.related_items("whole milk")
        self.assertEqual(related[0], {"item": "tropical fruit", "basket_count": 1})
        self.assertNotIn("zucchini", [item["item"] for item in related])
        self.assertEqual(self.database.related_items("missing product"), [])

    def test_summary_reports_distinct_baskets_members_items_and_purchase_quantity(self) -> None:
        summary = self.database.summary()
        self.assertEqual(summary["baskets"], 2)
        self.assertEqual(summary["members"], 2)
        self.assertEqual(summary["items"], 2)
        self.assertEqual(summary["total_purchases"], 4)

    def test_synthetic_source_label_is_preserved_in_database(self) -> None:
        synthetic = Path(self.temporary_directory.name) / "synthetic.csv"
        synthetic.write_text(
            "Member_number,Date,itemDescription,record_source\n"
            "5001,01-03-2015,whole milk,synthetic\n",
            encoding="utf-8",
        )
        self.database.import_csv(synthetic, replace=False)
        record = self.database.list_records({"member_number": "5001"})[0]
        self.assertEqual(record["is_synthetic"], 1)
        self.assertEqual(self.database.summary()["synthetic_members"], 1)
        self.assertIn("synthetic", self.database.export_csv({"member_number": "5001"}))

    def test_rag_catalog_is_imported_and_searchable(self) -> None:
        catalog = Path(self.temporary_directory.name) / "catalog.csv"
        catalog.write_text(
            "Product Name (Clean),Brand,Primary Category,Pack Size Options,Cross-Sell Items\n"
            "Chapati Atta,Aashirvaad,Flours,1kg; 5kg,Cooking Oil\n",
            encoding="utf-8",
        )
        report = self.database.import_rag_catalog(catalog)
        self.assertEqual(report["imported_products"], 1)
        product = self.database.search_rag_products("Chapati Atta")[0]
        self.assertEqual(product["brand"], "Aashirvaad")
        self.assertEqual(product["pack_sizes"], "1kg; 5kg")
        self.assertEqual(product["cross_sell"], "Cooking Oil")

    def test_excel_workbook_can_be_read_back_from_xlsx(self) -> None:
        content = create_workbook(
            [
                {
                    "basket_id": 1,
                    "member_number": 5001,
                    "purchase_date": "2015-03-01",
                    "item": "whole milk",
                    "quantity": 2,
                    "record_source": "synthetic",
                }
            ],
            [{"product_name": "Chapati Atta", "brand": "Aashirvaad"}],
        )
        workbook = Path(self.temporary_directory.name) / "combined.xlsx"
        workbook.write_bytes(content)
        self.assertEqual(
            read_tabular_source(workbook)[0]["record_source"],
            "synthetic",
        )
        import zipfile

        with zipfile.ZipFile(workbook) as archive:
            workbook_xml = archive.read("xl/workbook.xml").decode("utf-8")
            catalog_sheet = archive.read("xl/worksheets/sheet2.xml").decode("utf-8")
        self.assertIn("RAG Product Catalog", workbook_xml)
        self.assertIn("Chapati Atta", catalog_sheet)


if __name__ == "__main__":
    unittest.main()

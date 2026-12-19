import sqlite3
import unittest
from unittest.mock import patch

from basket_app.sources import google_sheet_csv_url
from RAG.rag_search_agent import FileCatalog, MAX_TURNS, SearchAgent


class SearchAgentTests(unittest.TestCase):
    def setUp(self):
        db = sqlite3.connect("")
        self.addCleanup(db.close)
        rows = [
            {"Product Name (Clean)": "Chapati Atta", "Brand": "Orchard", "Pack Size Options": "1kg, 5kg, 10kg"},
            {"Product Name (Clean)": "Chapati Atta", "Brand": "Orchard", "Pack Size Options": "1kg, 5kg, 10kg"},
            {"Product Name (Clean)": "Wholemeal Atta", "Brand": "Meadow", "Pack Size Options": "500g"},
            {"Product Name (Clean)": "Chilli Powder", "Brand": "Spice House", "Pack Size Options": "100g"},
        ]
        self.catalog = FileCatalog(db, iter(rows), "test catalog")
        self.agent = SearchAgent(self.catalog)

    def test_pack_sizes_deduplication_and_no_web_on_catalog_match(self):
        with patch.object(self.agent, "search_web") as web:
            answer = self.agent.answer("What brands carry 10 kg atta?")
        self.assertEqual(answer.count("Chapati Atta"), 1)
        self.assertIn("Orchard", answer)
        self.assertNotIn("Meadow", answer)
        web.assert_not_called()
        self.assertIn("don’t list the requested pack size", self.agent.answer("Do they have a 20 kg pack?"))

    def test_follow_up_retains_subject_and_new_query_starts_new_context(self):
        self.agent.answer("Show me chapati atta")
        with patch.object(self.agent, "generate", return_value="") as generate:
            self.assertIn("Orchard", self.agent.answer("What about 5 kg?"))
            self.assertTrue(generate.call_args.args[2])
            self.assertIn("Spice House", self.agent.answer("Tell me about chilli powder"))
            self.assertEqual(generate.call_args.args[2], ())
            self.assertIn("don’t list a price", self.agent.answer("How much does it cost?"))
            self.assertEqual([turn[0] for turn in generate.call_args.args[2]], ["Tell me about chilli powder"])
        self.agent.reset()
        self.assertEqual(list(self.agent.turns), [])
        self.assertIn("Which product", self.agent.answer("What about 5 kg?"))

    def test_context_size_stays_bounded(self):
        for _ in range(MAX_TURNS + 3):
            self.agent.answer("Show me chapati atta")
        self.assertEqual(len(self.agent.turns), MAX_TURNS)
        self.assertIn("Keep the question", self.agent.answer("x" * 1_001))

    def test_web_fallback_keeps_web_listings_separate_from_store_stock(self):
        with patch.object(self.agent, "search_web", return_value=[("Listing", "Quinoa", "https://example.org/listing")]) as web:
            result = self.agent.answer("Find quinoa")
            self.assertIn("Web listing", result)
            self.assertIn("https://example.org/listing", result)
            web.assert_called_once()
            self.assertIn("no matching products", self.agent.answer("Is quinoa in stock?"))
            web.assert_called_once()


class GoogleSheetSourceTests(unittest.TestCase):
    def test_edit_link_preserves_worksheet_and_resource_key(self):
        source = "https://docs.google.com/spreadsheets/u/0/d/example-id/edit?resourcekey=sample#gid=12"
        self.assertEqual(google_sheet_csv_url(source),
                         "https://docs.google.com/spreadsheets/d/example-id/export?format=csv&gid=12&resourcekey=sample")

    def test_published_link_preserves_worksheet(self):
        source = "https://docs.google.com/spreadsheets/d/e/pub-example/pubhtml?gid=9"
        self.assertEqual(google_sheet_csv_url(source),
                         "https://docs.google.com/spreadsheets/d/e/pub-example/pub?output=csv&gid=9")

import unittest
from unittest.mock import patch

from basket_app.sources import google_sheet_csv_url
from RAG.pipeline import MAX_TURNS, Hit, RAGPipeline


class CatalogPipelineTests(unittest.TestCase):
    def setUp(self):
        rows = [
            {"Product Name (Clean)": "Chapati Atta", "Brand": "Orchard", "Pack Size Options": "1kg, 5kg, 10kg"},
            {"Product Name (Clean)": "Chapati Atta", "Brand": "Orchard", "Pack Size Options": "1kg, 5kg, 10kg"},
            {"Product Name (Clean)": "Wholemeal Atta", "Brand": "Meadow", "Pack Size Options": "500g"},
            {"Product Name (Clean)": "Chilli Powder", "Brand": "Spice House", "Pack Size Options": "100g"},
        ]
        self.rag = RAGPipeline(embedding_model=None, use_reranker=False)
        self.rag.ingest_catalog(rows, "test catalog")

    def answer(self, question):
        return self.rag.query(question, show_sources=False)

    def test_pack_sizes_deduplication_and_no_web_on_catalog_match(self):
        with patch.object(self.rag, "_web_hits") as web:
            answer = self.answer("What brands carry 10 kg atta?")
        self.assertEqual(answer.count("Chapati Atta"), 1)
        self.assertIn("Orchard", answer)
        self.assertNotIn("Meadow", answer)
        web.assert_not_called()
        self.assertIn("don’t list the requested pack size", self.answer("Do they have a 20 kg pack?"))

    def test_follow_up_retains_subject_and_new_query_starts_new_context(self):
        self.answer("Show me chapati atta")
        with patch.object(self.rag, "_generate", return_value="") as generate:
            self.assertIn("Orchard", self.answer("What about 5 kg?"))
            self.assertTrue(generate.call_args.args[2])
            self.assertIn("Spice House", self.answer("Tell me about chilli powder"))
            self.assertEqual(generate.call_args.args[2], ())
            self.assertIn("don’t list a price", self.answer("How much does it cost?"))
            self.assertEqual([text for role, text in generate.call_args.args[2] if role == "user"], ["Tell me about chilli powder"])
        self.rag.reset()
        self.assertEqual(list(self.rag.memory.get_all()), [])
        self.assertIn("Which product", self.answer("What about 5 kg?"))

    def test_context_size_stays_bounded(self):
        for _ in range(MAX_TURNS + 3):
            self.answer("Show me chapati atta")
        self.assertEqual(len(self.rag.memory.get_all()), 2 * MAX_TURNS)
        self.assertIn("Keep the question", self.answer("x" * 1_001))

    def test_web_fallback_keeps_web_listings_separate_from_store_stock(self):
        with patch.object(self.rag, "_web_hits", return_value=[Hit("Quinoa", "Web listing · https://example.org/listing", None, 0)]) as web:
            result = self.answer("Find quinoa")
            self.assertIn("Web listing", result)
            self.assertIn("https://example.org/listing", result)
            web.assert_called_once()
            self.assertIn("no matching products", self.answer("Is quinoa in stock?"))
            web.assert_called_once()

    def test_expiring_memory_and_cache(self):
        rag = RAGPipeline(embedding_model=None, use_reranker=False, memory_ttl=0, cache_ttl=0)
        rag.ingest_catalog([{"Product Name": "Atta"}], "test")
        with patch.object(rag, "_generate", return_value="Atta") as generate:
            rag.query_with_sources("Atta")
            rag.query_with_sources("Atta")
            self.assertEqual(generate.call_count, 2)
            self.assertEqual(rag.memory.get(), [])
            self.assertFalse(rag.cache)
            self.assertIn("Which product", rag.query_with_sources("What about 5kg?")[0])

    def test_refresh_invalidates_stock_and_cache(self):
        self.rag.ingest_catalog([{"product_name": "Atta", "stock": 7}], "live")
        self.assertIn("Store stock: 7", self.answer("Is atta in stock?"))
        self.rag.ingest_catalog([{"product_name": "Atta", "stock": 0}], "live")
        self.assertIn("Store stock: 0", self.answer("Is atta in stock?"))

    def test_stock_refresh_preserves_follow_up_topic(self):
        self.rag.ingest_catalog([{"product_name": "Atta", "stock": 7}], "live")
        self.answer("Show me atta")
        self.rag.ingest_catalog([{"product_name": "Atta", "stock": 0}], "live", refresh=True)
        self.assertIn("Store stock: 0", self.answer("Is it in stock?"))

    def test_web_and_gemini_adapters(self):
        from llama_index.core import Document
        self.rag.gemini_key = self.rag.tavily_key = "stub"
        with patch("llama_index.tools.tavily_research.TavilyToolSpec") as tavily, \
             patch("llama_index.llms.google_genai.GoogleGenAI") as gemini:
            tavily.return_value.search.return_value = [
                Document(text="Quinoa", metadata={"url": "https://example.org/shop"}),
                Document(text="Ignored", metadata={"url": "file:///tmp/local"}),
            ]
            gemini.return_value.chat.return_value.message.content = "Web result [1]"
            result = self.answer("Find quinoa online")
            self.assertIn("Web result [1]", result)
            self.assertIn("https://example.org/shop", result)
            self.assertNotIn("file:", result)
            self.assertIn("Quinoa", gemini.return_value.chat.call_args.args[0][-1].content)


class GoogleSheetSourceTests(unittest.TestCase):
    def test_edit_link_preserves_worksheet_and_resource_key(self):
        source = "https://docs.google.com/spreadsheets/u/0/d/example-id/edit?resourcekey=sample#gid=12"
        self.assertEqual(google_sheet_csv_url(source),
                         "https://docs.google.com/spreadsheets/d/example-id/export?format=csv&gid=12&resourcekey=sample")

    def test_published_link_preserves_worksheet(self):
        source = "https://docs.google.com/spreadsheets/d/e/pub-example/pubhtml?gid=9"
        self.assertEqual(google_sheet_csv_url(source),
                         "https://docs.google.com/spreadsheets/d/e/pub-example/pub?output=csv&gid=9")

"""Local pipeline checks. No model downloads or provider credentials required."""

import math
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from llama_index.core.embeddings import MockEmbedding

from RAG.evaluation import Case, score_retrieval
from RAG.pipeline import Hit, RAGPipeline


class PipelineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.index_dir = Path(tmp.name) / "index"
        self.catalog = Path(tmp.name) / "grocery.csv"
        self.catalog.write_text("Product Name,Brand,Pack Size\nAtta,House,10kg\nChilli,Spices,400g\n")
        with patch("RAG.pipeline.HuggingFaceEmbedding", return_value=MockEmbedding(embed_dim=8)):
            self.rag = RAGPipeline(use_reranker=False, top_n_rerank=1)

    def ingest(self):
        self.rag.ingest([self.catalog], index_dir=self.index_dir)

    def test_ingest_reload_and_refresh(self):
        with self.assertRaises(RuntimeError):
            self.rag.retrieve("atta")
        self.ingest()
        self.assertEqual(len(self.rag.nodes), 2)
        with patch("RAG.pipeline.load_documents", side_effect=AssertionError("unnecessary rebuild")):
            self.ingest()
        top = self.rag.retrieve("atta")[0]
        self.assertEqual(top.product, "Atta")
        self.assertIn("10kg", top.text)
        self.assertNotIn("Chilli", top.text)
        self.catalog.write_text("Product Name,Brand\nBesan Cookies,House\n")
        self.ingest()
        self.assertEqual([hit.product for hit in self.rag.retrieve("cookies")], ["Besan Cookies"])

    def test_long_document_is_split_into_leaf_nodes(self):
        path = self.catalog.with_suffix(".txt")
        path.write_text("The shop carries bags of whole wheat flour. " * 200)
        self.rag.ingest([path], index_dir=self.index_dir)
        self.assertGreater(len(self.rag.nodes), 10)
        self.assertTrue(all(node.parent_node and not node.child_nodes for node in self.rag.nodes))

    def test_comparison_preserves_original_scores_and_settings(self):
        self.ingest()

        def rerank(candidates, query_bundle):
            self.assertEqual(query_bundle.query_str, "atta")
            candidates[-1].score = 7.0
            return [candidates[-1]]

        self.rag.reranker = Mock(postprocess_nodes=rerank)
        hybrid, reranked = self.rag.compare_reranker("atta")
        self.assertEqual(reranked[0].fusion_score, hybrid[-1].fusion_score)
        self.assertEqual(reranked[0].rerank_score, 7.0)
        self.assertIsNone(hybrid[-1].rerank_score)
        self.assertFalse(self.rag.use_reranker)
        self.assertEqual(self.rag.memory.get(), [])

    def test_query_history_cache_and_reindex(self):
        self.ingest()
        with patch("RAG.pipeline.Groq") as groq:
            create = groq.return_value.__enter__.return_value.chat.completions.create
            create.return_value.choices = [Mock(message=Mock(content="House [1]"))]
            self.assertEqual(self.rag.query("atta", show_sources=False), "House [1]")
            self.rag.memory.reset()
            answer, hits = self.rag.query_with_sources("atta")
            self.assertEqual(answer, "House [1]")
            self.assertEqual(hits[0].product, "Atta")
            self.assertEqual(create.call_count, 1)
            self.rag.query_with_sources("atta")
            self.assertEqual(create.call_count, 2)
            self.assertEqual(create.call_args.kwargs["messages"][2]["content"], answer)
            self.ingest()
            self.assertEqual(self.rag.memory.get(), [])
            self.assertFalse(self.rag.cache)

    @patch.dict(os.environ, RAGAS_DO_NOT_TRACK="true")
    def test_ragas_uses_product_ids(self):
        from ragas.metrics import IDBasedContextPrecision, IDBasedContextRecall

        case = Case("Which flours?", ("Atta", "Besan"), "Atta and Besan")
        hits = [Hit(name, "catalog", name, 1.0) for name in ("Chilli", "Atta")]
        result = score_retrieval(case, hits, (IDBasedContextPrecision(), IDBasedContextRecall()))
        self.assertEqual(result["scores"], {
            "mrr": 0.5, "ndcg": (1 / math.log2(3)) / (1 + 1 / math.log2(3)),
            "top_1_hit": 0, "id_based_context_precision": 0.5, "id_based_context_recall": 0.5,
        })

    def test_duplicate_products_keep_original_ranks(self):
        case = Case("Which flours?", ("Atta", "Besan"), "")
        hits = [Hit(p, "catalog", p, 1.0) for p in ("Atta", "Atta", "Besan")]
        scores = score_retrieval(case, hits, ())["scores"]
        self.assertEqual(scores["mrr"], 1)
        self.assertAlmostEqual(scores["ndcg"], 1.5 / (1 + 1 / math.log2(3)))
        for key in ("mrr", "ndcg"):
            self.assertEqual(score_retrieval(case, [], ())["scores"][key], 0)

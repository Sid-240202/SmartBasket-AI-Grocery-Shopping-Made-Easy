"""Hybrid RAG over the grocery catalog or local documents."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from cachetools import TTLCache
from groq import Groq
from llama_index.core import Document, SimpleDirectoryReader, StorageContext, VectorStoreIndex, load_index_from_storage
from llama_index.core.llms import ChatMessage, MockLLM
from llama_index.core.memory import ChatMemoryBuffer
from llama_index.core.storage.chat_store import SimpleChatStore
from llama_index.core.node_parser import HierarchicalNodeParser, get_leaf_nodes
from llama_index.core.retrievers import QueryFusionRetriever
from llama_index.core.retrievers.fusion_retriever import FUSION_MODES
from llama_index.core.schema import NodeWithScore, QueryBundle
from llama_index.embeddings.huggingface import HuggingFaceEmbedding
from llama_index.postprocessor.sbert_rerank import SentenceTransformerRerank
from llama_index.retrievers.bm25 import BM25Retriever

from rich.console import Console
from rich.table import Table
from rich.text import Text

from basket_app.sources import read_tabular_source
from . import catalog, rag_prompts
from .catalog import CATALOG, PROJECT_ROOT, catalog_documents

console = Console()
errors = Console(stderr=True)
MAX_TURNS = 4
MAX_TURN_TEXT = 320
MAX_QUESTION = 1000

DEFAULT_EMBEDDING = "sentence-transformers/all-MiniLM-L6-v2"
DEFAULT_RERANKER = "cross-encoder/ms-marco-MiniLM-L-6-v2"
DEFAULT_INDEX_DIR = PROJECT_ROOT / "rag_index"
CHUNK_SIZES = (1024, 256, 128)


@dataclass(frozen=True)
class Hit:
    text: str
    source: str
    product: str | None
    fusion_score: float
    rerank_score: float | None = None
    pack_sizes: str = ""
    has_price: bool = False
    has_stock: bool = False


def load_documents(paths: list[Path]) -> list[Document]:
    documents = []
    for path in paths:
        if path.suffix.lower() not in {".csv", ".xlsx"}:
            documents.extend(SimpleDirectoryReader(input_files=[path]).load_data())
            continue

        documents.extend(catalog_documents(read_tabular_source(path), path.name))
    return documents


class RAGPipeline:
    def __init__(
        self, *, system_prompt: str | None = None, use_reranker: bool = True,
        embedding_model: str | None = DEFAULT_EMBEDDING,
        reranker_model: str = DEFAULT_RERANKER,
        top_k: int = 5, top_n_rerank: int = 3, cache_ttl: int = 3600,
        memory_ttl: int = 3600, gemini_key: str = "", tavily_key: str = "",
        llm_model: str = "openai/gpt-oss-120b", max_tokens: int = 1024,
    ):
        if min(top_k, top_n_rerank) < 1:
            raise ValueError("Retrieval limits must be positive.")
        self.system_prompt = system_prompt
        self.llm_model = llm_model
        self.max_tokens = max_tokens
        self.top_k = top_k
        self.top_n_rerank = top_n_rerank
        self.embedding_model = HuggingFaceEmbedding(model_name=embedding_model) if embedding_model else None
        self.gemini_key = gemini_key
        self.tavily_key = tavily_key
        self.catalog_mode = False
        self.reranker_model = reranker_model
        self.use_reranker = use_reranker
        self.reranker = None
        self.hybrid_retriever = None
        store = SimpleChatStore()
        # ChatMemoryBuffer.set replaces the conversation, renewing its idle timeout.
        store.store = TTLCache(maxsize=1, ttl=memory_ttl)
        self.memory = ChatMemoryBuffer.from_defaults(token_limit=3000, chat_store=store)
        self.cache = TTLCache(maxsize=100, ttl=cache_ttl)

    def ingest(self, paths, force: bool = False, index_dir: str | Path = DEFAULT_INDEX_DIR):
        if self.embedding_model is None:
            raise ValueError("A persistent document index requires an embedding model.")
        paths = [Path(p).expanduser() for p in paths]
        directory = Path(index_dir).expanduser()
        manifest = directory / "manifest.json"
        signature = {"embedding": self.embedding_model.model_name, "sizes": list(CHUNK_SIZES), "format": 2}
        files = {}
        for path in paths:
            with path.open("rb") as stream:
                files[str(path.resolve())] = hashlib.file_digest(stream, "sha256").hexdigest()
        saved = json.loads(manifest.read_text()) if not force and manifest.exists() else {}
        if saved.get("settings") == signature and (not paths or saved["files"] == files):
            storage = StorageContext.from_defaults(persist_dir=str(directory))
            index = load_index_from_storage(storage, embed_model=self.embedding_model)
            nodes = list(index.docstore.docs.values())
        else:
            if not paths:
                raise ValueError("Supply input files to build the index.")
            nodes, index = self._build_index(load_documents(paths))
            directory.mkdir(parents=True, exist_ok=True)
            index.storage_context.persist(persist_dir=str(directory))
            manifest.write_text(json.dumps({"settings": signature, "files": files}))

        self._activate(nodes, index, catalog_mode=False)

    def ingest_catalog(self, rows, source: str, *, refresh=False):
        """Keep live catalog data in memory. A stock update invalidates cached answers."""
        previous = self.memory.get() if refresh and self.catalog_mode else []
        documents = list(catalog_documents(rows, source, products_only=True))
        nodes, index = self._build_index(documents)
        self._activate(nodes, index, catalog_mode=True)
        if previous:
            self.memory.set(previous)

    def _build_index(self, documents):
        parser = HierarchicalNodeParser.from_defaults(chunk_sizes=list(CHUNK_SIZES), chunk_overlap=0)
        nodes = get_leaf_nodes(parser.get_nodes_from_documents(documents))
        if not nodes:
            raise ValueError("No text to index.")
        index = VectorStoreIndex(nodes, embed_model=self.embedding_model) if self.embedding_model else None
        return nodes, index

    def _activate(self, nodes, index, *, catalog_mode):
        self.nodes = nodes
        self.vector_index = index
        self.catalog_mode = catalog_mode
        # Allow pack-size filtering before narrowing the shortlist.
        k = min(max(self.top_k, 30) if catalog_mode else self.top_k, len(nodes))
        self.bm25_retriever = BM25Retriever.from_defaults(nodes=nodes, similarity_top_k=k)
        self.hybrid_retriever = self.bm25_retriever if index is None else QueryFusionRetriever(
            retrievers=[index.as_retriever(similarity_top_k=k), self.bm25_retriever],
            retriever_weights=[0.7, 0.3], similarity_top_k=k, num_queries=1,
            mode=FUSION_MODES.RELATIVE_SCORE, llm=MockLLM(), use_async=False,
        )
        self.reset()

    def reset(self):
        self.memory.reset()
        self.cache.clear()

    def enable_reranker(self, model: str | None = None):
        if model and model != self.reranker_model:
            self.reranker_model = model
            self.reranker = None
        self.use_reranker = True

    def disable_reranker(self):
        self.use_reranker = False

    def _candidates(self, question: str, topic=()) -> list[NodeWithScore]:
        if not question.strip():
            raise ValueError("Enter a non-empty question.")
        if self.hybrid_retriever is None:
            raise RuntimeError("Call ingest() before retrieval.")
        query = " ".join(topic) if topic else question.strip()
        candidates = self.hybrid_retriever.retrieve(query)
        if self.catalog_mode:
            candidates = catalog.select_products(candidates, topic or catalog.query_terms(question), question)
        return candidates[:self.top_k]

    def _rank(self, question: str, candidates: list[NodeWithScore], rerank: bool) -> list[Hit]:
        # The cross-encoder overwrites NodeWithScore.score.
        fusion = {item.node_id: float(item.score) for item in candidates}
        if rerank and candidates:
            if self.reranker is None:
                self.reranker = SentenceTransformerRerank(model=self.reranker_model, top_n=self.top_n_rerank)
            candidates = self.reranker.postprocess_nodes(candidates, query_bundle=QueryBundle(query_str=question))
        hits = []
        for item in candidates:
            meta = item.node.metadata
            source = meta.get("file_name", "unknown")
            if "row" in meta:
                source += f", row {meta['row']}"
            elif "page_label" in meta:
                source += f", page {meta['page_label']}"
            text = meta.get("evidence") if self.catalog_mode else None
            hits.append(Hit(text or item.node.get_content().strip(), source, meta.get("product"),
                            fusion[item.node_id], float(item.score) if rerank else None,
                            meta.get("pack_sizes", ""), meta.get("has_price", False),
                            meta.get("has_stock", False)))
        return hits

    def retrieve(self, question: str, *, topic=()) -> list[Hit]:
        candidates = self._candidates(question, topic)
        return self._rank(" ".join(topic) or question, candidates, self.use_reranker)

    def compare_reranker(self, question: str) -> tuple[list[Hit], list[Hit]]:
        """Compare the same candidates without modifying conversation history."""
        candidates = self._candidates(question)
        hybrid = self._rank(question, candidates, False)
        return hybrid, self._rank(question, candidates, True)

    def _web_hits(self, question, topic):
        if not self.tavily_key:
            return []
        from llama_index.tools.tavily_research import TavilyToolSpec

        try:
            query = f"{' '.join(topic)} | {question}"[:380]
            results = TavilyToolSpec(api_key=self.tavily_key).search(query, max_results=2)
            return [
                Hit(doc.text[:450], f"Web listing · {url[:500]}", None, 0.0)
                for doc in results[:2]
                if (url := doc.metadata.get("url")) and urlsplit(url).scheme in {"http", "https"}
            ]
        except Exception as error:
            errors.print(f"Tavily unavailable ({type(error).__name__}).")
            return []

    def _generate(self, question, evidence, history):
        user = rag_prompts.PIPELINE_USER_PROMPT.format(evidence=evidence, question=question)
        default_prompt = rag_prompts.SEARCH_SYSTEM_PROMPT if self.catalog_mode else rag_prompts.PIPELINE_SYSTEM_PROMPT
        messages = [
            ChatMessage(role="system", content=self.system_prompt or default_prompt),
            *(ChatMessage(role=role, content=text) for role, text in history),
            ChatMessage(role="user", content=user),
        ]
        if self.catalog_mode:
            if not self.gemini_key:
                return ""
            from llama_index.llms.google_genai import GoogleGenAI

            try:
                llm = GoogleGenAI(model=self.llm_model, api_key=self.gemini_key, temperature=0.2,
                                  max_tokens=self.max_tokens, context_window=8192)
                return (llm.chat(messages).message.content or "").strip()
            except Exception as error:
                errors.print(f"Gemini unavailable ({type(error).__name__}). Using retrieved evidence.")
                return ""

        with Groq() as client:
            response = client.chat.completions.create(
                model=self.llm_model, max_tokens=self.max_tokens,
                messages=[{"role": msg.role.value, "content": msg.content} for msg in messages],
            )
        answer = (response.choices[0].message.content or "").strip()
        if not answer:
            raise ValueError("Groq returned an empty answer.")
        return answer

    def query_with_sources(self, question: str, use_cache: bool = True) -> tuple[str, list[Hit]]:
        question = question.strip()
        messages = self.memory.get()
        topic = ()
        if self.catalog_mode:
            if not question:
                return "Enter a grocery question.", []
            if len(question) > MAX_QUESTION:
                return f"Keep the question to {MAX_QUESTION:,} characters or fewer.", []
            previous = messages[-1].additional_kwargs.get("topic", ()) if messages else ()
            topic, follow_up = catalog.resolve_topic(question, previous)
            if not topic:
                return "Which product or brand would you like to look up?", []
            if not follow_up and topic != previous:
                messages = []

        history = tuple((msg.role.value, msg.content) for msg in messages if msg.content)
        key = (question, topic, history, self.reranker_model if self.use_reranker else None)
        cached = self.cache.get(key) if use_cache else None
        if cached is not None:
            answer, hits = cached
        else:
            hits = self.retrieve(question, topic=topic)
            note = ""
            web = []
            if self.catalog_mode:
                note = catalog.missing_facts(question, hits)
                if catalog.WEB_REQUEST.search(question) or (not hits and not catalog.stock_question(question)):
                    web = self._web_hits(question, topic)
                    hits.extend(web)
                if not hits:
                    self.memory.reset()
                    return note, []
            evidence = "\n\n".join(
                rag_prompts.EVIDENCE_ITEM.format(number=i, source=hit.source, text=hit.text)
                for i, hit in enumerate(hits, 1)
            )
            if self.catalog_mode:
                evidence = "\n\n".join(filter(None, [note, evidence[:7500]]))
            answer = self._generate(question, evidence, history)
            if answer and web:
                answer += "\n\nWeb sources\n" + "\n".join(hit.source for hit in web)
            if not answer:
                answer = evidence
            if use_cache:
                self.cache[key] = answer, hits

        messages = [
            *messages,
            ChatMessage(role="user", content=question[:MAX_TURN_TEXT] if self.catalog_mode else question),
            ChatMessage(role="assistant", content=answer[:MAX_TURN_TEXT] if self.catalog_mode else answer,
                        additional_kwargs={"topic": topic}),
        ]
        self.memory.set(messages[-2 * MAX_TURNS:] if self.catalog_mode else messages)
        return answer, list(hits)

    def query(self, question: str, use_cache: bool = True, show_sources: bool = True) -> str:
        answer, hits = self.query_with_sources(question, use_cache)
        if show_sources:
            print_sources(hits)
        return answer


def print_sources(hits: list[Hit]):
    if not hits:
        return
    table = Table("#", "Source", "Fusion", "Rerank", "Snippet", title="Retrieved sources")
    for i, hit in enumerate(hits, 1):
        score = "-" if hit.rerank_score is None else f"{hit.rerank_score:.4f}"
        table.add_row(str(i), Text(hit.source), f"{hit.fusion_score:.4f}", score,
                      Text(" ".join(hit.text.split())[:120]))
    console.print(table)


def main(argv=None):
    from .cli import main as run
    return run(argv)


if __name__ == "__main__":
    raise SystemExit(main())

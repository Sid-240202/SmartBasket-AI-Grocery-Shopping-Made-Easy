"""Grocery row mapping, pack units and catalog input adapters."""

from __future__ import annotations

import os
import re
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from llama_index.core import Document

from basket_app.assistant import STOP_WORDS, words
from basket_app.config import CATALOG, ROOT, configured_google_sheet
from basket_app.sources import normalized_fields, read_tabular_source

PROJECT_ROOT = ROOT.parent
PACK_SIZE = re.compile(r"\b(\d+(?:[.,]\d+)?)\s*(kg|ml|g|l)\b", re.I)
REFERENCE = re.compile(r"\b(it|its|they|them|those|these|that one|the same)\b", re.I)
AVAILABILITY = re.compile(r"\b(stock|available|availability|carry|have)\b", re.I)
PRICE = re.compile(r"\b(price|prices|cost|costs|how much)\b", re.I)
WEB_REQUEST = re.compile(r"\b(online|on the web|web search|other stores)\b", re.I)
QUERY_STOP = STOP_WORDS | set(
    "about brands brand comes come cost costs current different even give hello help hi information larger listed many much "
    "name names online option options pack packs price prices search size sizes smaller thanks wanted want web which who yes yet".split()
)


@dataclass(frozen=True)
class Product:
    name: str
    brand: str = ""
    category: str = ""
    variant: str = ""
    pack_sizes: str = ""
    price: str = ""
    availability: str = ""
    pairings: str = ""
    source: str = ""
    stock: int | None = None

    @classmethod
    def from_row(cls, row, source):
        values = normalized_fields(row)

        def field(*keys):
            return next((values[key][:220] for key in keys if values.get(key)), "")

        return cls(
            name=field("product name (clean)", "product name", "product_name", "original product name"),
            brand=field("brand (clean)", "brand"),
            category=field("category (clean)", "primary category", "category"),
            variant=field("variant/type", "variant"),
            pack_sizes=field("pack size options", "pack_sizes", "pack size", "size"),
            price=field("price (clean)", "price"),
            availability=field("availability (clean)", "availability"),
            pairings=field("cross-sell items", "cross_sell"),
            source=source,
            stock=row.get("stock") if isinstance(row.get("stock"), int) else None,
        )


def pack_sizes(text):
    units = {"kg": ("mass", 1000), "g": ("mass", 1), "l": ("volume", 1000), "ml": ("volume", 1)}
    matches = set()
    for amount, unit in PACK_SIZE.findall(text.casefold()):
        if len(amount) <= 12:
            dimension, scale = units[unit]
            matches.add((dimension, round(float(amount.replace(",", ".")) * scale, 5)))
    return matches


def query_terms(text):
    return tuple(dict.fromkeys(word for word in words(PACK_SIZE.sub(" ", text))
                               if 2 <= len(word) <= 40 and not word.isdecimal() and word not in QUERY_STOP))[:10]


def product_evidence(product):
    fields = [("Brand", product.brand), ("Variant", product.variant), ("Pack sizes", product.pack_sizes),
              ("Listed price", product.price), ("Source availability", product.availability), ("Pairings", product.pairings)]
    if product.stock is not None:
        fields.append(("Store stock", str(product.stock)))
    facts = "\n".join(f"{name}: {value}" for name, value in fields if value)
    return f"{product.name} ({product.source})\n{facts}".strip()


def catalog_documents(rows, source, *, products_only=False):
    """Keep product boundaries and row provenance through LlamaIndex splitting."""
    seen = set()
    for number, row in enumerate(rows, 2):
        product = Product.from_row(row, source)
        metadata = {"file_name": source, "row": number}
        if product.name:
            fields = normalized_fields(row)
            evidence = product_evidence(product)
            text = evidence
            for label, value in (
                ("Category", product.category),
                ("Sub-Category", fields.get("sub-category") or fields.get("subcategory")),
                ("Seo Keywords", fields.get("seo keywords") or fields.get("keywords")),
                ("Tags", fields.get("tags")),
            ):
                if value:
                    text += f"\n{label}: {value}"
            if products_only and evidence in seen:
                continue
            metadata["product"] = product.name
            if products_only:
                seen.add(evidence)
                # A matched leaf may omit the pack size or stock from its parent row.
                metadata.update(evidence=evidence, pack_sizes=product.pack_sizes,
                                has_price=bool(product.price), has_stock=product.stock is not None)
        elif products_only:
            continue
        else:
            text = "\n".join(f"{k}: {v}" for k, v in row.items() if v)
        yield Document(text=text, metadata=metadata, excluded_embed_metadata_keys=list(metadata),
                       excluded_llm_metadata_keys=list(metadata))


def remote(source):
    return source == "supabase" or urlsplit(source).scheme in {"http", "https"}


def default_source(offline):
    configured = os.getenv("RAG_PRODUCT_SOURCE")
    if configured and not (offline and remote(configured)):
        return configured
    if offline:
        return str(CATALOG)
    if os.getenv("SUPABASE_DB_URL"):
        return "supabase"
    return configured_google_sheet() or str(CATALOG)


@contextmanager
def open_catalog(source):
    """Yield a row loader. Only the live store needs refreshing between questions."""
    if source == "supabase":
        from basket_app.postgres import PostgresStore

        if not os.getenv("SUPABASE_DB_URL"):
            raise ValueError("SUPABASE_DB_URL is required for the live catalog.")
        store = PostgresStore(os.environ["SUPABASE_DB_URL"])
        try:
            store.open()
            yield "Live Supabase catalog", lambda: store.catalog(all_rows=True)
        finally:
            store.close()
    elif remote(source):
        label = "Google Sheets catalog" if urlsplit(source).hostname == "docs.google.com" else "Remote catalog"
        yield label, lambda: read_tabular_source(source)
    else:
        path = PROJECT_ROOT / Path(source).expanduser()
        yield path.name, lambda: read_tabular_source(path)


def resolve_topic(question, previous):
    terms = query_terms(question)
    follow_up = bool(previous and (not terms or REFERENCE.search(question)))
    if follow_up:
        terms = tuple(dict.fromkeys((*previous, *terms)))[:10]
    return terms, follow_up


def select_products(candidates, terms, question):
    """Reject unrelated nearest neighbours and prefer the requested unit/size."""
    sizes = pack_sizes(question)
    matches = []
    terms = set(terms)
    seen = set()
    for item in candidates:
        meta = item.node.metadata
        if meta["row"] in seen or terms.isdisjoint(words(item.node.get_content())):
            continue
        seen.add(meta["row"])
        matches.append(item)
    if sizes:
        compatible = [item for item in matches if sizes & pack_sizes(item.node.metadata["pack_sizes"])]
        if compatible:
            return compatible
    return matches


def stock_question(question):
    return bool(AVAILABILITY.search(question) and {"stock", "store", "your"}.intersection(words(question)))


def missing_facts(question, hits):
    if not hits:
        return "I found no matching products in the catalog."
    notes = []
    sizes = pack_sizes(question)
    if sizes and not any(sizes & pack_sizes(hit.pack_sizes) for hit in hits):
        notes.append("The matching catalog entries don’t list the requested pack size.")
    if PRICE.search(question) and not any(hit.has_price for hit in hits):
        notes.append("The matching catalog entries don’t list a price.")
    if stock_question(question) and not any(hit.has_stock for hit in hits):
        notes.append("This catalog snapshot has no live store stock counts.")
    return "\n".join(notes)

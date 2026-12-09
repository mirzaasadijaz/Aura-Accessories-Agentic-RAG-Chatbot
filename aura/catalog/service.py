"""In-memory product search over validated catalog records."""

from __future__ import annotations

import difflib
import re
import threading
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Optional

from aura.catalog.models import Product
from aura.catalog.providers import CatalogProvider, ValidationReport, provider_for
from aura.text import singular, tokenize

# Customer words mapped to catalog vocabulary. Kept small and explicit on purpose.
SYNONYMS: dict[str, list[str]] = {
    "bag": ["handbags"], "purse": ["handbags"], "handbag": ["handbags"], "tote": ["handbags", "tote"],
    "clutch": ["handbags", "clutch"], "crossbody": ["handbags", "crossbody"],
    "shoe": ["footwear"], "heel": ["footwear", "heels"], "sneaker": ["footwear"], "boot": ["footwear"],
    "sandal": ["footwear"], "loafer": ["footwear"], "footwear": ["footwear"],
    "watch": ["watches"], "timepiece": ["watches"],
    "jewellery": ["jewelry"], "jewelry": ["jewelry"], "necklace": ["jewelry", "pendant", "necklace"],
    "pendant": ["jewelry", "pendant"], "bracelet": ["jewelry", "bracelet"], "earring": ["jewelry", "earrings"],
    "ring": ["jewelry", "ring"], "scarf": ["accessories", "scarf"], "sunglass": ["accessories", "sunglasses"],
    "wallet": ["accessories", "wallet"], "belt": ["accessories", "belt"],
    "colour": ["color"], "grey": ["gray"],
}

COLOR_WORDS = {
    "black", "white", "tan", "brown", "red", "blue", "navy", "green", "pink", "blush", "gold", "silver",
    "rose", "gray", "grey", "beige", "cream", "ivory", "burgundy", "olive", "champagne", "cognac", "nude",
}


@dataclass
class SearchFilters:
    query: str = ""
    category: Optional[str] = None
    min_price: Optional[Decimal] = None
    max_price: Optional[Decimal] = None
    color: Optional[str] = None
    in_stock_only: bool = False
    limit: int = 5


class CatalogService:
    """Thread-safe holder of the current catalog with search and lookup helpers."""

    def __init__(self, products: list[Product] | None = None, source: str = "memory"):
        self._lock = threading.Lock()
        self._products: dict[str, Product] = {}
        self.source = source
        self.last_report: ValidationReport | None = None
        if products:
            self.replace(products)

    # --- loading -------------------------------------------------------
    @classmethod
    def from_path(cls, path: Path) -> "CatalogService":
        service = cls(source=str(path))
        report = service.load(provider_for(path=path))
        if not report.ok:
            raise ValueError("Catalog failed validation: " + "; ".join(report.errors[:5]))
        return service

    def load(self, provider: CatalogProvider) -> ValidationReport:
        report = provider.load()
        self.last_report = report
        if report.ok:
            self.replace(report.products)
        return report

    def replace(self, products: list[Product]) -> None:
        with self._lock:
            self._products = {p.id.upper(): p for p in products}

    # --- read API ---------------------------------------------------------
    @property
    def products(self) -> list[Product]:
        return list(self._products.values())

    def __len__(self) -> int:
        return len(self._products)

    def categories(self) -> list[str]:
        return sorted({p.category for p in self.products})

    def all_prices(self) -> set[Decimal]:
        return {v.price for p in self.products for v in p.variants}

    def get(self, product_id: str) -> Product | None:
        return self._products.get((product_id or "").strip().upper())

    def find(self, reference: str, cutoff: float = 0.6) -> Product | None:
        """Resolve a product by ID, exact name, or close name match. Returns None when unsure."""
        reference = (reference or "").strip()
        if not reference:
            return None
        by_id = self.get(reference)
        if by_id:
            return by_id
        id_match = re.search(r"\b([A-Za-z]\d{3,})\b", reference)
        if id_match and self.get(id_match.group(1)):
            return self.get(id_match.group(1))
        lowered = reference.lower()
        for product in self.products:
            if product.name.lower() == lowered:
                return product
        contained = [p for p in self.products if p.name.lower() in lowered]
        if len(contained) == 1:
            return contained[0]
        names = {p.name.lower(): p for p in self.products}
        close = difflib.get_close_matches(lowered, names.keys(), n=1, cutoff=cutoff)
        if close:
            return names[close[0]]
        # Distinctive words: e.g. "the onyx crossbody" -> Midnight Onyx Crossbody
        words = set(tokenize(reference))
        best, best_hits = None, 0
        for product in self.products:
            name_words = set(tokenize(product.name))
            hits = len(words & name_words)
            if hits > best_hits:
                best, best_hits = product, hits
            elif hits == best_hits and hits:
                best = None  # ambiguous
        return best if best_hits >= 2 else None

    def mentioned_products(self, text: str) -> list[Product]:
        """Products whose full name (or ID) appears in free text."""
        lowered = (text or "").lower()
        return [
            p for p in self.products
            if p.name.lower() in lowered or re.search(rf"\b{re.escape(p.id.lower())}\b", lowered)
        ]

    def search(self, filters: SearchFilters) -> list[Product]:
        terms = _expand_terms(tokenize(filters.query))
        category = _normalize_category(filters.category, self.categories())
        color = (filters.color or "").strip().lower() or None
        if color == "grey":
            color = "gray"

        scored: list[tuple[float, Product]] = []
        for product in self.products:
            if category and product.category.lower() != category.lower():
                continue
            variants = product.variants
            if color:
                variants = [v for v in variants if v.color and color in v.color.lower()]
            if filters.in_stock_only:
                variants = [v for v in variants if v.available]
            if filters.min_price is not None:
                variants = [v for v in variants if v.price >= filters.min_price]
            if filters.max_price is not None:
                variants = [v for v in variants if v.price <= filters.max_price]
            if not variants:
                continue

            if terms:
                score = _score(product, terms)
                if score <= 0:
                    continue
            else:
                score = 1.0
            if product.total_stock > 0:
                score += 0.1  # prefer purchasable items on ties
            scored.append((score, product))

        scored.sort(key=lambda item: (-item[0], item[1].price_min, item[1].name))
        if terms and scored:
            # Drop weak matches (e.g. "necklace" should not list every jewelry item).
            top = scored[0][0]
            scored = [item for item in scored if item[0] >= top * 0.5]
        limit = max(1, min(filters.limit, 20))
        return [p for _, p in scored[:limit]]


def term_match(product: Product, terms: list[str]) -> tuple[int, float]:
    """Return (hits on name/category/tags/colors, share of terms found anywhere in the product)."""
    def words(text: str) -> set[str]:
        return {singular(t) for t in tokenize(text)}

    core = words(" ".join([product.name, product.category, " ".join(product.tags), " ".join(product.colors)]))
    everything = core | words(product.description)
    hits_core = hits_any = 0
    for term in terms:
        variants = {singular(term), *(singular(x) for x in SYNONYMS.get(singular(term), []))}
        hits_core += bool(variants & core)
        hits_any += bool(variants & everything)
    return hits_core, (hits_any / len(terms) if terms else 1.0)


def is_strong_match(product: Product, terms: list[str]) -> bool:
    """Most query words describe the product and at least one hits its name, category or tags."""
    if not terms:
        return True
    hits_core, coverage = term_match(product, terms)
    return hits_core > 0 and coverage >= 0.6


def _expand_terms(tokens: list[str]) -> list[str]:
    expanded: list[str] = []
    for token in tokens:
        base = singular(token)
        for term in [base, *(singular(t) for t in SYNONYMS.get(base, []))]:
            if term not in expanded:
                expanded.append(term)
    return expanded


def _normalize_category(category: str | None, known: list[str]) -> str | None:
    if not category:
        return None
    wanted = singular(category.strip().lower())
    for candidate in [wanted, *SYNONYMS.get(wanted, [])]:
        for name in known:
            if singular(name.lower()) == singular(candidate):
                return name
    return category  # unknown category: filter will simply match nothing


def _score(product: Product, terms: list[str]) -> float:
    fields = {
        "name": (set(map(singular, tokenize(product.name))), 3.0),
        "category": (set(map(singular, tokenize(product.category))), 2.0),
        "tags": ({singular(t) for tag in product.tags for t in tokenize(tag)}, 2.0),
        "colors": ({singular(t) for c in product.colors for t in tokenize(c)}, 1.5),
        "description": (set(map(singular, tokenize(product.description))), 1.0),
    }
    score = 0.0
    for term in terms:
        best = 0.0
        for words, weight in fields.values():
            if term in words:
                best = max(best, weight)
        score += best
    return score

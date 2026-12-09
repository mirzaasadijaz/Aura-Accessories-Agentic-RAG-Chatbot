"""Rule-based intent routing and filter extraction.

The router runs before (and independently of) the LLM. It decides fast paths
such as hand-off and blocked requests, powers the deterministic offline
responder, and is recorded with every answer for observability.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import Optional

from aura.catalog.models import Product
from aura.catalog.service import COLOR_WORDS, SYNONYMS, CatalogService, is_strong_match
from aura.text import singular, tokenize


class Intent(str, Enum):
    PRODUCT = "product_lookup"
    RECOMMENDATION = "recommendation"
    POLICY = "policy"
    HANDOFF = "human_handoff"
    ORDER_SUPPORT = "order_support"
    GENERAL = "store_info"
    GREETING = "greeting"
    SMALLTALK = "smalltalk"
    OUT_OF_SCOPE = "out_of_scope"
    BLOCKED = "blocked"


HANDOFF_PATTERNS = [
    r"\b(talk|speak|chat)\s+(to|with)\s+(a\s+)?(human|person|someone|somebody|agent|representative|rep|staff|team)\b",
    r"\b(real|live)\s+(person|human|agent)\b",
    r"\bhuman\s+(support|agent|help)\b",
    r"\b(customer\s+(service|support|care)|support\s+team)\b",
    r"\bcontact\s+(support|you|the\s+team|someone|a\s+human)\b",
    r"\b(representative|escalate|complaint|call\s+me|email\s+me)\b",
]
ORDER_PATTERNS = [
    r"\b(my|an?|the)\s+order\b.*\b(where|status|track|arriv|late|delay|number|cancel|change|wrong|damaged|missing)",
    r"\b(where|status)\b.*\bmy\s+(order|package|parcel|delivery)\b",
    r"\border\s*(number|no\.?|#)\s*\w*",
]
POLICY_TERMS = {
    "ship", "shipping", "deliver", "delivery", "deliveries", "return", "returns", "refund", "refunds", "exchange",
    "exchanges", "warranty", "guarantee", "payment", "pay", "paypal", "visa", "mastercard", "amex", "wrap",
    "wrapping", "discount", "discounts", "promo", "coupon", "code", "voucher", "cancel", "cancellation", "track",
    "tracking", "international", "customs", "duties", "canada", "uk", "abroad", "policy", "policies", "clean",
    "cleaning", "wash", "care", "maintain", "polish", "conditioner", "waterproof", "water", "certificate",
    "authentic", "genuine", "real", "lab", "showroom", "hours", "express", "express shipping", "damaged",
    "final", "engraved", "engraving", "convert", "conversion", "measure", "fit",
}
POLICY_PHRASES = [r"size\s*(guide|chart)", r"what\s+size", r"ring\s+size", r"belt\s+size", r"how\s+long",
                  r"free\s+shipping", r"lab[-\s]grown", r"\b(us|uk|eu)\s+size", r"\beu\s*\d{2}\b",
                  r"size\s+conversion"]
RECOMMEND_TERMS = {"recommend", "recommendation", "suggest", "suggestion", "gift", "present", "ideas", "idea",
                   "best", "pair", "match", "occasion", "wedding", "anniversary", "birthday"}
PRODUCT_TERMS = {
    "price", "prices", "cost", "costs", "much", "stock", "available", "availability", "color", "colour",
    "colors", "colours", "variant", "variants", "sizes", "buy", "sell", "carry", "catalog", "catalogue",
    "collection", "product", "products", "item", "items", "budget", "cheap", "cheapest", "affordable",
    "expensive", "options", "range", "inventory", "left", "sold", "restock",
}
GREETING_TERMS = {"hi", "hello", "hey", "hiya", "salam", "assalamualaikum", "morning", "evening", "afternoon"}
THANKS_TERMS = {"thanks", "thank", "thx", "cheers", "bye", "goodbye", "great", "perfect", "awesome"}
STORE_TERMS = {"store", "shop", "aura", "website", "brand", "company", "boutique", "contact", "located",
               "location", "showroom", "open"}
STORE_PHRASES = [r"\bwho\s+are\s+you\b", r"\bwhat\s+do\s+you\s+(sell|offer|do)\b", r"\babout\s+(you|the\s+store|aura)\b"]
FOLLOW_UP_PATTERNS = [r"\b(this|that|the\s+same)\s+(one|item|product|bag|watch|piece)\b", r"\bit\b",
                      r"\banother\s+colou?r\b", r"\bother\s+colou?rs?\b", r"\bdifferent\s+colou?r\b"]

# Words that describe a category rather than one specific product.
_GENERIC_NAME_WORDS = {singular(k) for k in SYNONYMS} | {"set", "accessory", "jewelry", "watch", "handbag",
                                                         "footwear", "leather", "gold", "silver"}
# Words removed before free-text catalog search in offline mode.
_CONTROL_WORDS = PRODUCT_TERMS | RECOMMEND_TERMS | {
    "accessory", "accessories", "thing", "things", "something", "anything", "everything", "store", "shop",
    "under", "below", "within", "between", "above", "over", "less", "dollar", "dollars", "usd", "another",
    "different", "other", "one", "piece", "pieces", "stuff", "aura", "sale", "currently", "right", "now",
    "today", "new", "nice", "good", "great", "someone", "her", "him", "wife", "husband", "mom", "mother",
    "girlfriend", "boyfriend", "friend", "sister", "brother", "dad", "father", "partner", "colleague",
    "come", "comes", "offer", "ideas", "idea", "what", "which", "kind", "type", "types", "price", "range",
}
_MONEY = r"\$?\s?(\d{1,6}(?:,\d{3})*(?:\.\d{1,2})?)\s*(?:usd|dollars?|bucks)?"


@dataclass
class ProductQuery:
    terms: list[str] = field(default_factory=list)
    category: Optional[str] = None
    color: Optional[str] = None
    min_price: Optional[Decimal] = None
    max_price: Optional[Decimal] = None
    in_stock_only: bool = False
    mentions_budget: bool = False
    asks_variants: bool = False
    asks_price: bool = False
    asks_stock: bool = False
    product: Optional[Product] = None
    follow_up: bool = False
    needs_clarification: bool = False

    @property
    def query(self) -> str:
        return " ".join(self.terms)

    @property
    def has_filters(self) -> bool:
        return any([self.category, self.color, self.min_price is not None, self.max_price is not None])


@dataclass
class Route:
    intent: Intent
    product_query: ProductQuery
    reason: str = ""


def classify(message: str, catalog: CatalogService, last_product_id: str | None = None) -> Route:
    text = message.lower()
    tokens = tokenize(message, keep_stopwords=True)
    token_set = set(tokens)
    pq = extract_product_query(message, catalog, last_product_id)

    if any(re.search(p, text) for p in HANDOFF_PATTERNS):
        return Route(Intent.HANDOFF, pq, "explicit request for a person")
    if any(re.search(p, text) for p in ORDER_PATTERNS):
        return Route(Intent.ORDER_SUPPORT, pq, "question about a specific order")

    policy_hit = bool(token_set & POLICY_TERMS) or any(re.search(p, text) for p in POLICY_PHRASES)
    product_signal = bool(token_set & PRODUCT_TERMS) or pq.product is not None or pq.category is not None \
        or bool(pq.terms and catalog.search(_filters_for(pq, limit=1)))
    # "Is it available in another size?" is about a product, not the size guide.
    if policy_hit and pq.product is not None and (pq.asks_variants or pq.asks_stock or pq.asks_price) \
            and not re.search(r"size\s*(guide|chart)|return|refund|exchange|ship|deliver|warranty|care|clean", text):
        policy_hit = False

    if policy_hit:
        return Route(Intent.POLICY, pq, "policy keywords")
    if token_set & RECOMMEND_TERMS:
        return Route(Intent.RECOMMENDATION, pq, "recommendation keywords")
    if product_signal or pq.mentions_budget or pq.follow_up or pq.has_filters or pq.needs_clarification:
        return Route(Intent.PRODUCT, pq, "product keywords")
    if token_set & GREETING_TERMS and len(tokens) <= 6:
        return Route(Intent.GREETING, pq, "greeting")
    if token_set & THANKS_TERMS and len(tokens) <= 8:
        return Route(Intent.SMALLTALK, pq, "thanks or goodbye")
    if token_set & STORE_TERMS or any(re.search(p, text) for p in STORE_PHRASES):
        return Route(Intent.GENERAL, pq, "general store question")
    return Route(Intent.OUT_OF_SCOPE, pq, "no store-related signal")


def extract_product_query(message: str, catalog: CatalogService, last_product_id: str | None = None) -> ProductQuery:
    text = message.lower()
    tokens = tokenize(message)
    pq = ProductQuery()

    between = re.search(rf"between\s+{_MONEY}\s+(?:and|to|-)\s+{_MONEY}", text)
    upper = re.search(rf"(?:under|below|less\s+than|within|up\s+to|max(?:imum)?|budget\s+(?:of|is)?|no\s+more\s+than|cheaper\s+than)\s*{_MONEY}", text)
    lower = re.search(rf"(?:over|above|more\s+than|at\s+least|starting\s+(?:at|from))\s*{_MONEY}", text)
    if between:
        pq.min_price, pq.max_price = _money(between.group(1)), _money(between.group(2))
    else:
        if upper:
            pq.max_price = _money(upper.group(1))
        if lower:
            pq.min_price = _money(lower.group(1))
    if pq.max_price is None:
        budget = re.search(rf"{_MONEY}\s*budget", text) or re.search(r"\$\s?(\d{1,6}(?:\.\d{1,2})?)", text)
        if budget and re.search(r"budget|afford|spend|under|max|less", text):
            pq.max_price = _money(budget.group(1))
    pq.mentions_budget = bool(re.search(r"budget|afford|cheap|inexpensive|spend", text))

    if "rose gold" in text:
        pq.color = "rose gold"
    else:
        for color in sorted(COLOR_WORDS):
            if re.search(rf"\b{color}\b", text):
                pq.color = "gray" if color == "grey" else color
                break

    for token in tokens:
        base = singular(token)
        if base in {"accessory"}:
            continue
        for candidate in [base, *SYNONYMS.get(base, [])]:
            for category in catalog.categories():
                if singular(candidate) == singular(category.lower()):
                    pq.category = category
                    break
            if pq.category:
                break
        if pq.category:
            break

    pq.asks_variants = bool(re.search(r"colou?rs?|sizes?|variants?|options|another|other|different", text))
    pq.asks_price = bool(re.search(r"price|cost|how\s+much|\$", text))
    pq.asks_stock = bool(re.search(r"stock|available|availability|sold\s+out|left|restock|have\b", text))
    pq.in_stock_only = bool(re.search(r"in\s+stock|available|availability", text))

    pq.product, exact = resolve_product(message, catalog)
    if pq.product is None and last_product_id and any(re.search(p, text) for p in FOLLOW_UP_PATTERNS):
        pq.product = catalog.get(last_product_id)
        pq.follow_up = pq.product is not None
    if pq.product is None and any(re.search(p, text) for p in FOLLOW_UP_PATTERNS[:1] + FOLLOW_UP_PATTERNS[2:]):
        pq.needs_clarification = True  # "this item" with nothing discussed yet

    color_tokens = set(COLOR_WORDS)
    pq.terms = [t for t in tokens if t not in _CONTROL_WORDS and t not in color_tokens
                and not re.fullmatch(r"\d+(\.\d+)?", t) and singular(t) not in _CONTROL_WORDS]
    if pq.category:
        category = pq.category.lower()
        pq.terms = [
            t for t in pq.terms
            if singular(t) != singular(category) and SYNONYMS.get(singular(t)) != [category]
        ]
    if pq.product is not None and not exact and not pq.follow_up and not is_strong_match(pq.product, pq.terms):
        pq.product = None  # e.g. "Zephyr Silk Gloves" must not resolve to the Silk Garden Scarf
    return pq


def resolve_product(message: str, catalog: CatalogService) -> tuple[Product | None, bool]:
    """Find a specific product named in the message.

    Returns (product, exact). ``exact`` is True for a full-name or ID match; a
    partial match on a distinctive name word (e.g. "Lumina") is not exact and
    is verified against the rest of the message by the caller.
    """
    mentioned = catalog.mentioned_products(message)
    if len(mentioned) == 1:
        return mentioned[0], True
    id_match = re.search(r"\b([A-Za-z]\d{3})\b", message)
    if id_match and catalog.get(id_match.group(1)):
        return catalog.get(id_match.group(1)), True

    distinctive: dict[str, list[Product]] = {}
    for product in catalog.products:
        for word in {singular(w) for w in tokenize(product.name)}:
            if word in _GENERIC_NAME_WORDS or word in COLOR_WORDS or word.isdigit():
                continue
            distinctive.setdefault(word, []).append(product)
    words = {singular(w) for w in tokenize(message)}
    candidates = {p.id: p for w in words for p in distinctive.get(w, []) if len(distinctive[w]) == 1}
    if len(candidates) == 1:
        return next(iter(candidates.values())), False
    return None, False


def _filters_for(pq: ProductQuery, limit: int = 5):
    from aura.catalog.service import SearchFilters

    return SearchFilters(
        query=pq.query, category=pq.category, color=pq.color, min_price=pq.min_price,
        max_price=pq.max_price, in_stock_only=pq.in_stock_only, limit=limit,
    )


def _money(raw: str) -> Decimal:
    return Decimal(raw.replace(",", ""))

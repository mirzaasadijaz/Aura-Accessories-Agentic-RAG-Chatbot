"""Deterministic responder used when no LLM is configured, the LLM fails, or an answer fails grounding checks.

Every sentence it produces is assembled from catalog records or retrieved
policy text, so it can never invent a price or a policy. It is also what the
offline evaluation measures.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from aura.agent.intents import Intent, ProductQuery, Route
from aura.catalog.models import Product, Variant, format_money
from aura.catalog.service import CatalogService, SearchFilters, is_strong_match
from aura.knowledge.store import KnowledgeBase, RetrievedChunk

AVAILABILITY_TEXT = {"in_stock": "in stock", "low_stock": "only a few left", "out_of_stock": "out of stock"}


@dataclass
class DraftAnswer:
    text: str
    product_ids: list[str] = field(default_factory=list)
    sources: list[dict] = field(default_factory=list)
    handoff_suggested: bool = False
    evidence: str = ""


def variant_stock_text(variant: Variant) -> str:
    if variant.stock == 0:
        return "out of stock"
    if variant.stock <= 3:
        return f"only {variant.stock} left"
    return "in stock"


class OfflineResponder:
    def __init__(self, catalog: CatalogService, knowledge: KnowledgeBase, store_name: str, assistant_name: str):
        self.catalog = catalog
        self.knowledge = knowledge
        self.store_name = store_name
        self.assistant_name = assistant_name

    def respond(self, message: str, route: Route) -> DraftAnswer:
        handler = {
            Intent.PRODUCT: self._product,
            Intent.RECOMMENDATION: self._recommendation,
            Intent.POLICY: self._policy,
            Intent.HANDOFF: self._handoff,
            Intent.ORDER_SUPPORT: self._order_support,
            Intent.GENERAL: self._general,
            Intent.GREETING: self._greeting,
            Intent.SMALLTALK: self._smalltalk,
            Intent.OUT_OF_SCOPE: self._out_of_scope,
            Intent.BLOCKED: self._blocked,
        }[route.intent]
        return handler(message, route.product_query)

    # --- products ---------------------------------------------------------
    def _product(self, message: str, pq: ProductQuery) -> DraftAnswer:
        if pq.product is not None:
            return self._product_detail(pq.product, pq)
        if pq.needs_clarification and not pq.terms and not pq.has_filters:
            return DraftAnswer(
                "Which product do you mean? Tell me its name (or paste it from the product page) and I'll check "
                "the colors, sizes and stock for you."
            )

        if not pq.terms and not pq.has_filters:
            if pq.mentions_budget:
                cheapest = self.catalog.search(SearchFilters(in_stock_only=True, limit=20))
                cheapest = sorted(cheapest, key=lambda p: p.price_min)[:4]
                return DraftAnswer(
                    "I'd be happy to help you shop within your budget. What's the most you'd like to spend? "
                    "In the meantime, here are some of our most affordable pieces that are in stock:\n"
                    + self._bullets(cheapest),
                    product_ids=[p.id for p in cheapest],
                )
            return self._catalog_overview()

        filters = SearchFilters(
            query=pq.query, category=pq.category, color=pq.color, min_price=pq.min_price,
            max_price=pq.max_price, in_stock_only=pq.in_stock_only, limit=6,
        )
        results = self.catalog.search(filters)
        if not results and pq.in_stock_only:
            unavailable = self.catalog.search(SearchFilters(**{**filters.__dict__, "in_stock_only": False}))
            if unavailable:
                names = ", ".join(f"**{p.name}**" for p in unavailable[:3])
                return DraftAnswer(
                    f"Sorry, {names} {'is' if len(unavailable) == 1 else 'are'} currently out of stock in the "
                    "options you asked about. Would you like me to suggest something similar, or connect you with our team?",
                    product_ids=[p.id for p in unavailable[:3]],
                )
        if not results:
            return self._no_products(pq)
        if pq.terms and not is_strong_match(results[0], pq.terms):
            return self._related_only(pq, results[:3])
        if len(results) == 1 and pq.terms:
            return self._product_detail(results[0], pq)

        intro = self._results_intro(pq, len(results))
        return DraftAnswer(intro + "\n" + self._bullets(results), product_ids=[p.id for p in results])

    def _recommendation(self, message: str, pq: ProductQuery) -> DraftAnswer:
        if pq.product is not None:
            return self._product_detail(pq.product, pq)
        filters = SearchFilters(
            query=pq.query, category=pq.category, color=pq.color, min_price=pq.min_price,
            max_price=pq.max_price, in_stock_only=True, limit=4,
        )
        results = self.catalog.search(filters)
        if not results and pq.query:
            results = self.catalog.search(SearchFilters(**{**filters.__dict__, "query": ""}))
        if not results:
            return self._no_products(pq)
        if not pq.query and not pq.has_filters:
            results = self._one_per_category()
        return DraftAnswer(
            "Here are a few in-stock ideas from our catalog:\n" + self._bullets(results)
            + "\nTell me a budget, color or occasion and I can narrow it down.",
            product_ids=[p.id for p in results],
        )

    def _product_detail(self, product: Product, pq: ProductQuery) -> DraftAnswer:
        lines = [f"**{product.name}** ({product.category}) is {product.price_label()} — "
                 f"{AVAILABILITY_TEXT[product.availability]}."]
        if pq.color:
            matching = [v for v in product.variants if v.color and pq.color in v.color.lower()]
            if not matching:
                colors = ", ".join(product.colors) or "one standard option"
                lines.append(f"It isn't available in {pq.color}. It comes in: {colors}.")
            else:
                status = "; ".join(f"{v.label} ({variant_stock_text(v)})" for v in matching)
                lines.append(f"Available in {pq.color}: {status}.")
        if len(product.variants) > 1:
            lines.append("Options:")
            for v in product.variants:
                lines.append(f"- {v.label} — {format_money(v.price, product.currency)} — {variant_stock_text(v)}")
        elif pq.asks_variants:
            lines.append(f"It currently comes in one option: {product.variants[0].label}.")
        if product.availability == "out_of_stock":
            lines.append("I can't promise a restock date, but our team can help if you'd like to be contacted.")
        return DraftAnswer("\n".join(lines), product_ids=[product.id])

    def _related_only(self, pq: ProductQuery, related: list[Product]) -> DraftAnswer:
        return DraftAnswer(
            f'I couldn\'t find "{pq.query}" in our catalog, so I don\'t want to guess about it. '
            "The closest related item" + (" is" if len(related) == 1 else "s are") + ":\n"
            + self._bullets(related)
            + "\nIf you were looking for something specific, our team can help.",
            product_ids=[p.id for p in related],
            handoff_suggested=True,
        )

    def _catalog_overview(self) -> DraftAnswer:
        in_stock = [p for p in self.catalog.products if p.total_stock > 0]
        categories = sorted({p.category for p in in_stock})
        sample = self._one_per_category()
        return DraftAnswer(
            f"We currently have {len(in_stock)} products in stock across {', '.join(categories)}. "
            "A few highlights:\n" + self._bullets(sample)
            + "\nAsk me about a category, color or budget to see more.",
            product_ids=[p.id for p in sample],
        )

    def _no_products(self, pq: ProductQuery) -> DraftAnswer:
        parts = []
        if pq.query:
            parts.append(f'"{pq.query}"')
        if pq.category:
            parts.append(pq.category.lower())
        if pq.color:
            parts.append(f"in {pq.color}")
        if pq.max_price is not None:
            parts.append(f"under {format_money(pq.max_price, 'USD')}")
        if pq.min_price is not None:
            parts.append(f"over {format_money(pq.min_price, 'USD')}")
        description = " ".join(parts) or "that"
        text = (f"I couldn't find any products matching {description} in our catalog, and I don't want to guess. "
                f"We carry {', '.join(self.catalog.categories())}.")
        product_ids: list[str] = []
        if pq.max_price is not None:
            cheapest = sorted((p for p in self.catalog.products if p.total_stock > 0), key=lambda p: p.price_min)
            if cheapest:
                text += f" Our most affordable in-stock item is **{cheapest[0].name}** at {cheapest[0].price_label()}."
                product_ids = [cheapest[0].id]
        text += " Would you like help finding something similar, or to contact our team?"
        return DraftAnswer(text, product_ids=product_ids, handoff_suggested=not product_ids)

    def _results_intro(self, pq: ProductQuery, count: int) -> str:
        bits = []
        if pq.category:
            bits.append(f"in {pq.category}")
        if pq.color:
            bits.append(f"available in {pq.color}")
        if pq.max_price is not None and pq.min_price is not None:
            bits.append(f"between {format_money(pq.min_price, 'USD')} and {format_money(pq.max_price, 'USD')}")
        elif pq.max_price is not None:
            bits.append(f"up to {format_money(pq.max_price, 'USD')}")
        elif pq.min_price is not None:
            bits.append(f"from {format_money(pq.min_price, 'USD')}")
        if pq.in_stock_only:
            bits.append("in stock")
        noun = "matching product" + ("s" if count != 1 else "")
        verb = "is" if count == 1 else "are"
        return f"Here {verb} {count} {noun}{' ' + ', '.join(bits) if bits else ''}:"

    def _one_per_category(self) -> list[Product]:
        picks: dict[str, Product] = {}
        for product in sorted(self.catalog.products, key=lambda p: (-p.total_stock, p.price_min)):
            if product.total_stock > 0 and product.category not in picks:
                picks[product.category] = product
        return list(picks.values())

    @staticmethod
    def _bullets(products: list[Product]) -> str:
        return "\n".join(
            f"- **{p.name}** — {p.price_label()} — {AVAILABILITY_TEXT[p.availability]}" for p in products
        )

    # --- policies ---------------------------------------------------------
    def _policy(self, message: str, pq: ProductQuery) -> DraftAnswer:
        hits = self.knowledge.search(message)
        if not hits:
            return DraftAnswer(
                "I don't have information about that in our store policies, and I'd rather not guess. "
                "Would you like me to connect you with our team?",
                handoff_suggested=True,
            )
        used = self._select_hits(hits)
        title = used[0].metadata.get("title", "store policy")
        body = "\n\n".join(self._strip_heading(h) for h in used)
        product_ids = [pq.product.id] if pq.product else []
        return DraftAnswer(
            f"Here's what our **{title}** says:\n{body}",
            product_ids=product_ids,
            sources=[h.source() for h in used],
            evidence="\n".join(h.text for h in used),
        )

    @staticmethod
    def _select_hits(hits: list[RetrievedChunk]) -> list[RetrievedChunk]:
        top = hits[0]
        used = [top]
        for hit in hits[1:2]:
            if hit.metadata.get("doc_id") == top.metadata.get("doc_id") and hit.score >= top.score * 0.9:
                used.append(hit)
        return used

    @staticmethod
    def _strip_heading(hit: RetrievedChunk) -> str:
        section = hit.metadata.get("section")
        body = hit.text.split("\n", 1)[1] if "\n" in hit.text else hit.text
        return f"*{section}*\n{body}" if section else body

    # --- other intents ------------------------------------------------------
    def _handoff(self, message: str, pq: ProductQuery) -> DraftAnswer:
        return DraftAnswer(
            "I can connect you with our customer care team. Use the short contact form below: you choose what to "
            "share, you can review the conversation summary first, and nothing is sent until you confirm.",
            handoff_suggested=True,
        )

    def _order_support(self, message: str, pq: ProductQuery) -> DraftAnswer:
        hits = self.knowledge.search("order tracking tracking link emailed when order ships", k=1)
        text = ("I can't look up, change or cancel individual orders from this chat. "
                "Our customer care team can help with your order: use the contact form below and include your order number.")
        sources = []
        if hits:
            text += "\n\n" + self._strip_heading(hits[0])
            sources = [hits[0].source()]
        return DraftAnswer(text, sources=sources, handoff_suggested=True,
                           evidence="\n".join(h.text for h in hits))

    def _general(self, message: str, pq: ProductQuery) -> DraftAnswer:
        hits = self.knowledge.search(message, k=2)
        if hits:
            used = self._select_hits(hits)
            return DraftAnswer(
                "\n\n".join(self._strip_heading(h) for h in used),
                sources=[h.source() for h in used],
                evidence="\n".join(h.text for h in used),
            )
        return self._greeting(message, pq)

    def _greeting(self, message: str, pq: ProductQuery) -> DraftAnswer:
        return DraftAnswer(
            f"Hello! I'm {self.assistant_name} for {self.store_name}. I can check product prices and availability, "
            "suggest items within your budget, and answer questions about shipping, returns, sizing and care. "
            "What can I help you with?"
        )

    def _smalltalk(self, message: str, pq: ProductQuery) -> DraftAnswer:
        return DraftAnswer("You're welcome! Let me know if there's anything else I can help you find.")

    def _out_of_scope(self, message: str, pq: ProductQuery) -> DraftAnswer:
        return DraftAnswer(
            f"Sorry, I can only help with questions about {self.store_name} products and store policies, so I can't "
            "answer that one. I can check prices and stock, suggest products, or explain shipping and returns."
        )

    def _blocked(self, message: str, pq: ProductQuery) -> DraftAnswer:
        return DraftAnswer(
            "I can't help with that request. I can help you find products or answer questions about shipping, "
            "returns and other store policies."
        )


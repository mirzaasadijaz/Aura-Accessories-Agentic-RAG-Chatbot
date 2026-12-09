"""LangChain tools exposed to the agent.

Each tool returns ``(content, artifact)``: the content is what the model reads,
the artifact is structured data (product IDs, sources) that the API attaches
to the response so product cards and source links never depend on model text.
Tools never raise; failures come back as a short ``TOOL_ERROR`` message.
"""

from __future__ import annotations

import json
import logging
from decimal import Decimal
from typing import Optional

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

from aura.catalog.models import Product
from aura.catalog.service import CatalogService, SearchFilters
from aura.knowledge.store import KnowledgeBase

logger = logging.getLogger("aura.tools")


class ProductSearchInput(BaseModel):
    query: str = Field("", description="Keywords such as 'leather crossbody' or 'gold earrings'. May be empty when only filters are used.")
    category: Optional[str] = Field(None, description="One of the store categories, e.g. Handbags, Footwear, Watches, Jewelry, Accessories.")
    max_price: Optional[float] = Field(None, description="Maximum price in the store currency.")
    min_price: Optional[float] = Field(None, description="Minimum price in the store currency.")
    color: Optional[str] = Field(None, description="Color filter, e.g. black, gold, tan.")
    in_stock_only: bool = Field(False, description="Only return products with stock available.")
    limit: int = Field(5, ge=1, le=10)


class ProductDetailInput(BaseModel):
    product: str = Field(..., description="Product ID (e.g. A101) or the product name.")


class PolicySearchInput(BaseModel):
    query: str = Field(..., description="The customer's policy question, e.g. 'return window for jewelry'.")


class HandoffInput(BaseModel):
    reason: str = Field(..., description="Short reason the customer needs a person, e.g. 'order damaged'.")


def product_facts(product: Product) -> dict:
    """Compact, model-friendly facts. Prices are strings copied from the catalog."""
    return {
        "id": product.id,
        "name": product.name,
        "category": product.category,
        "price": product.price_label(),
        "availability": product.availability,
        "variants": [
            {"option": v.label, "price": f"{v.price:.2f} {product.currency}", "in_stock": v.stock}
            for v in product.variants
        ],
        "description": product.description,
    }


def build_tools(catalog: CatalogService, knowledge: KnowledgeBase) -> list[BaseTool]:
    def search_products(
        query: str = "",
        category: Optional[str] = None,
        max_price: Optional[float] = None,
        min_price: Optional[float] = None,
        color: Optional[str] = None,
        in_stock_only: bool = False,
        limit: int = 5,
    ):
        try:
            results = catalog.search(
                SearchFilters(
                    query=query or "",
                    category=category,
                    max_price=Decimal(str(max_price)) if max_price is not None else None,
                    min_price=Decimal(str(min_price)) if min_price is not None else None,
                    color=color,
                    in_stock_only=in_stock_only,
                    limit=limit,
                )
            )
        except Exception as exc:
            logger.exception("search_products failed")
            return f"TOOL_ERROR: product search is temporarily unavailable ({type(exc).__name__}).", {"type": "error"}
        if not results:
            return (
                "NO_MATCHING_PRODUCTS: the catalog has no products matching these criteria. "
                f"Available categories: {', '.join(catalog.categories())}.",
                {"type": "products", "product_ids": []},
            )
        payload = json.dumps([product_facts(p) for p in results], ensure_ascii=False)
        return f"CATALOG_RESULTS ({len(results)}): {payload}", {"type": "products", "product_ids": [p.id for p in results]}

    def get_product_details(product: str):
        try:
            match = catalog.find(product)
        except Exception as exc:
            logger.exception("get_product_details failed")
            return f"TOOL_ERROR: product lookup is temporarily unavailable ({type(exc).__name__}).", {"type": "error"}
        if match is None:
            return (
                f"NOT_FOUND: no product matching {product[:80]!r} exists in the catalog. Do not guess details.",
                {"type": "products", "product_ids": []},
            )
        return (
            "CATALOG_RECORD: " + json.dumps(product_facts(match), ensure_ascii=False),
            {"type": "products", "product_ids": [match.id]},
        )

    def search_store_policies(query: str):
        try:
            hits = knowledge.search(query)
        except Exception as exc:
            logger.exception("search_store_policies failed")
            return f"TOOL_ERROR: policy search is temporarily unavailable ({type(exc).__name__}).", {"type": "error"}
        if not hits:
            return (
                "NO_RELEVANT_POLICY_FOUND: the store knowledge base does not cover this. Say you don't have that "
                "information and offer to connect the customer with the team.",
                {"type": "sources", "sources": [], "evidence": ""},
            )
        lines = []
        for i, hit in enumerate(hits, start=1):
            src = hit.source()
            lines.append(f"[{i}] ({src['title']} — {src['section']})\n{hit.text}")
        return (
            "POLICY_EXCERPTS:\n" + "\n\n".join(lines),
            {"type": "sources", "sources": [h.source() for h in hits], "evidence": "\n".join(h.text for h in hits)},
        )

    def list_categories():
        cats = catalog.categories()
        return f"CATEGORIES: {', '.join(cats)}", {"type": "categories", "categories": cats}

    def request_human_support(reason: str):
        return (
            "HANDOFF_OFFERED: the chat window will show the customer a consent-based contact form. Tell the customer "
            "they can use it to reach the team; nothing has been sent yet.",
            {"type": "handoff", "reason": reason[:200]},
        )

    return [
        StructuredTool.from_function(
            func=search_products, name="search_products", args_schema=ProductSearchInput,
            response_format="content_and_artifact",
            description="Search the store's product catalog by keywords and filters (category, price range, color, "
                        "stock). Use for availability, budgets, recommendations and listing products.",
        ),
        StructuredTool.from_function(
            func=get_product_details, name="get_product_details", args_schema=ProductDetailInput,
            response_format="content_and_artifact",
            description="Get the exact catalog record (price, variants, stock) for one product by ID or name.",
        ),
        StructuredTool.from_function(
            func=search_store_policies, name="search_store_policies", args_schema=PolicySearchInput,
            response_format="content_and_artifact",
            description="Search the store's own policies and FAQs: shipping, returns, exchanges, refunds, size guide, "
                        "product care, payments, warranty, contact hours.",
        ),
        StructuredTool.from_function(
            func=list_categories, name="list_categories", response_format="content_and_artifact",
            description="List the product categories the store sells.",
        ),
        StructuredTool.from_function(
            func=request_human_support, name="request_human_support", args_schema=HandoffInput,
            response_format="content_and_artifact",
            description="Offer the customer a contact form to reach a human team member. Use when the customer asks "
                        "for a person, has an order-specific problem, or when the answer is not in the store data.",
        ),
    ]

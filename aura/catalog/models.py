"""Typed product records. Every price and stock figure the assistant shows comes from here."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal, Optional

from pydantic import BaseModel, Field

Availability = Literal["in_stock", "low_stock", "out_of_stock"]
LOW_STOCK_THRESHOLD = 3


class Variant(BaseModel):
    sku: str
    color: Optional[str] = None
    size: Optional[str] = None
    price: Decimal = Field(ge=0)
    stock: int = Field(ge=0)

    @property
    def available(self) -> bool:
        return self.stock > 0

    @property
    def label(self) -> str:
        parts = [p for p in (self.color, self.size) if p]
        return " / ".join(parts) if parts else "Standard"


class Product(BaseModel):
    id: str
    name: str
    category: str
    description: str
    currency: str = "USD"
    product_url: Optional[str] = None
    image_url: Optional[str] = None
    tags: list[str] = Field(default_factory=list)
    variants: list[Variant]

    @property
    def price_min(self) -> Decimal:
        return min(v.price for v in self.variants)

    @property
    def price_max(self) -> Decimal:
        return max(v.price for v in self.variants)

    @property
    def total_stock(self) -> int:
        return sum(v.stock for v in self.variants)

    @property
    def availability(self) -> Availability:
        total = self.total_stock
        if total == 0:
            return "out_of_stock"
        if total <= LOW_STOCK_THRESHOLD:
            return "low_stock"
        return "in_stock"

    @property
    def colors(self) -> list[str]:
        return _unique(v.color for v in self.variants)

    @property
    def sizes(self) -> list[str]:
        return _unique(v.size for v in self.variants)

    def price_label(self) -> str:
        low, high = self.price_min, self.price_max
        if low == high:
            return format_money(low, self.currency)
        return f"{format_money(low, self.currency)} – {format_money(high, self.currency)}"

    def to_public_dict(self) -> dict:
        """Serializable view used by the API, product cards and tools."""
        return {
            "id": self.id,
            "name": self.name,
            "category": self.category,
            "description": self.description,
            "currency": self.currency,
            "price_min": str(self.price_min),
            "price_max": str(self.price_max),
            "price_label": self.price_label(),
            "availability": self.availability,
            "total_stock": self.total_stock,
            "colors": self.colors,
            "sizes": self.sizes,
            "product_url": self.product_url,
            "image_url": self.image_url,
            "tags": self.tags,
            "variants": [
                {
                    "sku": v.sku,
                    "color": v.color,
                    "size": v.size,
                    "price": str(v.price),
                    "stock": v.stock,
                    "available": v.available,
                }
                for v in self.variants
            ],
        }


CURRENCY_SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£", "PKR": "Rs ", "CAD": "CA$", "AUD": "A$"}


def format_money(amount: Decimal, currency: str) -> str:
    symbol = CURRENCY_SYMBOLS.get(currency)
    value = f"{amount:,.2f}"
    return f"{symbol}{value}" if symbol else f"{value} {currency}"


def _unique(values) -> list[str]:
    seen: list[str] = []
    for value in values:
        if value and value not in seen:
            seen.append(value)
    return seen

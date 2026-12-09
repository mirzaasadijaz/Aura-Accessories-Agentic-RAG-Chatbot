"""Catalog loading, validation and normalization.

The ``CatalogProvider`` protocol is the seam for future integrations: a
WooCommerce or Shopify provider only needs to return ``list[Product]``. Only
the CSV and JSON providers below are implemented and tested.

CSV format (one row per variant, similar to a Shopify product export):

    product_id,sku,name,category,description,price,currency,stock,color,size,product_url,image_url,tags
"""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterable, Protocol

from aura.catalog.models import Product, Variant

REQUIRED_COLUMNS = ("product_id", "sku", "name", "category", "description", "price", "currency", "stock")
OPTIONAL_COLUMNS = ("color", "size", "product_url", "image_url", "tags")
PRODUCT_LEVEL_FIELDS = ("name", "category", "description", "currency", "product_url", "image_url")

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_MAX_FIELD_LENGTH = {"name": 120, "category": 60, "description": 1000, "tags": 300}


class CatalogError(ValueError):
    """Raised when a catalog cannot be loaded at all."""


@dataclass
class ValidationReport:
    products: list[Product] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    rows_read: int = 0

    @property
    def ok(self) -> bool:
        return not self.errors and bool(self.products)

    def summary(self) -> dict:
        return {
            "ok": self.ok,
            "rows_read": self.rows_read,
            "products": len(self.products),
            "variants": sum(len(p.variants) for p in self.products),
            "categories": sorted({p.category for p in self.products}),
            "errors": self.errors[:50],
            "warnings": self.warnings[:50],
        }


class CatalogProvider(Protocol):
    """Anything that can produce validated products (CSV, JSON, or a future store API)."""

    def load(self) -> ValidationReport: ...


# ---------------------------------------------------------------------------
# Normalization helpers
# ---------------------------------------------------------------------------

def parse_price(raw: str) -> Decimal:
    """Accept "245", "245.00", "$245.00" or "1,250.50" and return a 2-decimal Decimal."""
    cleaned = re.sub(r"[^\d.\-]", "", str(raw or ""))
    if cleaned in {"", ".", "-"}:
        raise ValueError(f"missing or invalid price {raw!r}")
    try:
        value = Decimal(cleaned).quantize(Decimal("0.01"))
    except InvalidOperation as exc:
        raise ValueError(f"invalid price {raw!r}") from exc
    if value < 0:
        raise ValueError(f"negative price {raw!r}")
    return value


def parse_stock(raw: str) -> int:
    text = str(raw or "").strip()
    if not re.fullmatch(r"\d+", text):
        raise ValueError(f"stock must be a non-negative whole number, got {raw!r}")
    return int(text)


def normalize_url(raw: str | None) -> str | None:
    value = (raw or "").strip()
    if not value:
        return None
    if value.startswith("/") and not value.startswith("//"):
        return value
    if re.match(r"^https?://", value, re.IGNORECASE):
        return value
    raise ValueError(f"URL must start with http(s):// or '/', got {value!r}")


def _clean(value) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _title(value: str) -> str:
    return " ".join(word[:1].upper() + word[1:] for word in value.split())


# ---------------------------------------------------------------------------
# Row-based validation shared by the CSV and JSON providers
# ---------------------------------------------------------------------------

def build_products(rows: Iterable[dict], source: str = "catalog") -> ValidationReport:
    report = ValidationReport()
    grouped: dict[str, dict] = {}
    seen_skus: set[str] = set()

    for index, raw_row in enumerate(rows, start=2):  # row 1 is the CSV header
        report.rows_read += 1
        row = {str(k).strip().lower(): v for k, v in raw_row.items() if k is not None}
        where = f"{source} row {index}"

        missing = [col for col in REQUIRED_COLUMNS if not _clean(row.get(col))]
        if missing:
            report.errors.append(f"{where}: missing required field(s): {', '.join(missing)}")
            continue

        product_id = _clean(row["product_id"])
        sku = _clean(row["sku"])
        if not _ID_RE.match(product_id):
            report.errors.append(f"{where}: invalid product_id {product_id!r}")
            continue
        if not _ID_RE.match(sku):
            report.errors.append(f"{where}: invalid sku {sku!r}")
            continue
        if sku in seen_skus:
            report.errors.append(f"{where}: duplicate sku {sku!r}")
            continue

        try:
            price = parse_price(row["price"])
            stock = parse_stock(row["stock"])
            product_url = normalize_url(row.get("product_url"))
            image_url = normalize_url(row.get("image_url"))
        except ValueError as exc:
            report.errors.append(f"{where}: {exc}")
            continue

        currency = _clean(row["currency"]).upper()
        if not _CURRENCY_RE.match(currency):
            report.errors.append(f"{where}: currency must be a 3-letter ISO code, got {currency!r}")
            continue

        fields = {
            "name": _clean(row["name"]),
            "category": _title(_clean(row["category"])),
            "description": _clean(row["description"]),
            "currency": currency,
            "product_url": product_url,
            "image_url": image_url,
        }
        too_long = [k for k, limit in _MAX_FIELD_LENGTH.items() if len(_clean(row.get(k))) > limit]
        if too_long:
            report.errors.append(f"{where}: field(s) too long: {', '.join(too_long)}")
            continue

        tags = [t.strip().lower() for t in re.split(r"[|;,]", _clean(row.get("tags"))) if t.strip()]
        variant = Variant(
            sku=sku,
            color=_title(_clean(row.get("color"))) or None,
            size=_clean(row.get("size")) or None,
            price=price,
            stock=stock,
        )

        entry = grouped.get(product_id)
        if entry is None:
            grouped[product_id] = {"fields": fields, "tags": tags, "variants": [variant], "row": index}
        else:
            conflicts = [f for f in PRODUCT_LEVEL_FIELDS if fields[f] != entry["fields"][f] and fields[f]]
            if conflicts:
                report.errors.append(
                    f"{where}: product {product_id} has conflicting {', '.join(conflicts)} "
                    f"compared with row {entry['row']}"
                )
                continue
            entry["variants"].append(variant)
            for tag in tags:
                if tag not in entry["tags"]:
                    entry["tags"].append(tag)
        seen_skus.add(sku)

    for product_id, entry in grouped.items():
        product = Product(id=product_id, tags=entry["tags"], variants=entry["variants"], **entry["fields"])
        if product.product_url is None:
            report.warnings.append(f"{product_id}: no product_url, product cards will not link anywhere")
        report.products.append(product)

    if report.rows_read == 0:
        report.errors.append(f"{source}: no product rows found")
    return report


class CsvCatalogProvider:
    def __init__(self, path: Path | None = None, content: str | None = None):
        if path is None and content is None:
            raise ValueError("Provide a path or CSV content")
        self.path = path
        self.content = content

    def load(self) -> ValidationReport:
        text = self.content if self.content is not None else _read_text(self.path)
        reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
        headers = [h.strip().lower() for h in (reader.fieldnames or [])]
        missing = [c for c in REQUIRED_COLUMNS if c not in headers]
        if missing:
            report = ValidationReport()
            report.errors.append(f"CSV header is missing required column(s): {', '.join(missing)}")
            return report
        return build_products(reader, source="CSV")


class JsonCatalogProvider:
    """JSON format: {"products": [{"product_id": ..., "variants": [{"sku": ..., ...}]}]}"""

    def __init__(self, path: Path | None = None, content: str | None = None):
        if path is None and content is None:
            raise ValueError("Provide a path or JSON content")
        self.path = path
        self.content = content

    def load(self) -> ValidationReport:
        text = self.content if self.content is not None else _read_text(self.path)
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            report = ValidationReport()
            report.errors.append(f"Invalid JSON: {exc.msg} (line {exc.lineno})")
            return report
        products = data.get("products") if isinstance(data, dict) else data
        if not isinstance(products, list):
            report = ValidationReport()
            report.errors.append('JSON must be a list of products or {"products": [...]}')
            return report
        return build_products(_flatten_json(products), source="JSON")


def _flatten_json(products: list) -> Iterable[dict]:
    for product in products:
        if not isinstance(product, dict):
            yield {}
            continue
        base = {k: v for k, v in product.items() if k != "variants"}
        if isinstance(base.get("tags"), list):
            base["tags"] = "|".join(map(str, base["tags"]))
        variants = product.get("variants") or [{}]
        for variant in variants:
            row = dict(base)
            row.update(variant if isinstance(variant, dict) else {})
            yield {k: "" if v is None else str(v) for k, v in row.items()}


def serialize_products(products: list[Product], fmt: str = "csv") -> str:
    """Write validated products back out in the normalized CSV (one row per variant) or JSON format."""
    if fmt == "json":
        return json.dumps({"products": [
            {
                "product_id": p.id, "name": p.name, "category": p.category, "description": p.description,
                "currency": p.currency, "product_url": p.product_url, "image_url": p.image_url, "tags": p.tags,
                "variants": [{"sku": v.sku, "color": v.color, "size": v.size, "price": str(v.price),
                              "stock": v.stock} for v in p.variants],
            }
            for p in products
        ]}, indent=2, ensure_ascii=False)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(REQUIRED_COLUMNS + OPTIONAL_COLUMNS)
    for p in products:
        for v in p.variants:
            writer.writerow([p.id, v.sku, p.name, p.category, p.description, f"{v.price:.2f}", p.currency, v.stock,
                             v.color or "", v.size or "", p.product_url or "", p.image_url or "", "|".join(p.tags)])
    return buffer.getvalue()


def provider_for(path: Path | None = None, content: str | None = None, filename: str = "") -> CatalogProvider:
    name = (filename or (path.name if path else "")).lower()
    if name.endswith(".json"):
        return JsonCatalogProvider(path=path, content=content)
    if name.endswith(".csv"):
        return CsvCatalogProvider(path=path, content=content)
    raise CatalogError("Catalog files must be .csv or .json")


def _read_text(path: Path | None) -> str:
    if path is None or not path.exists():
        raise CatalogError(f"Catalog file not found: {path}")
    return path.read_text(encoding="utf-8")

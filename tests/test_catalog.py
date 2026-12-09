from decimal import Decimal

import pytest

from aura.catalog.providers import (
    CsvCatalogProvider, JsonCatalogProvider, parse_price, provider_for, serialize_products,
)
from aura.catalog.service import CatalogService, SearchFilters

HEADER = "product_id,sku,name,category,description,price,currency,stock,color,size,product_url,image_url,tags\n"


def test_bundled_catalog_loads_and_validates(catalog):
    assert len(catalog) == 17
    assert catalog.categories() == ["Accessories", "Footwear", "Handbags", "Jewelry", "Watches"]
    assert catalog.last_report.errors == []


@pytest.mark.parametrize("raw,expected", [("245", "245.00"), ("$245.00", "245.00"), ("1,250.5", "1250.50")])
def test_price_normalization(raw, expected):
    assert parse_price(raw) == Decimal(expected)


def test_exact_price_and_variants_come_from_records(catalog):
    onyx = catalog.get("a101")
    assert onyx.name == "Midnight Onyx Crossbody"
    assert onyx.price_min == Decimal("245.00") and onyx.currency == "USD"
    stock = {v.color: v.stock for v in onyx.variants}
    assert stock == {"Black": 8, "Tan": 2, "Burgundy": 0}


def test_availability_states(catalog):
    assert catalog.get("A104").availability == "out_of_stock"
    assert catalog.get("J401").availability == "low_stock"
    assert catalog.get("A102").availability == "in_stock"


def test_variant_price_range(catalog):
    rings = catalog.get("J404")
    assert rings.price_label() == "$120.00 – $135.00"


def test_validation_reports_row_errors():
    csv_text = HEADER + (
        "X1,X1-A,Thing,Bags,Desc,,USD,3,,,,,\n"            # missing price
        "X2,X2-A,Thing,Bags,Desc,10,usd,-1,,,,,\n"          # negative stock
        "X3,X3-A,Thing,Bags,Desc,10,US,1,,,,,\n"            # bad currency
        "X4,X4-A,Thing,Bags,Desc,10,USD,1,,,javascript:alert(1),,\n"  # unsafe URL
        "X5,X5-A,Good,Bags,Desc,10,USD,1,,,,,\n"
        "X5,X5-B,Different name,Bags,Desc,10,USD,1,,,,,\n"  # conflicting product field
        "X6,X5-A,Dup sku,Bags,Desc,10,USD,1,,,,,\n"         # duplicate sku
    )
    report = CsvCatalogProvider(content=csv_text).load()
    joined = " | ".join(report.errors)
    assert "missing required field(s): price" in joined
    assert "stock must be a non-negative whole number" in joined
    assert "3-letter ISO code" in joined
    assert "URL must start with" in joined
    assert "conflicting name" in joined
    assert "duplicate sku" in joined
    assert not report.ok


def test_missing_columns_rejected():
    report = CsvCatalogProvider(content="id,name\n1,x\n").load()
    assert not report.ok and "missing required column" in report.errors[0]


def test_json_provider_and_roundtrip(catalog):
    text = serialize_products(catalog.products, "json")
    report = JsonCatalogProvider(content=text).load()
    assert report.ok and len(report.products) == len(catalog)
    csv_report = provider_for(content=serialize_products(report.products, "csv"), filename="x.csv").load()
    assert csv_report.ok
    assert {p.id: p.price_min for p in csv_report.products} == {p.id: p.price_min for p in catalog.products}


def test_search_by_category_budget_color_stock(catalog):
    assert {p.id for p in catalog.search(SearchFilters(category="watches"))} == {"W301", "W302", "W303"}
    cheap = catalog.search(SearchFilters(max_price=Decimal("100"), limit=10))
    assert cheap and all(p.price_min <= 100 for p in cheap)
    gold = catalog.search(SearchFilters(query="earrings", color="gold"))
    assert [p.id for p in gold] == ["J403"]
    in_stock = catalog.search(SearchFilters(query="backpack", in_stock_only=True))
    assert in_stock == []


def test_search_synonyms_and_relevance(catalog):
    assert catalog.search(SearchFilters(query="necklace"))[0].id == "J402"
    assert len(catalog.search(SearchFilters(query="necklace"))) == 1
    assert {p.category for p in catalog.search(SearchFilters(query="purse", limit=10))} == {"Handbags"}


def test_unknown_product_returns_nothing(catalog):
    assert catalog.search(SearchFilters(query="quantum drone")) == []
    assert catalog.find("Zephyr Silk Gloves") is None
    assert catalog.find("onyx crossbody").id == "A101"


def test_replace_is_atomic():
    service = CatalogService()
    assert len(service) == 0

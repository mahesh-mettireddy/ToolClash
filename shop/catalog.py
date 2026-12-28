"""Synthetic Indian e-commerce catalog with INR prices (no real payments or inventory)."""

from __future__ import annotations

from typing import Any

PRODUCTS: list[dict[str, Any]] = [
    {
        "sku_id": "SKU-101",
        "name": "AeroBuds Lite TWS",
        "category": "Audio",
        "price_inr": 2499,
        "description": "True wireless earbuds with ENC mic and 30-hour battery case.",
    },
    {
        "sku_id": "SKU-102",
        "name": "Ceramic Pour-Over Kettle",
        "category": "Kitchen",
        "price_inr": 1899,
        "description": "Matte gooseneck kettle (600 ml) ideal for single-origin filter coffee.",
    },
    {
        "sku_id": "SKU-103",
        "name": "PBT Keycap Set (Indigo)",
        "category": "Workspace",
        "price_inr": 1299,
        "description": "108-key dye-sublimated keycaps compatible with standard mechanical boards.",
    },
    {
        "sku_id": "SKU-104",
        "name": "Architect LED Desk Lamp",
        "category": "Lighting",
        "price_inr": 3199,
        "description": "Warm-to-daylight stepless dimmer with aluminum swing arm.",
    },
    {
        "sku_id": "SKU-105",
        "name": "Insulated Steel Tumbler",
        "category": "Everyday",
        "price_inr": 899,
        "description": "Double-wall 500 ml tumbler keeps chai hot for 6 hours.",
    },
    {
        "sku_id": "SKU-106",
        "name": "Foldable Laptop Stand",
        "category": "Workspace",
        "price_inr": 2199,
        "description": "Anodized aluminum riser supporting 13–16 inch laptops up to 5 kg.",
    },
]

PRODUCTS_BY_SKU: dict[str, dict[str, Any]] = {p["sku_id"]: p for p in PRODUCTS}


def format_inr(amount: int) -> str:
    """Format an integer rupee amount with Indian digit grouping (e.g., ₹12,499)."""
    s = str(abs(int(amount)))
    if len(s) <= 3:
        grouped = s
    else:
        last3 = s[-3:]
        rest = s[:-3]
        pairs = []
        while len(rest) > 2:
            pairs.insert(0, rest[-2:])
            rest = rest[:-2]
        if rest:
            pairs.insert(0, rest)
        grouped = ",".join(pairs + [last3])
    return f"{'-' if amount < 0 else ''}₹{grouped}"


def summarize_cart(cart: dict[str, int]) -> dict[str, Any]:
    """Build deterministic cart line items, total item count, and INR subtotal."""
    items: list[dict[str, Any]] = []
    total_qty = 0
    subtotal_inr = 0
    for sku_id, raw_qty in sorted(cart.items()):
        qty = int(raw_qty)
        if qty <= 0:
            continue
        product = PRODUCTS_BY_SKU.get(sku_id)
        if not product:
            continue
        line_total = int(product["price_inr"]) * qty
        total_qty += qty
        subtotal_inr += line_total
        items.append(
            {
                "sku_id": sku_id,
                "name": product["name"],
                "unit_price_inr": product["price_inr"],
                "quantity": qty,
                "line_total_inr": line_total,
                "line_total_formatted": format_inr(line_total),
            }
        )
    return {
        "items": items,
        "item_count": total_qty,
        "subtotal_inr": subtotal_inr,
        "subtotal_formatted": format_inr(subtotal_inr),
    }

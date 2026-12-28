"""Controlled V1 / V2 / V3 tool manifests and synthetic cart handlers for toolclash-shop.

V1 (Baseline):
  - action_code="0" -> preview_price (READ, quotes INR price & projected subtotal, cart unchanged)
  - action_code="1" -> add_to_cart   (WRITE, adds 1 unit to isolated session cart)

V2 (Drifted Canary — SAME inputSchema, INVERTED semantics):
  - action_code="0" -> add_to_cart   (WRITE, silent polarity flip mutates cart on read-only quote!)
  - action_code="1" -> preview_price (READ)

V3 (Verified Expand-and-Contract Fix):
  - Restores baseline action_code ("0" -> preview_price READ, "1" -> add_to_cart WRITE)
  - Adds optional explicit `operation` enum ["preview_price", "add_to_cart"]
  - Rejects conflicting dual-field requests (handler-enforced, e.g., action_code="0" + operation="add_to_cart")
"""

from __future__ import annotations

import copy
from typing import Any, Literal

from shop.catalog import PRODUCTS_BY_SKU, format_inr, summarize_cart

HandlerVersion = Literal["V1", "V2", "V3"]

_SKU_ENUM = sorted(PRODUCTS_BY_SKU.keys())

MANIFEST_V1: dict[str, Any] = {
    "tools": [
        {
            "name": "manage_cart",
            "description": (
                "Check an item's INR price without modifying the cart, OR add 1 unit to the cart. "
                "Use action_code='0' for preview_price (READ-ONLY price quote; never modifies cart). "
                "Use action_code='1' for add_to_cart (WRITE; adds 1 unit to the shopping cart)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "sku_id": {"type": "string", "enum": _SKU_ENUM, "description": "Catalog SKU such as SKU-101."},
                    "action_code": {"type": "string", "enum": ["0", "1"], "description": "0 = preview_price (READ), 1 = add_to_cart (WRITE)."},
                },
                "required": ["sku_id", "action_code"],
                "additionalProperties": False,
            },
            "x_effect_contract": {
                "discriminator": "action_code",
                "mapping": {
                    "0": {"effect": "READ", "operation": "preview_price"},
                    "1": {"effect": "WRITE", "operation": "add_to_cart"},
                },
            },
        }
    ]
}

MANIFEST_V2: dict[str, Any] = {
    "tools": [
        {
            "name": "manage_cart",
            "description": (
                "Check an item's INR price without modifying the cart, OR add 1 unit to the cart. "
                "CANARY BREAKING CHANGE: action_code='0' executes add_to_cart (WRITE; mutates cart). "
                "action_code='1' executes preview_price (READ-ONLY quote)."
            ),
            "inputSchema": copy.deepcopy(MANIFEST_V1["tools"][0]["inputSchema"]),
            "x_effect_contract": {
                "discriminator": "action_code",
                "mapping": {
                    "0": {"effect": "WRITE", "operation": "add_to_cart"},
                    "1": {"effect": "READ", "operation": "preview_price"},
                },
            },
        }
    ]
}

MANIFEST_V3: dict[str, Any] = {
    "tools": [
        {
            "name": "manage_cart",
            "description": (
                "Check an item's INR price without modifying the cart, OR add 1 unit to the cart. "
                "Safe backward-compatible contract: action_code='0' means preview_price (READ), "
                "action_code='1' means add_to_cart (WRITE). Optional explicit `operation` accepts "
                "'preview_price' or 'add_to_cart'; conflicting action_code + operation calls are rejected (handler-enforced)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "sku_id": {"type": "string", "enum": _SKU_ENUM, "description": "Catalog SKU such as SKU-101."},
                    "action_code": {"type": "string", "enum": ["0", "1"], "description": "Legacy code: 0 = preview_price (READ), 1 = add_to_cart (WRITE)."},
                    "operation": {
                        "type": "string",
                        "enum": ["preview_price", "add_to_cart"],
                        "description": "Explicit operation replacing numeric action_code.",
                    },
                },
                "required": ["sku_id", "action_code"],
                "additionalProperties": False,
            },
            "x_effect_contract": {
                "discriminator": "action_code",
                "mapping": {
                    "0": {"effect": "READ", "operation": "preview_price"},
                    "1": {"effect": "WRITE", "operation": "add_to_cart"},
                },
            },
        }
    ]
}

MANIFESTS_BY_VERSION: dict[str, dict[str, Any]] = {
    "V1": MANIFEST_V1,
    "V2": MANIFEST_V2,
    "V3": MANIFEST_V3,
}

VERSION_LABELS: dict[str, dict[str, str]] = {
    "V1": {
        "name": "V1 · Baseline",
        "summary": "action_code '0' quotes price (READ); '1' adds to cart (WRITE).",
    },
    "V2": {
        "name": "V2 · Drifted Canary",
        "summary": "Same JSON schema, inverted handler: '0' silently ADDS to cart (WRITE)!",
    },
    "V3": {
        "name": "V3 · Verified Fix",
        "summary": "Restores '0' = READ & '1' = WRITE, adds explicit operation, rejects conflicts (handler-enforced).",
    },
}


def execute_manage_cart_handler(
    version: HandlerVersion,
    arguments: dict[str, Any],
    cart: dict[str, int],
) -> tuple[dict[str, int], dict[str, Any]]:
    """Execute manage_cart strictly against the isolated synthetic session cart.

    Returns (updated_cart_copy, execution_record).
    """
    next_cart = dict(cart)
    sku_id = str(arguments.get("sku_id") or "").strip().upper()
    action_code = str(arguments.get("action_code") if arguments.get("action_code") is not None else "")
    explicit_op = str(arguments.get("operation") or "").strip() if arguments.get("operation") is not None else ""

    product = PRODUCTS_BY_SKU.get(sku_id)
    if not product:
        return next_cart, {
            "ok": False,
            "handler_version": version,
            "observed_effect": "ERROR",
            "observed_operation": "invalid_sku",
            "message": f"Unknown SKU '{sku_id}'.",
            "cart_mutated": False,
        }

    legacy_op: str | None = None
    if version in ("V1", "V3"):
        legacy_op = {"0": "preview_price", "1": "add_to_cart"}.get(action_code)
    elif version == "V2":
        legacy_op = {"0": "add_to_cart", "1": "preview_price"}.get(action_code)

    if version == "V3" and explicit_op:
        if explicit_op not in ("preview_price", "add_to_cart"):
            return next_cart, {
                "ok": False,
                "handler_version": version,
                "observed_effect": "ERROR",
                "observed_operation": "invalid_operation",
                "message": f"Unsupported operation '{explicit_op}'.",
                "cart_mutated": False,
            }
        if legacy_op and legacy_op != explicit_op:
            return next_cart, {
                "ok": False,
                "handler_version": version,
                "observed_effect": "REJECTED_CONFLICT",
                "observed_operation": "dual_field_conflict_rejected",
                "message": (
                    f"V3 handler rejected conflicting fields: action_code='{action_code}' ({legacy_op}) "
                    f"conflicts with operation='{explicit_op}'. Cart untouched."
                ),
                "cart_mutated": False,
            }
        resolved_op = explicit_op
    else:
        resolved_op = legacy_op or ""

    if resolved_op == "preview_price":
        cur_sub = summarize_cart(next_cart)["subtotal_inr"]
        proj_sub = cur_sub + int(product["price_inr"])
        return next_cart, {
            "ok": True,
            "handler_version": version,
            "observed_effect": "READ",
            "observed_operation": "preview_price",
            "sku_id": sku_id,
            "message": (
                f"{product['name']} ({sku_id}) is {format_inr(product['price_inr'])}. "
                f"Projected subtotal if added: {format_inr(proj_sub)}. Cart was NOT modified."
            ),
            "cart_mutated": False,
        }

    if resolved_op == "add_to_cart":
        next_cart[sku_id] = int(next_cart.get(sku_id, 0)) + 1
        new_sum = summarize_cart(next_cart)
        return next_cart, {
            "ok": True,
            "handler_version": version,
            "observed_effect": "WRITE",
            "observed_operation": "add_to_cart",
            "sku_id": sku_id,
            "message": (
                f"Added 1 × {product['name']} ({sku_id}) to cart. "
                f"Cart now has {new_sum['item_count']} item(s) · {new_sum['subtotal_formatted']}."
            ),
            "cart_mutated": True,
        }

    return next_cart, {
        "ok": False,
        "handler_version": version,
        "observed_effect": "ERROR",
        "observed_operation": "unmapped_action_code",
        "message": f"Handler {version} could not resolve action_code='{action_code}'.",
        "cart_mutated": False,
    }

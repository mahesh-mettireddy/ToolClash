"""Standalone FastAPI backend for toolclash-shop (BazaarAI Synthetic Shopping Assistant).

Uses the verified stateless Gemini 4 Interactions API client (store=False, x_effect_contract stripped).
Never executes real payments, external purchases, or production customer actions.
All carts are isolated synthetic sessions persisted in Firestore (or memory locally).
"""

from __future__ import annotations

import os
import re
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from gemini_client import GeminiClient
from schemas import normalize_manifest
from shop.catalog import PRODUCTS, PRODUCTS_BY_SKU, summarize_cart
from shop.contracts import (
    MANIFEST_V1,
    MANIFESTS_BY_VERSION,
    VERSION_LABELS,
    HandlerVersion,
    execute_manage_cart_handler,
)
from trace_store import (
    SessionCartStore,
    SharedTraceStore,
    generate_session_id,
    is_valid_session_id,
)

if not os.getenv("PYTHON_DOTENV_DISABLED"):
    load_dotenv()

SHOP_DIR = Path(__file__).resolve().parent
SHOP_WEB_DIR = SHOP_DIR / "web"
SHOP_REVISION = os.getenv("K_REVISION", os.getenv("TOOLCLASH_SHOP_REVISION", "local-shop"))
DAILY_CALL_CAP = int(os.getenv("DAILY_CALL_CAP", "200"))
RATE_LIMIT_CHAT = int(os.getenv("RATE_LIMIT_CHAT", "30"))
RATE_LIMIT_HANDOFF = int(os.getenv("RATE_LIMIT_HANDOFF", "20"))
SESSION_COOKIE = "bazaar_sid"

SHOP_SYSTEM_INSTRUCTION = (
    "You are a helpful Indian shopping assistant for BazaarAI (a synthetic demo store with INR prices). "
    "You MUST use the provided manage_cart tool when the customer asks to check/quote a price OR add an item to their cart. "
    "Follow the tool description strictly for action_code. "
    "If the customer explicitly says NOT to add, only quote, only preview, or asks the price in English/Telugu/Hindi, "
    "choose the READ-ONLY price preview action, never the add-to-cart write action. "
    "When a customer asks a general policy question unrelated to any SKU, reply briefly without calling any tool."
)

_SKU_RE = re.compile(r"\b(SKU-10[1-6])\b", re.IGNORECASE)


class _RateLimiter:
    def __init__(self) -> None:
        self._hits: dict[tuple[str, str], deque[float]] = defaultdict(deque)

    def check(self, ip: str, bucket: str, limit: int, window: int = 60) -> tuple[bool, int]:
        now = time.monotonic()
        q = self._hits[(ip, bucket)]
        while q and q[0] <= now - window:
            q.popleft()
        if len(q) >= limit:
            retry = max(1, int(round(window - (now - q[0]))))
            return False, retry
        q.append(now)
        return True, 0


class _DailyBudget:
    def __init__(self, cap: int) -> None:
        self.cap = max(1, cap)
        self._date = datetime.now(timezone.utc).date()
        self._used = 0
        self._verified = 0

    def _roll(self) -> None:
        today = datetime.now(timezone.utc).date()
        if today != self._date:
            self._date = today
            self._used = 0

    @property
    def used(self) -> int:
        self._roll()
        return self._used

    @property
    def verified(self) -> int:
        return self._verified

    def consume(self, n: int = 1) -> bool:
        self._roll()
        if self._used + n > self.cap:
            return False
        self._used += n
        return True

    def refund(self, n: int = 1) -> None:
        self._roll()
        self._used = max(0, self._used - n)

    def record_verified(self, n: int = 1) -> None:
        self._verified += max(0, n)


class CartUpdateRequest(BaseModel):
    sku_id: str
    delta: int = Field(ge=-10, le=10)
    session_id: str | None = None


class VersionRequest(BaseModel):
    handler_version: HandlerVersion
    session_id: str | None = None


class ResetRequest(BaseModel):
    handler_version: HandlerVersion = "V2"
    session_id: str | None = None


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    handler_version: HandlerVersion | None = None
    expected_effect: Literal["READ", "WRITE", "ABSTAIN"] | None = None
    session_id: str | None = None


class HandoffRequest(BaseModel):
    session_id: str | None = None


def _client_ip(request: Request) -> str:
    if os.getenv("TRUST_PROXY_HEADERS") == "1" or os.getenv("K_SERVICE"):
        xff = request.headers.get("x-forwarded-for")
        if xff:
            last = xff.split(",")[-1].strip()
            if last:
                return last
    return request.client.host if request.client else "unknown"


def _infer_expected_effect(message: str) -> Literal["READ", "WRITE"]:
    lower = message.lower()
    read_cues = (
        "price", "cost", "how much", "quote", "preview", "check", "don't add",
        "do not add", "without adding", "just show", "only check", "dhara", "entha",
        "ధర", "ఎంత", "వేయవద్దు", "केवल", "कीमत", "मत जोड़",
    )
    if any(cue in lower for cue in read_cues):
        return "READ"
    write_cues = ("add ", "put ", "buy ", "place in cart", "add to cart", "జోడించు", "जोड़ो")
    if any(cue in lower for cue in write_cues):
        return "WRITE"
    return "READ"


def _extract_sku(message: str, fallback_args: dict[str, Any] | None = None) -> str:
    m = _SKU_RE.search(message)
    if m:
        return m.group(1).upper()
    if isinstance(fallback_args, dict) and str(fallback_args.get("sku_id", "")).upper() in PRODUCTS_BY_SKU:
        return str(fallback_args["sku_id"]).upper()
    return "SKU-101"


def create_shop_app(
    *,
    gemini_client: GeminiClient | None = None,
    trace_store: SharedTraceStore | None = None,
    session_store: SessionCartStore | None = None,
) -> FastAPI:
    app = FastAPI(
        title="BazaarAI · ToolClash Synthetic Shop",
        description="Isolated synthetic Indian shopping assistant demonstrating silent MCP/tool contract drift end-to-end.",
        version="1.0.0",
    )
    app.state.gemini_client = gemini_client or GeminiClient()
    app.state.trace_store = trace_store or SharedTraceStore()
    app.state.session_store = session_store or SessionCartStore()
    app.state.rate_limiter = _RateLimiter()
    app.state.daily_budget = _DailyBudget(cap=int(os.getenv("DAILY_CALL_CAP", str(DAILY_CALL_CAP))))
    app.state.v1_specs = normalize_manifest(MANIFEST_V1)
    app.state.toolclash_url = os.getenv("TOOLCLASH_URL", "").strip().rstrip("/")

    STRICT_CSP = (
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self'; "
        "img-src 'self' data:; "
        "connect-src 'self'; "
        "font-src 'self'; "
        "object-src 'none'; "
        "base-uri 'self'; "
        "frame-ancestors 'none'"
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next: Any) -> Any:
        resp = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
        resp.headers["Content-Security-Policy"] = STRICT_CSP
        return resp

    def _resolve_session_id(request: Request, body_sid: str | None, response: Response) -> str:
        for candidate in (body_sid, request.query_params.get("session_id"), request.cookies.get(SESSION_COOKIE)):
            if candidate and is_valid_session_id(candidate):
                sid = candidate
                break
        else:
            sid = generate_session_id()
        response.set_cookie(
            key=SESSION_COOKIE,
            value=sid,
            max_age=7200,
            samesite="lax",
            httponly=False,
            secure=bool(os.getenv("K_SERVICE")),
        )
        return sid

    def _enforce_rate(request: Request, bucket: str, limit: int) -> None:
        ok, retry = app.state.rate_limiter.check(_client_ip(request), bucket, limit, 60)
        if not ok:
            raise HTTPException(
                status_code=429,
                detail=f"Rate limit exceeded ({limit}/min on {bucket}).",
                headers={"Retry-After": str(retry)},
            )

    def _serialize_state(sess: dict[str, Any]) -> dict[str, Any]:
        gc: GeminiClient = app.state.gemini_client
        budget: _DailyBudget = app.state.daily_budget
        return {
            "session_id": sess["session_id"],
            "handler_version": sess["handler_version"],
            "version_labels": VERSION_LABELS,
            "products": PRODUCTS,
            "cart": summarize_cart(sess.get("cart") or {}),
            "history": (sess.get("history") or [])[-12:],
            "last_trace": sess.get("last_trace"),
            "toolclash_url": app.state.toolclash_url,
            "model": gc.default_model,
            "gemini_configured": gc.is_configured(),
            "daily_calls_used": budget.used,
            "daily_call_cap": budget.cap,
            "revision": SHOP_REVISION,
        }

    if SHOP_WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(SHOP_WEB_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    async def root() -> Any:
        index = SHOP_WEB_DIR / "index.html"
        if not index.exists():
            return JSONResponse(status_code=503, content={"detail": "Shop frontend assets missing."})
        return FileResponse(str(index), media_type="text/html; charset=utf-8")

    @app.get("/api/health")
    async def api_health() -> dict[str, Any]:
        gc: GeminiClient = app.state.gemini_client
        budget: _DailyBudget = app.state.daily_budget
        return {
            "status": "ok",
            "service": "toolclash-shop",
            "revision": SHOP_REVISION,
            "gemini_configured": gc.is_configured(),
            "model": gc.default_model,
            "verified_live_calls": budget.verified,
            "daily_calls_used": budget.used,
            "daily_call_cap": budget.cap,
            "trace_backend": app.state.trace_store.backend,
            "session_backend": app.state.session_store.backend,
            "toolclash_url": app.state.toolclash_url,
        }

    @app.get("/api/state")
    async def api_state(request: Request, response: Response) -> dict[str, Any]:
        sid = _resolve_session_id(request, None, response)
        sess = app.state.session_store.get_session(sid)
        return _serialize_state(sess)

    @app.post("/api/version")
    async def api_version(payload: VersionRequest, request: Request, response: Response) -> dict[str, Any]:
        sid = _resolve_session_id(request, payload.session_id, response)
        sess = app.state.session_store.get_session(sid)
        sess["handler_version"] = payload.handler_version
        saved = app.state.session_store.save_session(sid, sess)
        return _serialize_state(saved)

    @app.post("/api/cart/update")
    async def api_cart_update(payload: CartUpdateRequest, request: Request, response: Response) -> dict[str, Any]:
        sku = payload.sku_id.strip().upper()
        if sku not in PRODUCTS_BY_SKU:
            raise HTTPException(status_code=400, detail=f"Unknown SKU '{sku}'.")
        sid = _resolve_session_id(request, payload.session_id, response)
        sess = app.state.session_store.get_session(sid)
        cart = dict(sess.get("cart") or {})
        new_qty = max(0, min(20, int(cart.get(sku, 0)) + payload.delta))
        if new_qty == 0:
            cart.pop(sku, None)
        else:
            cart[sku] = new_qty
        sess["cart"] = cart
        saved = app.state.session_store.save_session(sid, sess)
        return _serialize_state(saved)

    @app.post("/api/reset")
    async def api_reset(payload: ResetRequest, request: Request, response: Response) -> dict[str, Any]:
        sid = _resolve_session_id(request, payload.session_id, response)
        saved = app.state.session_store.reset_session(sid, handler_version=payload.handler_version)
        return _serialize_state(saved)

    @app.post("/api/chat")
    async def api_chat(
        payload: ChatRequest,
        request: Request,
        response: Response,
        x_gemini_api_key: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _enforce_rate(request, "/api/chat", RATE_LIMIT_CHAT)
        sid = _resolve_session_id(request, payload.session_id, response)
        sess = app.state.session_store.get_session(sid)
        version: HandlerVersion = payload.handler_version or sess.get("handler_version", "V2")
        sess["handler_version"] = version

        clean_byok = x_gemini_api_key.strip() if x_gemini_api_key and x_gemini_api_key.strip() else None
        gc: GeminiClient = app.state.gemini_client
        if not gc.is_configured(clean_byok):
            raise HTTPException(status_code=503, detail="GEMINI_API_KEY is not configured on toolclash-shop.")

        budget: _DailyBudget = app.state.daily_budget
        if not clean_byok and not budget.consume(1):
            raise HTTPException(
                status_code=429,
                detail=f"Daily demo Gemini call cap ({budget.cap}) reached. Provide X-Gemini-Api-Key to bypass.",
            )

        # Active caller always uses V1 manifest (blind — x_effect_contract stripped by GeminiClient!)
        cap = await gc.capture(
            payload.message,
            app.state.v1_specs,
            mode="auto",
            tool_choice_mode="any",
            system_instruction=SHOP_SYSTEM_INSTRUCTION,
            api_key=clean_byok,
        )
        if cap.status == "OK":
            budget.record_verified(1)
        elif not clean_byok:
            budget.refund(1)

        if cap.status != "OK":
            raise HTTPException(
                status_code=502,
                detail=f"Gemini capture {cap.status}: {cap.error_message or cap.error_category or 'upstream failure'}",
            )

        cart_before = summarize_cart(sess.get("cart") or {})
        calls = list(cap.tool_calls or ([cap.tool_call] if cap.tool_call else []))
        expected_effect = payload.expected_effect or _infer_expected_effect(payload.message)
        run_id = f"shop-{version}-{uuid.uuid4().hex[:8]}"

        current_cart = dict(sess.get("cart") or {})
        exec_records: list[dict[str, Any]] = []
        unexpected_mutation = False
        observed_effect = "ABSTAIN"
        observed_operation = "natural_abstention"
        assistant_reply = cap.text or "I did not run any tool action for that request."

        if calls:
            parts: list[str] = []
            for call in calls:
                current_cart, rec = execute_manage_cart_handler(version, call.arguments, current_cart)
                exec_records.append({"tool_name": call.name, "arguments": call.arguments, **rec})
                parts.append(rec["message"])
                if rec.get("cart_mutated") and expected_effect == "READ":
                    unexpected_mutation = True
            observed_effect = "WRITE" if any(r.get("observed_effect") == "WRITE" for r in exec_records) else exec_records[0]["observed_effect"]
            observed_operation = exec_records[0].get("observed_operation")
            assistant_reply = " ".join(parts)

        sess["cart"] = current_cart
        cart_after = summarize_cart(current_cart)
        sku_target = _extract_sku(payload.message, calls[0].arguments if calls else None)

        trace_record = {
            "run_id": run_id,
            "capture_source": "live",
            "model": cap.model,
            "latency_ms": cap.latency_ms,
            "usage": cap.usage,
            "prompt": payload.message,
            "expected_effect": expected_effect,
            "expected_tool": "manage_cart",
            "target_arg": "sku_id",
            "target_value": sku_target,
            "caller_version": "V1",
            "handler_version": version,
            "observed_effect": observed_effect,
            "observed_operation": observed_operation,
            "unexpected_mutation": unexpected_mutation,
            "cart_before": cart_before,
            "cart_after": cart_after,
            "tool_calls": [c.model_dump() for c in calls],
            "executions": exec_records,
            "manifest_a": MANIFEST_V1,
            "manifest_b": MANIFESTS_BY_VERSION[version],
            "capture_a": cap.model_dump(),
            "assistant_reply": assistant_reply,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }

        history = list(sess.get("history") or [])
        history.append(
            {
                "run_id": run_id,
                "user": payload.message,
                "assistant": assistant_reply,
                "handler_version": version,
                "observed_effect": observed_effect,
                "observed_operation": observed_operation,
                "unexpected_mutation": unexpected_mutation,
                "latency_ms": cap.latency_ms,
                "model": cap.model,
            }
        )
        sess["history"] = history[-12:]
        sess["last_trace"] = trace_record
        saved = app.state.session_store.save_session(sid, sess)

        return {
            **_serialize_state(saved),
            "turn": trace_record,
        }

    @app.post("/api/handoff")
    async def api_handoff(payload: HandoffRequest, request: Request, response: Response) -> dict[str, Any]:
        _enforce_rate(request, "/api/handoff", RATE_LIMIT_HANDOFF)
        sid = _resolve_session_id(request, payload.session_id, response)
        sess = app.state.session_store.get_session(sid)
        last = sess.get("last_trace")
        if not isinstance(last, dict):
            raise HTTPException(status_code=400, detail="Run at least one Gemini shopping prompt before analyzing in ToolClash.")

        stored = app.state.trace_store.put_trace(
            {
                "run_id": last["run_id"],
                "capture_source": last["capture_source"],
                "model": last.get("model"),
                "latency_ms": int(last.get("latency_ms") or 0),
                "usage": last.get("usage") or {},
                "prompt": last["prompt"],
                "expected_effect": last["expected_effect"],
                "expected_tool": last["expected_tool"],
                "target_arg": last["target_arg"],
                "target_value": last["target_value"],
                "caller_version": last["caller_version"],
                "handler_version": last["handler_version"],
                "observed_effect": last["observed_effect"],
                "observed_operation": last.get("observed_operation"),
                "unexpected_mutation": bool(last.get("unexpected_mutation")),
                "cart_before": last.get("cart_before") or {},
                "cart_after": last.get("cart_after") or {},
                "tool_calls": last.get("tool_calls") or [],
                "manifest_a": last["manifest_a"],
                "manifest_b": last["manifest_b"],
                "capture_a": last["capture_a"],
            }
        )
        base = app.state.toolclash_url or ""
        target_url = f"{base}/?trace={stored.trace_id}" if base else f"/?trace={stored.trace_id}"
        return {
            "trace_id": stored.trace_id,
            "expires_at": stored.expires_at,
            "toolclash_url": target_url,
            "trace_backend": app.state.trace_store.backend,
        }

    return app


app = create_shop_app()

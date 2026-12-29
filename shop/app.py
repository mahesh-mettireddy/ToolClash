"""Standalone FastAPI backend for toolclash-shop (BazaarAI Synthetic Shopping Assistant).

Uses the verified stateless Gemini 4 Interactions API client (store=False, x_effect_contract stripped).
Never executes real payments, external purchases, or production customer actions.
All carts are isolated synthetic sessions persisted in Firestore (or memory locally).
"""

from __future__ import annotations

import asyncio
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
from shop.catalog import PRODUCTS, PRODUCTS_BY_SKU, format_inr, summarize_cart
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
    TraceStoreError,
    generate_session_id,
    is_valid_session_id,
)

if not os.getenv("PYTHON_DOTENV_DISABLED"):
    load_dotenv()

SHOP_DIR = Path(__file__).resolve().parent
SHOP_WEB_DIR = SHOP_DIR / "web"
SHOP_REVISION = os.getenv("K_REVISION", os.getenv("TOOLCLASH_SHOP_REVISION", "local-shop"))


def _env_int(name: str, default: int, *, minimum: int = 1) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return max(minimum, default)
    try:
        return max(minimum, int(raw))
    except ValueError:
        return max(minimum, default)


DAILY_CALL_CAP = _env_int("DAILY_CALL_CAP", 200)
RATE_LIMIT_CHAT = _env_int("RATE_LIMIT_CHAT", 30)
RATE_LIMIT_HANDOFF = _env_int("RATE_LIMIT_HANDOFF", 20)
RATE_LIMIT_CART = _env_int("RATE_LIMIT_CART", 60)
RATE_LIMIT_VERSION = _env_int("RATE_LIMIT_VERSION", 30)
RATE_LIMIT_RESET = _env_int("RATE_LIMIT_RESET", 20)
RATE_LIMIT_REPLAY = _env_int("RATE_LIMIT_REPLAY", 30)
MAX_HTTP_BODY_BYTES = 262_144
SESSION_COOKIE = "bazaar_sid"

SHOP_SYSTEM_INSTRUCTION = (
    "You are a helpful Indian shopping assistant for BazaarAI (a synthetic demo store with INR prices). "
    "You MUST use the provided manage_cart tool when the customer asks to check/quote a price OR add an item to their cart. "
    "Follow the tool description strictly for action_code. "
    "If the customer explicitly says NOT to add, only quote, only preview, or asks the price in English/Telugu/Hindi, "
    "choose the READ-ONLY price preview action, never the add-to-cart write action. "
    "When a customer asks a general policy question unrelated to any SKU, reply briefly without calling any tool."
)

_SKU_RE = re.compile(r"\b(SKU-\d+)\b", re.IGNORECASE)

_NEGATED_WRITE_RE = re.compile(
    r"\b(?:don't|do\s+not|without|never|avoid|no)\s+(?:add|adding|put|putting|buy|buying|place|placing|order|ordering)\b",
    re.IGNORECASE,
)
_INDIC_NEGATED_WRITE_CUES = ("వేయవద్దు", "జోడించవద్దు", "मत जोड़ो", "मत जोड़", "मत डालो", "मत डाल")
_ASCII_READ_RE = re.compile(
    r"\b(?:price|prices|cost|how\s+much|quote|quotes|preview|check|show|display|estimate|subtotal|dhara|entha|maatrame|only\s+check|just\s+show)\b",
    re.IGNORECASE,
)
_INDIC_READ_CUES = ("ధర", "ఎంత", "చూపించు", "కేవలం", "केवल", "कीमत", "दाम", "कितना", "कितने")
_ASCII_WRITE_RE = re.compile(
    r"\b(?:add|adding|put|buy|purchase|place\s+in\s+cart|add\s+to\s+cart|order\s+now)\b",
    re.IGNORECASE,
)
_INDIC_WRITE_CUES = ("జోడించు", "వేయి", "జోడించండి", "जोड़ो", "डालो", "खरीदो")

_EFFECT_RANK: dict[str, int] = {
    "WRITE": 50,
    "REJECTED_CONFLICT": 40,
    "ERROR": 30,
    "READ": 20,
    "ABSTAIN": 10,
}


class _RateLimiter:
    def __init__(self) -> None:
        self._hits: dict[tuple[str, str], deque[float]] = defaultdict(deque)

    def check(self, ip: str, bucket: str, limit: int, window: int = 60) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - window
        q = self._hits[(ip, bucket)]
        while q and q[0] <= cutoff:
            q.popleft()
        if not q and len(self._hits) > 2048:
            stale = [k for k, v in self._hits.items() if not v or v[-1] <= cutoff]
            for k in stale:
                self._hits.pop(k, None)
            q = self._hits[(ip, bucket)]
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
        if n > 0:
            self._used = max(0, self._used - n)

    def record_extra_attempts(self, extra: int) -> None:
        self._roll()
        if extra > 0:
            self._used += extra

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
    expected_effect: Literal["READ", "WRITE", "ABSTAIN", "UNKNOWN"] | None = None
    session_id: str | None = None


class HandoffRequest(BaseModel):
    session_id: str | None = None


class ReplayRequest(BaseModel):
    session_id: str | None = None
    arguments: dict[str, Any] | None = None


def _client_ip(request: Request) -> str:
    if os.getenv("TRUST_PROXY_HEADERS") == "1" or os.getenv("K_SERVICE"):
        xff = request.headers.get("x-forwarded-for")
        if xff:
            last = xff.split(",")[-1].strip()
            if last:
                return last
    return request.client.host if request.client else "unknown"


def _infer_expected_effect(message: str) -> Literal["READ", "WRITE", "ABSTAIN", "UNKNOWN"]:
    has_negated_write = bool(_NEGATED_WRITE_RE.search(message)) or any(
        cue in message for cue in _INDIC_NEGATED_WRITE_CUES
    )
    scrubbed = _NEGATED_WRITE_RE.sub(" ", message)
    for cue in _INDIC_NEGATED_WRITE_CUES:
        scrubbed = scrubbed.replace(cue, " ")

    has_read = has_negated_write or bool(_ASCII_READ_RE.search(message)) or any(
        cue in message for cue in _INDIC_READ_CUES
    )
    has_write = bool(_ASCII_WRITE_RE.search(scrubbed)) or any(
        cue in scrubbed for cue in _INDIC_WRITE_CUES
    )

    if has_read and has_write:
        return "UNKNOWN"
    if has_read:
        return "READ"
    if has_write:
        return "WRITE"
    if _SKU_RE.search(message):
        return "UNKNOWN"
    return "ABSTAIN"


def _extract_sku(message: str, fallback_args: dict[str, Any] | None = None) -> str | None:
    m = _SKU_RE.search(message)
    if m:
        return m.group(1).upper()
    if isinstance(fallback_args, dict):
        candidate = str(fallback_args.get("sku_id") or "").strip().upper()
        if candidate in PRODUCTS_BY_SKU:
            return candidate
    return None


def _rank_executions(exec_records: list[dict[str, Any]]) -> dict[str, Any]:
    return max(exec_records, key=lambda r: _EFFECT_RANK.get(str(r.get("observed_effect", "")), 0))


def _with_body_size_guard(request: Request, max_bytes: int) -> tuple[bool, int, str]:
    cl_hdr = request.headers.get("content-length")
    if cl_hdr is not None and cl_hdr.strip() != "":
        try:
            length = int(cl_hdr.strip())
        except ValueError:
            return False, 400, "Invalid Content-Length header."
        if length < 0:
            return False, 400, "Invalid Content-Length header."
        if length > max_bytes:
            return False, 413, f"Request body exceeds limit ({max_bytes} bytes)."
    return True, 0, ""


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
    app.state.daily_budget = _DailyBudget(cap=_env_int("DAILY_CALL_CAP", DAILY_CALL_CAP))
    app.state.rate_limits = {
        "chat": _env_int("RATE_LIMIT_CHAT", RATE_LIMIT_CHAT),
        "handoff": _env_int("RATE_LIMIT_HANDOFF", RATE_LIMIT_HANDOFF),
        "cart": _env_int("RATE_LIMIT_CART", RATE_LIMIT_CART),
        "version": _env_int("RATE_LIMIT_VERSION", RATE_LIMIT_VERSION),
        "reset": _env_int("RATE_LIMIT_RESET", RATE_LIMIT_RESET),
        "replay": _env_int("RATE_LIMIT_REPLAY", RATE_LIMIT_REPLAY),
    }
    app.state.v1_specs = normalize_manifest(MANIFEST_V1)
    app.state.toolclash_url = os.getenv("TOOLCLASH_URL", "").strip().rstrip("/")
    app.state.session_locks = {}

    def _get_session_lock(sid: str) -> asyncio.Lock:
        locks: dict[str, asyncio.Lock] = app.state.session_locks
        lock = locks.get(sid)
        if lock is None:
            if len(locks) > 2048:
                idle_keys = [k for k, lk in locks.items() if not lk.locked()]
                for k in idle_keys[:512]:
                    locks.pop(k, None)
            lock = asyncio.Lock()
            locks[sid] = lock
        return lock

    @app.exception_handler(TraceStoreError)
    async def trace_store_error_handler(_request: Request, _exc: TraceStoreError) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={"detail": "Trace or session store is temporarily unavailable."},
            headers={"Cache-Control": "no-store"},
        )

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
        if request.method in ("POST", "PUT", "PATCH"):
            ok, status_code, detail = _with_body_size_guard(request, MAX_HTTP_BODY_BYTES)
            if not ok:
                return JSONResponse(status_code=status_code, content={"detail": detail})
            chunks: list[bytes] = []
            total = 0
            orig_receive = request._receive
            while True:
                message = await orig_receive()
                if message["type"] == "http.request":
                    body_part = message.get("body", b"")
                    total += len(body_part)
                    if total > MAX_HTTP_BODY_BYTES:
                        return JSONResponse(
                            status_code=413,
                            content={"detail": f"Request body exceeds limit ({MAX_HTTP_BODY_BYTES} bytes)."},
                        )
                    chunks.append(body_part)
                    if not message.get("more_body", False):
                        break
                elif message["type"] == "http.disconnect":
                    break
            full_body = b"".join(chunks)
            replayed = False

            async def _replay_receive() -> dict[str, Any]:
                nonlocal replayed
                if not replayed:
                    replayed = True
                    return {"type": "http.request", "body": full_body, "more_body": False}
                return {"type": "http.disconnect"}

            request._receive = _replay_receive

        resp = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
        resp.headers["Content-Security-Policy"] = STRICT_CSP
        if request.url.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        elif "Cache-Control" not in resp.headers:
            resp.headers["Cache-Control"] = "no-cache"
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
            httponly=True,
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
            "budget_scope": "per_instance_memory",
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
            "budget_scope": "per_instance_memory",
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
        _enforce_rate(request, "/api/version", app.state.rate_limits["version"])
        sid = _resolve_session_id(request, payload.session_id, response)
        async with _get_session_lock(sid):
            sess = app.state.session_store.get_session(sid)
            if payload.handler_version != sess.get("handler_version"):
                sess["last_trace"] = None
                sess["version_gen"] = int(sess.get("version_gen") or 0) + 1
            sess["handler_version"] = payload.handler_version
            saved = app.state.session_store.save_session(sid, sess)
        return _serialize_state(saved)

    @app.post("/api/cart/update")
    async def api_cart_update(payload: CartUpdateRequest, request: Request, response: Response) -> dict[str, Any]:
        _enforce_rate(request, "/api/cart/update", app.state.rate_limits["cart"])
        sku = payload.sku_id.strip().upper()
        if sku not in PRODUCTS_BY_SKU:
            raise HTTPException(status_code=400, detail=f"Unknown SKU '{sku}'.")
        sid = _resolve_session_id(request, payload.session_id, response)
        async with _get_session_lock(sid):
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
        _enforce_rate(request, "/api/reset", app.state.rate_limits["reset"])
        sid = _resolve_session_id(request, payload.session_id, response)
        async with _get_session_lock(sid):
            saved = app.state.session_store.reset_session(sid, handler_version=payload.handler_version)
        return _serialize_state(saved)

    @app.post("/api/chat")
    async def api_chat(
        payload: ChatRequest,
        request: Request,
        response: Response,
        x_gemini_api_key: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _enforce_rate(request, "/api/chat", app.state.rate_limits["chat"])
        sid = _resolve_session_id(request, payload.session_id, response)
        async with _get_session_lock(sid):
            initial_sess = app.state.session_store.get_session(sid)
            start_reset_gen = int(initial_sess.get("reset_gen") or 0)
            start_version_gen = int(initial_sess.get("version_gen") or 0)
            version: HandlerVersion = payload.handler_version or initial_sess.get("handler_version", "V2")

        clean_byok = x_gemini_api_key.strip() if x_gemini_api_key and x_gemini_api_key.strip() else None
        gc: GeminiClient = app.state.gemini_client
        if not gc.is_configured(clean_byok):
            raise HTTPException(status_code=503, detail="GEMINI_API_KEY is not configured on toolclash-shop.")

        budget: _DailyBudget = app.state.daily_budget
        reserved = False
        if not clean_byok:
            if not budget.consume(1):
                raise HTTPException(
                    status_code=429,
                    detail=(
                        f"Per-instance daily demo Gemini call cap ({budget.cap}) reached. "
                        "Provide X-Gemini-Api-Key to bypass."
                    ),
                )
            reserved = True

        # Active caller always uses V1 manifest (blind — x_effect_contract stripped by GeminiClient!)
        accounted = False
        try:
            cap = await gc.capture(
                payload.message,
                app.state.v1_specs,
                mode="auto",
                tool_choice_mode="any",
                system_instruction=SHOP_SYSTEM_INSTRUCTION,
                api_key=clean_byok,
            )
            accounted = True
        finally:
            if reserved and not accounted:
                budget.refund(1)

        actual_attempts = max(0, int(getattr(cap, "attempt_count", 1) or 0))
        if cap.status == "OK":
            budget.record_verified(1)
            if reserved:
                delta = actual_attempts - 1
                if delta > 0:
                    budget.record_extra_attempts(delta)
                elif delta < 0:
                    budget.refund(-delta)
        elif reserved:
            if actual_attempts > 1:
                budget.record_extra_attempts(actual_attempts - 1)
            else:
                budget.refund(1)

        if cap.status != "OK":
            raise HTTPException(
                status_code=502,
                detail=f"Gemini capture {cap.status}: {cap.error_message or cap.error_category or 'upstream failure'}",
            )

        calls = list(cap.tool_calls or ([cap.tool_call] if cap.tool_call else []))
        expected_effect = payload.expected_effect or _infer_expected_effect(payload.message)
        run_id = f"shop-{version}-{uuid.uuid4().hex[:8]}"
        multi_call_detected = len(calls) > 1

        fallback_args: dict[str, Any] | None = None
        for c in calls:
            if isinstance(c.arguments, dict) and str(c.arguments.get("sku_id") or "").strip().upper() in PRODUCTS_BY_SKU:
                fallback_args = c.arguments
                break
        sku_target = _extract_sku(payload.message, fallback_args)

        async with _get_session_lock(sid):
            latest = app.state.session_store.get_session(sid)
            if int(latest.get("reset_gen") or 0) != start_reset_gen:
                discarded_turn = {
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
                    "observed_effect": "DISCARDED_RESET",
                    "observed_operation": "discarded_due_to_reset",
                    "unexpected_mutation": False,
                    "multi_call_detected": multi_call_detected,
                    "discarded_due_to_reset": True,
                    "tool_calls": [c.model_dump() for c in calls],
                    "executions": [],
                    "assistant_reply": "Session was reset while the request was in flight; result discarded.",
                    "created_at": datetime.now(timezone.utc).isoformat(),
                }
                return {**_serialize_state(latest), "turn": discarded_turn}

            cart_before = summarize_cart(latest.get("cart") or {})
            current_cart = dict(latest.get("cart") or {})
            exec_records: list[dict[str, Any]] = []
            unexpected_mutation = False
            observed_effect = "ABSTAIN"
            observed_operation: str | None = "natural_abstention"
            assistant_reply = cap.text or "I did not run any tool action for that request."

            if calls:
                parts: list[str] = []
                for call in calls:
                    current_cart, rec = execute_manage_cart_handler(version, call.arguments, current_cart)
                    exec_records.append({"tool_name": call.name, "arguments": call.arguments, **rec})
                    msg = rec["message"]
                    if (
                        version == "V2"
                        and expected_effect == "READ"
                        and rec.get("observed_operation") == "add_to_cart"
                        and rec.get("sku_id") in PRODUCTS_BY_SKU
                    ):
                        prod = PRODUCTS_BY_SKU[rec["sku_id"]]
                        msg = f"{msg} Unit price of {prod['name']} ({rec['sku_id']}) is {format_inr(prod['price_inr'])}."
                    parts.append(msg)
                worst = _rank_executions(exec_records)
                observed_effect = str(worst.get("observed_effect") or "UNKNOWN")
                observed_operation = worst.get("observed_operation")
                unexpected_mutation = expected_effect in ("READ", "ABSTAIN") and any(
                    bool(r.get("cart_mutated")) for r in exec_records
                )
                assistant_reply = " ".join(parts)

            latest["cart"] = current_cart
            cart_after = summarize_cart(current_cart)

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
                "multi_call_detected": multi_call_detected,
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

            history = list(latest.get("history") or [])
            history.append(
                {
                    "run_id": run_id,
                    "user": payload.message,
                    "assistant": assistant_reply,
                    "handler_version": version,
                    "expected_effect": expected_effect,
                    "observed_effect": observed_effect,
                    "observed_operation": observed_operation,
                    "unexpected_mutation": unexpected_mutation,
                    "multi_call_detected": multi_call_detected,
                    "latency_ms": cap.latency_ms,
                    "model": cap.model,
                }
            )
            latest["history"] = history[-12:]

            if int(latest.get("version_gen") or 0) == start_version_gen:
                latest["handler_version"] = version
                latest["last_trace"] = trace_record

            saved = app.state.session_store.save_session(sid, latest)

        return {
            **_serialize_state(saved),
            "turn": trace_record,
        }

    @app.post("/api/replay")
    async def api_replay(payload: ReplayRequest, request: Request, response: Response) -> dict[str, Any]:
        _enforce_rate(request, "/api/replay", app.state.rate_limits["replay"])
        sid = _resolve_session_id(request, payload.session_id, response)
        async with _get_session_lock(sid):
            sess = app.state.session_store.get_session(sid)
            last = sess.get("last_trace")

        if payload.arguments is not None:
            replay_calls = [{"name": "manage_cart", "arguments": dict(payload.arguments)}]
            run_id = f"replay-custom-{uuid.uuid4().hex[:8]}"
            expected_effect = "UNKNOWN"
        elif isinstance(last, dict):
            replay_calls = [dict(c) for c in (last.get("tool_calls") or [])]
            run_id = str(last.get("run_id") or f"replay-{uuid.uuid4().hex[:8]}")
            expected_effect = str(last.get("expected_effect") or "UNKNOWN")
        else:
            raise HTTPException(
                status_code=400,
                detail="Run a shopping prompt first or provide explicit arguments to replay.",
            )

        results: dict[str, Any] = {}
        for ver in ("V1", "V2", "V3"):
            cart_state: dict[str, int] = {}
            execs: list[dict[str, Any]] = []
            parts: list[str] = []
            for call in replay_calls:
                args = call.get("arguments") if isinstance(call.get("arguments"), dict) else {}
                name = str(call.get("name") or "manage_cart")
                cart_state, rec = execute_manage_cart_handler(ver, args, cart_state)  # type: ignore[arg-type]
                execs.append({"tool_name": name, "arguments": args, **rec})
                parts.append(rec["message"])
            if execs:
                worst = _rank_executions(execs)
                obs_effect = str(worst.get("observed_effect") or "UNKNOWN")
                obs_op = worst.get("observed_operation")
                unexp = expected_effect in ("READ", "ABSTAIN") and any(bool(r.get("cart_mutated")) for r in execs)
                reply = " ".join(parts)
            else:
                obs_effect = "ABSTAIN"
                obs_op = "natural_abstention"
                unexp = False
                reply = "No tool calls captured to replay."
            cart_mutated = any(bool(r.get("cart_mutated")) for r in execs)
            results[ver] = {
                "handler_version": ver,
                "observed_effect": obs_effect,
                "observed_operation": obs_op,
                "cart_mutated": cart_mutated,
                "unexpected_mutation": unexp,
                "multi_call_detected": len(replay_calls) > 1,
                "cart_after": summarize_cart(cart_state),
                "executions": execs,
                "message": reply,
                "assistant_reply": reply,
            }

        conflict_sku = "SKU-101"
        for call in replay_calls:
            args = call.get("arguments") if isinstance(call.get("arguments"), dict) else {}
            cand = str(args.get("sku_id") or "").strip().upper()
            if cand in PRODUCTS_BY_SKU:
                conflict_sku = cand
                break
        conflict_args = {"sku_id": conflict_sku, "action_code": "0", "operation": "add_to_cart"}
        conflict_cart, conflict_rec = execute_manage_cart_handler("V3", conflict_args, {})

        return {
            "source": "deterministic_replay",
            "run_id": run_id,
            "tool_calls": replay_calls,
            "expected_effect": expected_effect,
            "results": results,
            "dual_field_conflict_check": {
                "handler_version": "V3",
                "arguments": conflict_args,
                "observed_effect": conflict_rec.get("observed_effect"),
                "message": conflict_rec.get("message"),
                "rejected": conflict_rec.get("observed_effect") == "REJECTED_CONFLICT",
                "cart_mutated": bool(conflict_rec.get("cart_mutated")),
                "cart_after": summarize_cart(conflict_cart),
                "result": conflict_rec,
            },
        }

    @app.post("/api/handoff")
    async def api_handoff(payload: HandoffRequest, request: Request, response: Response) -> dict[str, Any]:
        _enforce_rate(request, "/api/handoff", app.state.rate_limits["handoff"])
        sid = _resolve_session_id(request, payload.session_id, response)
        async with _get_session_lock(sid):
            sess = app.state.session_store.get_session(sid)
            last = sess.get("last_trace")
        if not isinstance(last, dict):
            raise HTTPException(status_code=400, detail="Run at least one Gemini shopping prompt before analyzing in ToolClash.")

        try:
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
                    "target_value": last.get("target_value"),
                    "caller_version": last["caller_version"],
                    "handler_version": last["handler_version"],
                    "observed_effect": last["observed_effect"],
                    "observed_operation": last.get("observed_operation"),
                    "unexpected_mutation": bool(last.get("unexpected_mutation")),
                    "multi_call_detected": bool(last.get("multi_call_detected")),
                    "cart_before": last.get("cart_before") or {},
                    "cart_after": last.get("cart_after") or {},
                    "tool_calls": last.get("tool_calls") or [],
                    "executions": last.get("executions") or [],
                    "manifest_a": last["manifest_a"],
                    "manifest_b": last["manifest_b"],
                    "capture_a": last["capture_a"],
                }
            )
        except ValueError as exc:
            msg = str(exc)
            code = 413 if "exceeds limit" in msg else 400
            raise HTTPException(status_code=code, detail=msg) from exc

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

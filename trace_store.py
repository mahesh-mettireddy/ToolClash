"""Shared opaque short-lived trace & session-cart store for ToolClash and toolclash-shop.

Backends:
  - TRACE_STORE_BACKEND=firestore (default on Cloud Run when K_SERVICE is set)
  - TRACE_STORE_BACKEND=memory    (default locally and in unit tests)

Security guarantees:
  - Opaque 128-bit URL-safe trace IDs matching ^[A-Za-z0-9_-]{16,64}$
  - Strict Pydantic v2 validation on both write and read
  - Server-side TTL expiration (default 30 min traces, 2 h session carts)
  - Never stores API keys or real customer/payment data
"""

from __future__ import annotations

import copy
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

TRACE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{12,64}$")

DEFAULT_TRACE_TTL_SECONDS = 1800
DEFAULT_SESSION_TTL_SECONDS = 7200
TRACE_COLLECTION = "toolclash_handoff_traces"
SESSION_COLLECTION = "toolclash_shop_sessions"


def generate_trace_id() -> str:
    return secrets.token_urlsafe(18)


def generate_session_id() -> str:
    return secrets.token_urlsafe(16)


def is_valid_trace_id(trace_id: str) -> bool:
    return bool(isinstance(trace_id, str) and TRACE_ID_RE.match(trace_id))


def is_valid_session_id(session_id: str) -> bool:
    return bool(isinstance(session_id, str) and SESSION_ID_RE.match(session_id))


class HandoffTracePayload(BaseModel):
    schema_version: Literal["toolclash.handoff.v1"] = "toolclash.handoff.v1"
    trace_id: str
    source_app: str = "toolclash-shop"
    created_at: str
    expires_at: str
    run_id: str
    capture_source: Literal["live", "authored_fixture"] = "live"
    model: str | None = None
    latency_ms: int = 0
    usage: dict[str, int] = Field(default_factory=dict)
    prompt: str
    expected_effect: Literal["READ", "WRITE", "ABSTAIN"] = "READ"
    expected_tool: str = "manage_cart"
    target_arg: str = "sku_id"
    target_value: str
    caller_version: Literal["V1", "V2", "V3"] = "V1"
    handler_version: Literal["V1", "V2", "V3"]
    observed_effect: str
    observed_operation: str | None = None
    unexpected_mutation: bool = False
    cart_before: dict[str, Any] = Field(default_factory=dict)
    cart_after: dict[str, Any] = Field(default_factory=dict)
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    manifest_a: dict[str, Any]
    manifest_b: dict[str, Any]
    capture_a: dict[str, Any]


def _default_backend() -> str:
    explicit = os.getenv("TRACE_STORE_BACKEND", "").strip().lower()
    if explicit in ("firestore", "memory"):
        return explicit
    return "firestore" if os.getenv("K_SERVICE") else "memory"


def _parse_iso(ts: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


class _FirestoreHolder:
    def __init__(self) -> None:
        self._client: Any = None

    def get(self) -> Any:
        if self._client is None:
            from google.cloud import firestore  # type: ignore[import-untyped]

            self._client = firestore.Client()
        return self._client


class SharedTraceStore:
    """Short-lived opaque trace handoff store supporting Firestore or in-memory backends."""

    def __init__(self, backend: str | None = None, ttl_seconds: int = DEFAULT_TRACE_TTL_SECONDS) -> None:
        self.backend = (backend or _default_backend()).lower()
        self.ttl_seconds = ttl_seconds
        self._memory: dict[str, tuple[float, dict[str, Any]]] = {}
        self._fs = _FirestoreHolder()

    def _prune_memory(self) -> None:
        now = time.time()
        expired = [k for k, (exp, _) in self._memory.items() if exp <= now]
        for k in expired:
            self._memory.pop(k, None)

    def put_trace(self, data: dict[str, Any]) -> HandoffTracePayload:
        now = datetime.now(timezone.utc)
        exp = now + timedelta(seconds=self.ttl_seconds)
        trace_id = data.get("trace_id") or generate_trace_id()
        if not is_valid_trace_id(trace_id):
            raise ValueError("Invalid trace_id format.")
        record = HandoffTracePayload.model_validate(
            {
                **data,
                "trace_id": trace_id,
                "created_at": data.get("created_at") or now.isoformat(),
                "expires_at": exp.isoformat(),
            }
        )
        dumped = record.model_dump()
        if self.backend == "firestore":
            db = self._fs.get()
            db.collection(TRACE_COLLECTION).document(trace_id).set(
                {**dumped, "_expires_epoch": exp.timestamp()}
            )
        else:
            self._prune_memory()
            self._memory[trace_id] = (exp.timestamp(), copy.deepcopy(dumped))
        return record

    def get_trace(self, trace_id: str) -> HandoffTracePayload | None:
        if not is_valid_trace_id(trace_id):
            return None
        now = datetime.now(timezone.utc)
        raw: dict[str, Any] | None = None
        if self.backend == "firestore":
            db = self._fs.get()
            snap = db.collection(TRACE_COLLECTION).document(trace_id).get()
            if not snap.exists:
                return None
            raw = snap.to_dict() or {}
        else:
            self._prune_memory()
            entry = self._memory.get(trace_id)
            if not entry:
                return None
            exp_ts, payload = entry
            if exp_ts <= time.time():
                self._memory.pop(trace_id, None)
                return None
            raw = copy.deepcopy(payload)

        if not isinstance(raw, dict):
            return None
        exp_dt = _parse_iso(str(raw.get("expires_at") or ""))
        if exp_dt is None or exp_dt <= now:
            if self.backend == "firestore":
                try:
                    self._fs.get().collection(TRACE_COLLECTION).document(trace_id).delete()
                except Exception:
                    pass
            return None
        raw.pop("_expires_epoch", None)
        return HandoffTracePayload.model_validate(raw)


class SessionCartStore:
    """Session-isolated synthetic shopping cart & handler state store."""

    def __init__(self, backend: str | None = None, ttl_seconds: int = DEFAULT_SESSION_TTL_SECONDS) -> None:
        self.backend = (backend or _default_backend()).lower()
        self.ttl_seconds = ttl_seconds
        self._memory: dict[str, tuple[float, dict[str, Any]]] = {}
        self._fs = _FirestoreHolder()

    def _default_state(self, session_id: str) -> dict[str, Any]:
        return {
            "session_id": session_id,
            "handler_version": "V2",
            "cart": {},
            "history": [],
            "last_trace": None,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

    def _prune_memory(self) -> None:
        now = time.time()
        expired = [k for k, (exp, _) in self._memory.items() if exp <= now]
        for k in expired:
            self._memory.pop(k, None)

    def get_session(self, session_id: str) -> dict[str, Any]:
        if not is_valid_session_id(session_id):
            raise ValueError("Invalid session_id format.")
        if self.backend == "firestore":
            snap = self._fs.get().collection(SESSION_COLLECTION).document(session_id).get()
            if not snap.exists:
                return self._default_state(session_id)
            raw = snap.to_dict() or {}
            exp_epoch = float(raw.get("_expires_epoch") or 0)
            if exp_epoch and exp_epoch <= time.time():
                return self._default_state(session_id)
            raw.pop("_expires_epoch", None)
            return {**self._default_state(session_id), **raw}
        self._prune_memory()
        entry = self._memory.get(session_id)
        if not entry:
            return self._default_state(session_id)
        return copy.deepcopy(entry[1])

    def save_session(self, session_id: str, data: dict[str, Any]) -> dict[str, Any]:
        if not is_valid_session_id(session_id):
            raise ValueError("Invalid session_id format.")
        state = {
            **self._default_state(session_id),
            **copy.deepcopy(data),
            "session_id": session_id,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        exp_ts = time.time() + self.ttl_seconds
        if self.backend == "firestore":
            self._fs.get().collection(SESSION_COLLECTION).document(session_id).set(
                {**state, "_expires_epoch": exp_ts}
            )
        else:
            self._prune_memory()
            self._memory[session_id] = (exp_ts, copy.deepcopy(state))
        return state

    def reset_session(self, session_id: str, handler_version: str = "V2") -> dict[str, Any]:
        fresh = self._default_state(session_id)
        if handler_version in ("V1", "V2", "V3"):
            fresh["handler_version"] = handler_version
        return self.save_session(session_id, fresh)

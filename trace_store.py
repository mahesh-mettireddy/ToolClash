"""Shared opaque short-lived trace & session-cart store for ToolClash and toolclash-shop.

Backends:
  - TRACE_STORE_BACKEND=firestore (default on Cloud Run when K_SERVICE is set)
  - TRACE_STORE_BACKEND=memory    (default locally and in unit tests)

Security guarantees:
  - Opaque 144-bit URL-safe trace IDs matching ^[A-Za-z0-9_-]{16,64}$
  - Strict Pydantic v2 validation on both write and read
  - Server-side TTL expiration (default 30 min traces, 2 h session carts)
  - Bounded in-memory LRU eviction and <900 KiB payload cap before Firestore writes
  - Never stores API keys or real customer/payment data
"""

from __future__ import annotations

import copy
import json
import logging
import os
import re
import secrets
import threading
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

logger = logging.getLogger(__name__)

TRACE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{12,64}$")

DEFAULT_TRACE_TTL_SECONDS = 1800
DEFAULT_SESSION_TTL_SECONDS = 7200
DEFAULT_MAX_MEMORY_ENTRIES = 1000
MAX_TRACE_PAYLOAD_BYTES = 900 * 1024  # 900 KiB safety cap below Firestore 1 MiB limit
TRACE_COLLECTION = "toolclash_handoff_traces"
SESSION_COLLECTION = "toolclash_shop_sessions"
VALID_BACKENDS = ("firestore", "memory")


class TraceStoreError(RuntimeError):
    """Raised when the backing trace or session store fails or is unavailable."""


def generate_trace_id() -> str:
    # 18 random bytes -> 144-bit entropy, 24 URL-safe base64 characters.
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
    capture_source: Literal["live", "authored_fixture", "deterministic", "unknown"] = "live"
    model: str | None = None
    latency_ms: int = 0
    usage: dict[str, int] = Field(default_factory=dict)
    prompt: str
    expected_effect: Literal["READ", "WRITE", "ABSTAIN", "UNKNOWN"] = "READ"
    expected_tool: str = "manage_cart"
    target_arg: str = "sku_id"
    target_value: str | int | float | bool | None = None
    caller_version: Literal["V1", "V2", "V3"] = "V1"
    handler_version: Literal["V1", "V2", "V3"]
    observed_effect: str
    observed_operation: str | None = None
    unexpected_mutation: bool = False
    multi_call_detected: bool = False
    cart_before: dict[str, Any] = Field(default_factory=dict)
    cart_after: dict[str, Any] = Field(default_factory=dict)
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    executions: list[dict[str, Any]] = Field(default_factory=list)
    manifest_a: dict[str, Any]
    manifest_b: dict[str, Any]
    capture_a: dict[str, Any]


def _default_backend() -> str:
    explicit = os.getenv("TRACE_STORE_BACKEND", "").strip().lower()
    if explicit:
        if explicit not in VALID_BACKENDS:
            raise ValueError(f"Unsupported TRACE_STORE_BACKEND '{explicit}'. Must be one of {VALID_BACKENDS}.")
        return explicit
    return "firestore" if os.getenv("K_SERVICE") else "memory"


def _validate_config(backend: str | None, ttl_seconds: int) -> tuple[str, int]:
    resolved = (backend.strip().lower() if isinstance(backend, str) and backend.strip() else _default_backend())
    if resolved not in VALID_BACKENDS:
        raise ValueError(f"Unsupported trace store backend '{resolved}'. Must be one of {VALID_BACKENDS}.")
    if not isinstance(ttl_seconds, int) or isinstance(ttl_seconds, bool) or ttl_seconds <= 0:
        raise ValueError(f"ttl_seconds must be a positive integer, got {ttl_seconds!r}.")
    return resolved, ttl_seconds


def _parse_iso(ts: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _parse_expires_epoch(raw_value: Any) -> float | None:
    if raw_value is None or isinstance(raw_value, bool):
        return None
    try:
        val = float(raw_value)
    except (TypeError, ValueError):
        return None
    if val <= 0 or val != val:  # NaN or non-positive
        return None
    return val


class _FirestoreHolder:
    def __init__(self) -> None:
        self._client: Any = None
        self._lock = threading.Lock()

    def get(self) -> Any:
        if self._client is None:
            with self._lock:
                if self._client is None:
                    try:
                        from google.cloud import firestore  # type: ignore[import-untyped]

                        self._client = firestore.Client()
                    except Exception as exc:
                        raise TraceStoreError(f"Failed to initialize Firestore client: {type(exc).__name__}") from exc
        return self._client


class SharedTraceStore:
    """Short-lived opaque trace handoff store supporting Firestore or in-memory backends."""

    def __init__(
        self,
        backend: str | None = None,
        ttl_seconds: int = DEFAULT_TRACE_TTL_SECONDS,
        max_entries: int = DEFAULT_MAX_MEMORY_ENTRIES,
    ) -> None:
        self.backend, self.ttl_seconds = _validate_config(backend, ttl_seconds)
        self.max_entries = max(1, int(max_entries))
        self._memory: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
        self._lock = threading.Lock()
        self._fs = _FirestoreHolder()

    def _prune_memory_locked(self) -> None:
        now = time.time()
        expired = [k for k, (exp, _) in self._memory.items() if exp <= now]
        for k in expired:
            self._memory.pop(k, None)
        while len(self._memory) > self.max_entries:
            self._memory.popitem(last=False)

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
        serialized_size = len(json.dumps(dumped, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        if serialized_size >= MAX_TRACE_PAYLOAD_BYTES:
            raise ValueError(
                f"Trace payload size ({serialized_size} bytes) exceeds limit ({MAX_TRACE_PAYLOAD_BYTES} bytes)."
            )
        if self.backend == "firestore":
            try:
                db = self._fs.get()
                db.collection(TRACE_COLLECTION).document(trace_id).set(
                    {**dumped, "_expires_epoch": exp.timestamp()}
                )
            except TraceStoreError:
                raise
            except Exception as exc:
                logger.warning("Firestore put_trace failed for %s: %s", trace_id, type(exc).__name__)
                raise TraceStoreError(f"Trace store write failed: {type(exc).__name__}") from exc
        else:
            with self._lock:
                self._prune_memory_locked()
                self._memory[trace_id] = (exp.timestamp(), copy.deepcopy(dumped))
                self._memory.move_to_end(trace_id)
                self._prune_memory_locked()
        return record

    def get_trace(self, trace_id: str) -> HandoffTracePayload | None:
        if not is_valid_trace_id(trace_id):
            return None
        now = datetime.now(timezone.utc)
        raw: Any = None
        if self.backend == "firestore":
            try:
                db = self._fs.get()
                snap = db.collection(TRACE_COLLECTION).document(trace_id).get()
                if not snap.exists:
                    return None
                raw = snap.to_dict()
            except TraceStoreError:
                raise
            except Exception as exc:
                logger.warning("Firestore get_trace failed for %s: %s", trace_id, type(exc).__name__)
                raise TraceStoreError(f"Trace store read failed: {type(exc).__name__}") from exc
        else:
            with self._lock:
                self._prune_memory_locked()
                entry = self._memory.get(trace_id)
                if not entry:
                    return None
                exp_ts, payload = entry
                if exp_ts <= time.time():
                    self._memory.pop(trace_id, None)
                    return None
                self._memory.move_to_end(trace_id)
                raw = copy.deepcopy(payload)

        if not isinstance(raw, dict):
            logger.warning("Corrupt non-dict trace document for %s; treating as missing.", trace_id)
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
        try:
            return HandoffTracePayload.model_validate(raw)
        except ValidationError:
            logger.warning("Corrupt trace payload failed validation for %s; treating as missing.", trace_id)
            if self.backend == "firestore":
                try:
                    self._fs.get().collection(TRACE_COLLECTION).document(trace_id).delete()
                except Exception:
                    pass
            return None


class SessionCartStore:
    """Session-isolated synthetic shopping cart & handler state store."""

    def __init__(
        self,
        backend: str | None = None,
        ttl_seconds: int = DEFAULT_SESSION_TTL_SECONDS,
        max_entries: int = DEFAULT_MAX_MEMORY_ENTRIES,
    ) -> None:
        self.backend, self.ttl_seconds = _validate_config(backend, ttl_seconds)
        self.max_entries = max(1, int(max_entries))
        self._memory: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
        self._lock = threading.Lock()
        self._fs = _FirestoreHolder()

    def _default_state(self, session_id: str) -> dict[str, Any]:
        return {
            "session_id": session_id,
            "handler_version": "V2",
            "cart": {},
            "history": [],
            "last_trace": None,
            "reset_gen": 0,
            "version_gen": 0,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

    def _prune_memory_locked(self) -> None:
        now = time.time()
        expired = [k for k, (exp, _) in self._memory.items() if exp <= now]
        for k in expired:
            self._memory.pop(k, None)
        while len(self._memory) > self.max_entries:
            self._memory.popitem(last=False)

    def get_session(self, session_id: str) -> dict[str, Any]:
        if not is_valid_session_id(session_id):
            raise ValueError("Invalid session_id format.")
        if self.backend == "firestore":
            try:
                snap = self._fs.get().collection(SESSION_COLLECTION).document(session_id).get()
                if not snap.exists:
                    return self._default_state(session_id)
                raw = snap.to_dict()
            except TraceStoreError:
                raise
            except Exception as exc:
                logger.warning("Firestore get_session failed for %s: %s", session_id, type(exc).__name__)
                raise TraceStoreError(f"Session store read failed: {type(exc).__name__}") from exc
            if not isinstance(raw, dict):
                logger.warning("Corrupt non-dict session document for %s; returning default.", session_id)
                return self._default_state(session_id)
            exp_epoch = _parse_expires_epoch(raw.get("_expires_epoch"))
            if exp_epoch is None or exp_epoch <= time.time():
                try:
                    self._fs.get().collection(SESSION_COLLECTION).document(session_id).delete()
                except Exception:
                    pass
                return self._default_state(session_id)
            raw.pop("_expires_epoch", None)
            return {**self._default_state(session_id), **raw}
        with self._lock:
            self._prune_memory_locked()
            entry = self._memory.get(session_id)
            if not entry:
                return self._default_state(session_id)
            exp_ts, payload = entry
            if exp_ts <= time.time():
                self._memory.pop(session_id, None)
                return self._default_state(session_id)
            self._memory.move_to_end(session_id)
            return copy.deepcopy(payload)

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
            try:
                self._fs.get().collection(SESSION_COLLECTION).document(session_id).set(
                    {**state, "_expires_epoch": exp_ts}
                )
            except TraceStoreError:
                raise
            except Exception as exc:
                logger.warning("Firestore save_session failed for %s: %s", session_id, type(exc).__name__)
                raise TraceStoreError(f"Session store write failed: {type(exc).__name__}") from exc
        else:
            with self._lock:
                self._prune_memory_locked()
                self._memory[session_id] = (exp_ts, copy.deepcopy(state))
                self._memory.move_to_end(session_id)
                self._prune_memory_locked()
        return state

    def reset_session(self, session_id: str, handler_version: str = "V2") -> dict[str, Any]:
        cur = self.get_session(session_id)
        fresh = self._default_state(session_id)
        fresh["reset_gen"] = int(cur.get("reset_gen") or 0) + 1
        fresh["version_gen"] = int(cur.get("version_gen") or 0) + 1
        if handler_version in ("V1", "V2", "V3"):
            fresh["handler_version"] = handler_version
        return self.save_session(session_id, fresh)

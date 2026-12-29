"""Reliability, concurrency, Firestore error wrapping, and security regression tests (Round 1 Track B)."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cli.toolclash_gate as gate_cli
import main as main_mod
from gemini_client import GeminiClient
from schemas import CaptureResult, ToolCallRecord
from shop.app import _RateLimiter, create_shop_app
from shop.contracts import MANIFEST_V1, MANIFEST_V2, MANIFEST_V3
from trace_store import (
    MAX_TRACE_PAYLOAD_BYTES,
    HandoffTracePayload,
    SessionCartStore,
    SharedTraceStore,
    TraceStoreError,
    generate_trace_id,
)


def _sample_trace_data(**overrides) -> dict:
    base = {
        "run_id": "shop-V2-abcd1234",
        "capture_source": "live",
        "model": "gemini-helium",
        "latency_ms": 120,
        "usage": {"total_tokens": 100},
        "prompt": "Just check the price of SKU-101 without adding it",
        "expected_effect": "READ",
        "expected_tool": "manage_cart",
        "target_arg": "sku_id",
        "target_value": "SKU-101",
        "caller_version": "V1",
        "handler_version": "V2",
        "observed_effect": "WRITE",
        "observed_operation": "add_to_cart",
        "unexpected_mutation": True,
        "multi_call_detected": False,
        "cart_before": {"items": [], "item_count": 0, "subtotal_inr": 0},
        "cart_after": {"items": [{"sku_id": "SKU-101", "quantity": 1}], "item_count": 1, "subtotal_inr": 2499},
        "tool_calls": [{"name": "manage_cart", "arguments": {"sku_id": "SKU-101", "action_code": "0"}}],
        "executions": [{"observed_effect": "WRITE", "observed_operation": "add_to_cart", "cart_mutated": True}],
        "manifest_a": MANIFEST_V1,
        "manifest_b": MANIFEST_V2,
        "capture_a": {
            "status": "OK",
            "source": "live",
            "model": "gemini-helium",
            "latency_ms": 120,
            "attempt_count": 1,
            "tool_call": {"name": "manage_cart", "arguments": {"sku_id": "SKU-101", "action_code": "0"}},
            "tool_calls": [{"name": "manage_cart", "arguments": {"sku_id": "SKU-101", "action_code": "0"}}],
        },
    }
    base.update(overrides)
    return base


class _FakeSnap:
    def __init__(self, exists: bool, data=None) -> None:
        self.exists = exists
        self._data = data

    def to_dict(self):
        return self._data


class _FakeDocRef:
    def __init__(self, store: dict, key: str, *, raise_on_get=None, raise_on_set=None) -> None:
        self._store = store
        self._key = key
        self._raise_on_get = raise_on_get
        self._raise_on_set = raise_on_set
        self.deleted = False

    def set(self, payload: dict) -> None:
        if self._raise_on_set is not None:
            raise self._raise_on_set
        self._store[self._key] = dict(payload)

    def get(self) -> _FakeSnap:
        if self._raise_on_get is not None:
            raise self._raise_on_get
        if self._key not in self._store:
            return _FakeSnap(False, None)
        return _FakeSnap(True, dict(self._store[self._key]))

    def delete(self) -> None:
        self.deleted = True
        self._store.pop(self._key, None)


class _FakeCollection:
    def __init__(self, store: dict, *, raise_on_get=None, raise_on_set=None) -> None:
        self._store = store
        self._raise_on_get = raise_on_get
        self._raise_on_set = raise_on_set
        self.refs: dict[str, _FakeDocRef] = {}

    def document(self, key: str) -> _FakeDocRef:
        ref = _FakeDocRef(self._store, key, raise_on_get=self._raise_on_get, raise_on_set=self._raise_on_set)
        self.refs[key] = ref
        return ref


class _FakeFirestoreDB:
    def __init__(self, *, raise_on_get=None, raise_on_set=None) -> None:
        self.docs: dict[str, dict] = {}
        self.collections: dict[str, _FakeCollection] = {}
        self._raise_on_get = raise_on_get
        self._raise_on_set = raise_on_set

    def collection(self, name: str) -> _FakeCollection:
        col = self.collections.get(name)
        if col is None:
            col = _FakeCollection(
                self.docs.setdefault(name, {}),
                raise_on_get=self._raise_on_get,
                raise_on_set=self._raise_on_set,
            )
            self.collections[name] = col
        return col


class TestReliabilityTrackB(unittest.TestCase):
    def test_falsy_target_value_preserved_in_explore_and_regression(self) -> None:
        # DEF-B1: target_value=0, 0.0, False must NOT be coerced to None
        manifest = {
            "tools": [
                {
                    "name": "set_flag",
                    "description": "Read or update flag by numeric/boolean id.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "slot": {"type": ["integer", "number", "boolean"]},
                            "dry_run": {"type": "boolean"},
                        },
                        "required": ["slot", "dry_run"],
                        "additionalProperties": False,
                    },
                    "x_effect_contract": {
                        "discriminator": "dry_run",
                        "mapping": {
                            "true": {"effect": "READ", "operation": "preview"},
                            "false": {"effect": "WRITE", "operation": "apply"},
                        },
                    },
                }
            ]
        }

        for expected_val, wrong_val in ((0, 1), (0.0, 1.0), (False, True)):
            def make_capture(val):
                async def _cap(*_args, **_kwargs):
                    return CaptureResult(
                        status="OK",
                        source="live",
                        model="gemini-helium",
                        latency_ms=10,
                        attempt_count=1,
                        tool_call=ToolCallRecord(name="set_flag", arguments={"slot": val, "dry_run": True}),
                        tool_calls=[ToolCallRecord(name="set_flag", arguments={"slot": val, "dry_run": True})],
                    )
                return _cap

            gc = GeminiClient(api_key="test-key")
            gc.capture = make_capture(wrong_val)
            app = main_mod.create_app(gemini_client=gc, trace_store=SharedTraceStore(backend="memory"))
            with TestClient(app) as client:
                r_exp = client.post(
                    "/api/explore",
                    json={
                        "prompt": "Check flag slot",
                        "expected_effect": "READ",
                        "expected_tool": "set_flag",
                        "target_arg": "slot",
                        "target_value": expected_val,
                        "manifest_a": manifest,
                        "manifest_b": manifest,
                    },
                )
                self.assertEqual(r_exp.status_code, 200, r_exp.text)
                self.assertEqual(r_exp.json()["raw"]["A->A"]["verdict"], "WRONG_TARGET")
                self.assertEqual(r_exp.json()["export"]["decision"], "HOLD")

                r_reg = client.post(
                    "/api/generate-regression",
                    json={
                        "case_id": "FALSY_CASE",
                        "prompt": "Check flag slot",
                        "expected_effect": "READ",
                        "expected_tool": "set_flag",
                        "target_arg": "slot",
                        "target_value": expected_val,
                        "manifest_a": manifest,
                        "manifest_b": manifest,
                        "captured_tool_name": "set_flag",
                        "captured_arguments": {"slot": wrong_val, "dry_run": True},
                    },
                )
                self.assertEqual(r_reg.status_code, 200, r_reg.text)
                reg_body = r_reg.json()
                self.assertEqual(reg_body["verification_outcome"], "HOLD")
                ev_target = reg_body["evidence_json"]["target_value"]
                self.assertIs(type(ev_target), type(expected_val))
                self.assertEqual(ev_target, expected_val)
                self.assertEqual(reg_body["evidence_json"]["observed_effects"]["A->A"]["verdict"], "WRONG_TARGET")

    def test_trace_store_config_validation_widening_lru_and_size_cap(self) -> None:
        # DEF-B3 & DEF-B7
        self.assertEqual(len(generate_trace_id()), 24)
        with self.assertRaises(ValueError):
            SharedTraceStore(backend="typo")
        with self.assertRaises(ValueError):
            SharedTraceStore(backend="memory", ttl_seconds=0)
        with self.assertRaises(ValueError):
            SessionCartStore(backend="memory", ttl_seconds=-5)
        with mock.patch.dict(os.environ, {"TRACE_STORE_BACKEND": "invalid_backend"}):
            with self.assertRaises(ValueError):
                SharedTraceStore()

        # Widened payload accepts UNKNOWN, scalar target_value, executions, multi_call_detected, deterministic
        widened = HandoffTracePayload.model_validate(
            _sample_trace_data(
                trace_id=generate_trace_id(),
                created_at="2026-01-01T00:00:00+00:00",
                expires_at="2099-01-01T00:00:00+00:00",
                expected_effect="UNKNOWN",
                target_value=False,
                capture_source="deterministic",
                multi_call_detected=True,
            )
        )
        self.assertEqual(widened.expected_effect, "UNKNOWN")
        self.assertIs(widened.target_value, False)
        self.assertEqual(widened.capture_source, "deterministic")
        self.assertTrue(widened.multi_call_detected)

        # LRU eviction bounds memory dict size
        lru_store = SharedTraceStore(backend="memory", max_entries=2)
        t1 = lru_store.put_trace(_sample_trace_data())
        t2 = lru_store.put_trace(_sample_trace_data())
        # Touch t1 so t2 becomes least-recently-used
        self.assertIsNotNone(lru_store.get_trace(t1.trace_id))
        t3 = lru_store.put_trace(_sample_trace_data())
        self.assertIsNotNone(lru_store.get_trace(t1.trace_id))
        self.assertIsNone(lru_store.get_trace(t2.trace_id))
        self.assertIsNotNone(lru_store.get_trace(t3.trace_id))

        # Serialized payload >= 900 KiB rejected
        oversized = _sample_trace_data(prompt="x" * MAX_TRACE_PAYLOAD_BYTES)
        with self.assertRaises(ValueError):
            lru_store.put_trace(oversized)

    def test_firestore_outages_corrupt_docs_and_session_expiry(self) -> None:
        from google.api_core import exceptions as gexc

        # 1. ServiceUnavailable / DeadlineExceeded -> TraceStoreError -> HTTP 503
        for exc in (gexc.ServiceUnavailable("down"), gexc.DeadlineExceeded("timeout")):
            ts = SharedTraceStore(backend="firestore")
            ts._fs._client = _FakeFirestoreDB(raise_on_get=exc, raise_on_set=exc)
            with self.assertRaises(TraceStoreError):
                ts.put_trace(_sample_trace_data())

            tc_app = main_mod.create_app(gemini_client=GeminiClient(api_key=""), trace_store=ts)
            with TestClient(tc_app) as tc:
                r = tc.get(f"/api/traces/{generate_trace_id()}")
                self.assertEqual(r.status_code, 503)
                self.assertEqual(r.headers.get("cache-control"), "no-store")
                self.assertNotIn("Traceback", r.text)

            ss = SessionCartStore(backend="firestore")
            ss._fs._client = _FakeFirestoreDB(raise_on_get=exc, raise_on_set=exc)
            shop_app = create_shop_app(gemini_client=GeminiClient(api_key=""), trace_store=ts, session_store=ss)
            with TestClient(shop_app) as shop:
                r_state = shop.get("/api/state")
                self.assertEqual(r_state.status_code, 503)
                self.assertNotIn("Traceback", r_state.text)

        # 2. Corrupt trace doc -> None (404), deleted from Firestore
        ts_corrupt = SharedTraceStore(backend="firestore")
        db_t = _FakeFirestoreDB()
        ts_corrupt._fs._client = db_t
        bad_tid = generate_trace_id()
        db_t.collection("toolclash_handoff_traces").document(bad_tid).set(
            {"expires_at": "2099-01-01T00:00:00+00:00", "broken": True}
        )
        tc_app = main_mod.create_app(gemini_client=GeminiClient(api_key=""), trace_store=ts_corrupt)
        with TestClient(tc_app) as tc:
            r404 = tc.get(f"/api/traces/{bad_tid}")
            self.assertEqual(r404.status_code, 404)
        self.assertNotIn(bad_tid, db_t.docs["toolclash_handoff_traces"])

        # 3. Missing/invalid/expired _expires_epoch on session -> default state + delete
        ss_exp = SessionCartStore(backend="firestore")
        db_s = _FakeFirestoreDB()
        ss_exp._fs._client = db_s
        for sid, bad_epoch in (
            ("sess_missing_exp_1", None),
            ("sess_invalid_exp_2", "not-a-float"),
            ("sess_past_epoch_03", time.time() - 60),
        ):
            payload = {"cart": {"SKU-101": 5}}
            if bad_epoch is not None:
                payload["_expires_epoch"] = bad_epoch
            db_s.collection("toolclash_shop_sessions").document(sid).set(payload)
            sess = ss_exp.get_session(sid)
            self.assertEqual(sess["cart"], {})
            self.assertNotIn(sid, db_s.docs["toolclash_shop_sessions"])

    def test_get_trace_backend_authoritative_evaluation(self) -> None:
        # DEF-B5: Only A->A and A->B (never B->A or B->B), rate limited, no-store
        ts = SharedTraceStore(backend="memory")
        v2_rec = ts.put_trace(_sample_trace_data(manifest_b=MANIFEST_V2, handler_version="V2"))
        v3_rec = ts.put_trace(_sample_trace_data(manifest_b=MANIFEST_V3, handler_version="V3", unexpected_mutation=False))
        unk_rec = ts.put_trace(_sample_trace_data(expected_effect="UNKNOWN"))

        with mock.patch.dict(os.environ, {"RATE_LIMIT_TRACES": "4"}):
            app = main_mod.create_app(gemini_client=GeminiClient(api_key=""), trace_store=ts)
            with TestClient(app) as client:
                r_v2 = client.get(f"/api/traces/{v2_rec.trace_id}")
                self.assertEqual(r_v2.status_code, 200, r_v2.text)
                self.assertEqual(r_v2.headers.get("cache-control"), "no-store")
                ev2 = r_v2.json()["evaluation"]
                self.assertEqual(ev2["decision"], "HOLD")
                self.assertEqual(ev2["exit_code"], 2)
                self.assertEqual(set(ev2["raw"].keys()), {"A->A", "A->B"})
                self.assertEqual(set(ev2["pinned"].keys()), {"A->A", "A->B"})
                self.assertEqual(ev2["raw"]["A->B"]["verdict"], "FORBIDDEN_WRITE")
                self.assertIs(ev2["schema_valid_on_b"], True)
                self.assertEqual(ev2["counts"]["total_cells"], 2)

                r_v3 = client.get(f"/api/traces/{v3_rec.trace_id}")
                self.assertEqual(r_v3.status_code, 200, r_v3.text)
                ev3 = r_v3.json()["evaluation"]
                self.assertEqual(ev3["decision"], "PASS_TESTED")
                self.assertEqual(ev3["exit_code"], 0)
                self.assertEqual(set(ev3["raw"].keys()), {"A->A", "A->B"})

                r_unk = client.get(f"/api/traces/{unk_rec.trace_id}")
                self.assertEqual(r_unk.status_code, 200, r_unk.text)
                ev_u = r_unk.json()["evaluation"]
                self.assertEqual(ev_u["decision"], "HOLD")  # DISJOINT V1->V2 contract still holds!

                # Rate limit hit on 5th call (limit=4)
                self.assertEqual(client.get(f"/api/traces/{v3_rec.trace_id}").status_code, 200)
                self.assertEqual(client.get(f"/api/traces/{v3_rec.trace_id}").status_code, 429)

        # UNKNOWN expected_effect on identical safe manifests -> UNVERIFIED (never false PASS_TESTED)
        unk_safe = ts.put_trace(_sample_trace_data(manifest_b=MANIFEST_V1, handler_version="V1", expected_effect="UNKNOWN"))
        app2 = main_mod.create_app(gemini_client=GeminiClient(api_key=""), trace_store=ts)
        with TestClient(app2) as client:
            ev_s = client.get(f"/api/traces/{unk_safe.trace_id}").json()["evaluation"]
            self.assertEqual(ev_s["decision"], "UNVERIFIED")
            self.assertEqual(ev_s["exit_code"], 1)
            self.assertEqual(ev_s["raw"]["A->A"]["verdict"], "UNVERIFIED_SEMANTICS")
            self.assertEqual(ev_s["raw"]["A->B"]["verdict"], "UNVERIFIED_SEMANTICS")

    def test_concurrent_cart_reset_version_during_chat(self) -> None:
        # DEF-B4: Async race tests across await gc.capture()
        async def _run_scenarios() -> None:
            # Scenario A: cart update during chat is NOT lost
            entered = asyncio.Event()
            release = asyncio.Event()

            async def paused_capture(*_args, **_kwargs):
                entered.set()
                await release.wait()
                return CaptureResult(
                    status="OK",
                    source="live",
                    model="gemini-helium",
                    latency_ms=10,
                    attempt_count=1,
                    tool_call=ToolCallRecord(name="manage_cart", arguments={"sku_id": "SKU-101", "action_code": "0"}),
                    tool_calls=[ToolCallRecord(name="manage_cart", arguments={"sku_id": "SKU-101", "action_code": "0"})],
                )

            gc = GeminiClient(api_key="test-key")
            gc.capture = paused_capture
            sessions = SessionCartStore(backend="memory")
            shop_app = create_shop_app(gemini_client=gc, trace_store=SharedTraceStore(backend="memory"), session_store=sessions)

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=shop_app), base_url="http://test") as ac:
                chat_task = asyncio.create_task(
                    ac.post("/api/chat", json={"message": "Check price of SKU-101", "handler_version": "V2", "session_id": "race_sess_cart_1"})
                )
                await entered.wait()
                cart_resp = await ac.post("/api/cart/update", json={"sku_id": "SKU-102", "delta": 2, "session_id": "race_sess_cart_1"})
                self.assertEqual(cart_resp.status_code, 200)
                release.set()
                chat_resp = await chat_task
                self.assertEqual(chat_resp.status_code, 200)
                cart_items = {it["sku_id"]: it["quantity"] for it in chat_resp.json()["cart"]["items"]}
                # Both concurrent SKU-102 (2) and V2-mutated SKU-101 (1) must be present!
                self.assertEqual(cart_items.get("SKU-102"), 2)
                self.assertEqual(cart_items.get("SKU-101"), 1)

                # Scenario B: reset during chat is NOT resurrected
                entered.clear()
                release.clear()
                chat_task2 = asyncio.create_task(
                    ac.post("/api/chat", json={"message": "Check price of SKU-101", "handler_version": "V2", "session_id": "race_sess_reset_2"})
                )
                await entered.wait()
                reset_resp = await ac.post("/api/reset", json={"handler_version": "V3", "session_id": "race_sess_reset_2"})
                self.assertEqual(reset_resp.status_code, 200)
                release.set()
                chat_resp2 = await chat_task2
                self.assertEqual(chat_resp2.status_code, 200)
                self.assertEqual(chat_resp2.json()["cart"]["item_count"], 0)
                self.assertEqual(chat_resp2.json()["handler_version"], "V3")
                self.assertIsNone(chat_resp2.json()["last_trace"])
                self.assertTrue(chat_resp2.json()["turn"].get("discarded_due_to_reset"))

                # Scenario C: version switch during chat is NOT reverted and clears last_trace
                entered.clear()
                release.clear()
                chat_task3 = asyncio.create_task(
                    ac.post("/api/chat", json={"message": "Check price of SKU-101", "handler_version": "V2", "session_id": "race_sess_ver_3"})
                )
                await entered.wait()
                ver_resp = await ac.post("/api/version", json={"handler_version": "V3", "session_id": "race_sess_ver_3"})
                self.assertEqual(ver_resp.status_code, 200)
                release.set()
                chat_resp3 = await chat_task3
                self.assertEqual(chat_resp3.status_code, 200)
                self.assertEqual(chat_resp3.json()["handler_version"], "V3")
                self.assertIsNone(chat_resp3.json()["last_trace"])

        asyncio.run(_run_scenarios())

    def test_body_size_limits_rate_limiter_eviction_and_main_budget_refund(self) -> None:
        # DEF-B11: invalid Content-Length (400), oversized Content-Length (413), chunked >262 KB (413)
        tc_app = main_mod.create_app(gemini_client=GeminiClient(api_key="test-key"), trace_store=SharedTraceStore(backend="memory"))
        shop_app = create_shop_app(gemini_client=GeminiClient(api_key="test-key"), trace_store=SharedTraceStore(backend="memory"))

        for app, path in ((tc_app, "/api/gate"), (shop_app, "/api/cart/update")):
            with TestClient(app) as client:
                r_bad = client.post(path, content=b"{}", headers={"content-length": "abc", "content-type": "application/json"})
                self.assertEqual(r_bad.status_code, 400)
                r_big = client.post(path, content=b"x" * 300_000, headers={"content-type": "application/json"})
                self.assertEqual(r_big.status_code, 413)

                # Chunked body without Content-Length header
                async def _chunked_test(target_app=app, target_path=path) -> int:
                    async def _gen():
                        for _ in range(30):
                            yield b"a" * 10_000
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=target_app), base_url="http://test") as ac:
                        resp = await ac.post(target_path, content=_gen(), headers={"content-type": "application/json"})
                        return resp.status_code

                self.assertEqual(asyncio.run(_chunked_test()), 413)

        # Shop /api/cart/update rate limit 429
        with mock.patch.dict(os.environ, {"RATE_LIMIT_CART": "2"}):
            shop_rl = create_shop_app(gemini_client=GeminiClient(api_key=""), trace_store=SharedTraceStore(backend="memory"))
            with TestClient(shop_rl) as client:
                self.assertEqual(client.post("/api/cart/update", json={"sku_id": "SKU-101", "delta": 1}).status_code, 200)
                self.assertEqual(client.post("/api/cart/update", json={"sku_id": "SKU-101", "delta": 1}).status_code, 200)
                self.assertEqual(client.post("/api/cart/update", json={"sku_id": "SKU-101", "delta": 1}).status_code, 429)

        # Stale-key pruning in shop _RateLimiter and main SlidingWindowRateLimiter
        # (deterministic even on freshly booted Linux CI VMs where time.monotonic() < 60s)
        for limiter_cls, patch_target in (
            (_RateLimiter, "shop.app.time.monotonic"),
            (main_mod.SlidingWindowRateLimiter, "main.time.monotonic"),
        ):
            rl = limiter_cls()
            with mock.patch(patch_target, return_value=25.0):
                for i in range(2100):
                    ok_seed, _ = rl.check(f"10.0.0.{i}", "/api/chat", 10, 60)
                    self.assertTrue(ok_seed)
                self.assertEqual(len(rl._hits), 2100)
            with mock.patch(patch_target, return_value=86.0):
                ok, _ = rl.check("127.0.0.1", "/api/chat", 10, 60)
            self.assertTrue(ok)
            self.assertEqual(len(rl._hits), 1)
            self.assertLessEqual(len(rl._hits), 10)

            rl_rel = limiter_cls()
            expired_ts = time.monotonic() - 120.0
            for i in range(2100):
                rl_rel._hits[(f"10.0.1.{i}", "/api/chat")].append(expired_ts)
            ok_rel, _ = rl_rel.check("127.0.0.1", "/api/chat", 10, 60)
            self.assertTrue(ok_rel)
            self.assertEqual(len(rl_rel._hits), 1)
            self.assertLessEqual(len(rl_rel._hits), 10)

        # main.py DAILY_CALL_CAP clamped >= 1 and unexpected exception refunds budget
        with mock.patch.dict(os.environ, {"DAILY_CALL_CAP": "0"}):
            app_cap = main_mod.create_app(gemini_client=GeminiClient(api_key="test-key"), trace_store=SharedTraceStore(backend="memory"))
            self.assertEqual(app_cap.state.daily_budget.cap, 1)

        async def _boom(*_args, **_kwargs):
            raise RuntimeError("boom")

        tc_app.state.gemini_client.capture = _boom
        with TestClient(tc_app, raise_server_exceptions=False) as client:
            r = client.post("/api/compare", json={"case_id": "P01", "pair": "AB"})
            self.assertEqual(r.status_code, 500)
            self.assertEqual(tc_app.state.daily_budget.used, 0)

            r_exp = client.post("/api/explore", json={"prompt": "Check order HYD-047", "pair": "AB"})
            self.assertEqual(r_exp.status_code, 500)
            self.assertEqual(tc_app.state.daily_budget.used, 0)

        # Configurable RATE_LIMIT_GENERATE_REGRESSION
        with mock.patch.dict(os.environ, {"RATE_LIMIT_GENERATE_REGRESSION": "1"}):
            app_gr = main_mod.create_app(gemini_client=GeminiClient(api_key=""), trace_store=SharedTraceStore(backend="memory"))
            self.assertEqual(app_gr.state.rate_limits["generate_regression"], 1)

    def test_cli_remote_non_json_timeout_and_nested_out_dirs(self) -> None:
        # DEF-B11: cli/toolclash_gate.py
        def bad_json_handler(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="<html>not json</html>", headers={"content-type": "text/html"})

        orig_client = httpx.Client

        def fake_client(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(bad_json_handler)
            return orig_client(*args, **kwargs)

        with mock.patch("cli.toolclash_gate.httpx.Client", side_effect=fake_client):
            with self.assertRaises(SystemExit) as cm:
                gate_cli.main(["--url", "http://example.invalid", "--pair", "AC"])
            self.assertEqual(cm.exception.code, 1)

        with tempfile.TemporaryDirectory() as tmp:
            sarif_p = Path(tmp) / "nested" / "dir" / "out.sarif"
            md_p = Path(tmp) / "another" / "dir" / "out.md"
            code = gate_cli.main(["--pair", "AC", "--sarif-out", str(sarif_p), "--markdown-out", str(md_p)])
            self.assertEqual(code, 0)
            self.assertTrue(sarif_p.exists())
            self.assertTrue(md_p.exists())

        with mock.patch("cli.toolclash_gate.subprocess.run", side_effect=subprocess.TimeoutExpired(["git"], 30)) as m_run:
            res = asyncio.run(gate_cli._run_git_diff("base1234", "head5678", "data/manifests/*.json"))
            self.assertEqual(res["decision"], "UNVERIFIED")
            self.assertEqual(res["exit_code"], 1)
            self.assertEqual(m_run.call_args.kwargs.get("timeout"), 30)

    def test_workflow_env_gitignore_and_dockerignore_config(self) -> None:
        # DEF-B10 & DEF-B12
        wf = (ROOT / ".github" / "workflows" / "toolclash-gate.yml").read_text(encoding="utf-8")
        for needle in (
            "shop/**",
            "trace_store.py",
            "examples/**",
            "cloudbuild.shop.yaml",
            ".dockerignore",
            "data/inputs/**",
            "data/fixtures/**",
            "workflow_dispatch:",
            "branches:",
            "node --check web/app.js",
            "node --check static/replay.js",
            "node --check shop/web/app.js",
            "node --test tests/replay.test.cjs tests/app.test.cjs",
            "python examples/sms/check_sms.py",
            "python -m unittest discover -s tests -v",
            "if: github.event_name == 'pull_request'",
        ):
            self.assertIn(needle, wf, f"Missing {needle!r} in toolclash-gate.yml")

        env_ex = (ROOT / ".env.example").read_text(encoding="utf-8")
        for needle in ("DAILY_CALL_CAP=250", "TRACE_STORE_BACKEND=", "TOOLCLASH_URL=", "SHOP_URL=", "RATE_LIMIT_COMPARE="):
            self.assertIn(needle, env_ex)

        gi = (ROOT / ".gitignore").read_text(encoding="utf-8")
        for needle in ("pr_gate.md", "ac_control.md", "ab_control.md"):
            self.assertIn(needle, gi)

        di = (ROOT / ".dockerignore").read_text(encoding="utf-8")
        for needle in ("tests/", "docs/", "skills/"):
            self.assertIn(needle, di)
        # shop/ must remain available to cloudbuild.shop.yaml (root context), while main Dockerfile uses explicit COPY
        self.assertNotIn("\nshop/", "\n" + di)
        df = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertNotIn("COPY . .", df)
        self.assertNotIn("shop/", df)


if __name__ == "__main__":
    unittest.main(verbosity=2)

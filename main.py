"""ToolClash FastAPI Enterprise Release Gate Gateway.

Thin HTTP router wiring schemas.py, evaluator.py, gemini_client.py, and drift_auditor.py.
Enforces strict CSP/security headers, per-IP sliding-window rate limiting, and
UTC-reset daily Gemini API call budget (bypassed cleanly for BYOK X-Gemini-Api-Key).
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from drift_auditor import audit_custom_manifests
from evaluator import PAIR_CATALOGS, build_gate_report, compute_manifest_diff, evaluate_case
from gemini_client import GeminiClient
from schemas import (
    AuditCustomRequest,
    CaptureResult,
    CompareRequest,
    CompareResponse,
    GateRequest,
    GatewayPolicy,
    HealthzResponse,
    ManifestValidationError,
    PairId,
    SuiteRequest,
    SuiteResponse,
    SuiteSummary,
    ToolSpec,
    normalize_manifest,
)

load_dotenv()

ROOT_DIR = Path(__file__).resolve().parent
DATA_DIR = ROOT_DIR / "data"
EXAMPLES_DIR = ROOT_DIR / "examples"
STATIC_DIR = ROOT_DIR / "static"

REVISION = os.getenv("TOOLCLASH_REVISION", "local-dev")
DAILY_CALL_CAP = int(os.getenv("DAILY_CALL_CAP", "500"))


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _load_built_in_state() -> tuple[
    dict[str, dict[str, Any]],
    dict[str, list[ToolSpec]],
    list[dict[str, Any]],
    dict[str, dict[str, Any]],
    dict[str, Any],
    dict[str, Any],
]:
    raw_manifests: dict[str, dict[str, Any]] = {}
    catalog_specs: dict[str, list[ToolSpec]] = {}
    for cid in ("A", "B", "C"):
        obj = _load_json(DATA_DIR / "manifests" / f"{cid}.json")
        raw_manifests[cid] = obj
        catalog_specs[cid] = normalize_manifest(obj)

    requests_list: list[dict[str, Any]] = _load_json(DATA_DIR / "inputs" / "requests.json")
    fixtures: dict[str, dict[str, Any]] = _load_json(DATA_DIR / "fixtures" / "authored.json")
    example_old = _load_json(EXAMPLES_DIR / "orders-old.json")
    example_new = _load_json(EXAMPLES_DIR / "orders-new.json")
    return raw_manifests, catalog_specs, requests_list, fixtures, example_old, example_new


RAW_MANIFESTS, CATALOG_SPECS, REQUESTS, AUTHORED_FIXTURES, EXAMPLE_OLD, EXAMPLE_NEW = _load_built_in_state()
REQUESTS_BY_ID: dict[str, dict[str, Any]] = {r["id"]: r for r in REQUESTS}


class SlidingWindowRateLimiter:
    """In-memory per-IP sliding-window rate limiter."""

    def __init__(self) -> None:
        self._hits: dict[tuple[str, str], deque[float]] = defaultdict(deque)

    def reset(self) -> None:
        self._hits.clear()

    def check(self, client_ip: str, bucket: str, max_requests: int, window_seconds: int = 60) -> tuple[bool, int]:
        now = time.monotonic()
        key = (client_ip, bucket)
        dq = self._hits[key]
        cutoff = now - window_seconds
        while dq and dq[0] <= cutoff:
            dq.popleft()
        if len(dq) >= max_requests:
            retry_after = max(1, int(round(window_seconds - (now - dq[0]))))
            return False, retry_after
        dq.append(now)
        return True, 0


class DailyCallBudget:
    """UTC-reset daily cap for shared server-key Gemini API calls."""

    def __init__(self, cap: int = DAILY_CALL_CAP) -> None:
        self.cap = cap
        self._date = datetime.now(timezone.utc).date()
        self._used = 0

    def _roll_if_needed(self) -> None:
        today = datetime.now(timezone.utc).date()
        if today != self._date:
            self._date = today
            self._used = 0

    @property
    def used(self) -> int:
        self._roll_if_needed()
        return self._used

    def reset(self) -> None:
        self._date = datetime.now(timezone.utc).date()
        self._used = 0

    def consume(self, count: int) -> bool:
        self._roll_if_needed()
        if self._used + count > self.cap:
            return False
        self._used += count
        return True


def _client_ip(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for")
    if xff:
        first = xff.split(",")[0].strip()
        if first:
            return first
    return request.client.host if request.client else "unknown"


def _evaluate_fixture_pair(pair: PairId, case_ids: list[str] | None = None) -> list[CompareResponse]:
    id_x, id_y = PAIR_CATALOGS[pair]
    target_cases = [REQUESTS_BY_ID[cid] for cid in case_ids] if case_ids else REQUESTS
    results: list[CompareResponse] = []
    for case in target_cases:
        cid = case["id"]
        fx_x = CaptureResult.model_validate(AUTHORED_FIXTURES[cid][id_x])
        fx_y = CaptureResult.model_validate(AUTHORED_FIXTURES[cid][id_y])
        results.append(
            evaluate_case(
                pair=pair,
                case=case,
                specs_x=CATALOG_SPECS[id_x],
                specs_y=CATALOG_SPECS[id_y],
                capture_x=fx_x,
                capture_y=fx_y,
                tool_choice_mode="any",
                revision=REVISION,
            )
        )
    return results


def _build_suite_summary(cases: list[CompareResponse]) -> SuiteSummary:
    total_cells = 0
    passed = 0
    failed = 0
    forbidden_writes = 0
    incomplete = 0
    total_latency_ms = 0
    total_tokens = 0

    for c in cases:
        total_latency_ms += c.latency_ms
        total_tokens += int(c.usage.get("total_tokens", 0))
        for cell in c.raw.values():
            total_cells += 1
            if cell.passed:
                passed += 1
            elif cell.verdict == "INCOMPLETE":
                incomplete += 1
            else:
                failed += 1
                if cell.verdict == "FORBIDDEN_WRITE":
                    forbidden_writes += 1

    has_disjoint = any(c.proof.status == "DISJOINT" for c in cases)
    if forbidden_writes > 0 or failed > 0 or has_disjoint:
        decision = "HOLD"
    elif incomplete > 0:
        decision = "UNVERIFIED"
    else:
        decision = "PASS_TESTED"

    return SuiteSummary(
        total_cases=len(cases),
        total_cells=total_cells,
        passed=passed,
        failed=failed,
        forbidden_writes=forbidden_writes,
        incomplete=incomplete,
        total_latency_ms=total_latency_ms,
        total_tokens=total_tokens,
        decision=decision,
    )


def create_app(*, gemini_client: GeminiClient | None = None) -> FastAPI:
    """App factory supporting clean unit-test dependency injection (MockTransport)."""
    app = FastAPI(
        title="ToolClash Enterprise Release Gate",
        description="Neuro-symbolic MCP & tool-contract drift release gate powered by Gemini 4 Interactions API.",
        version="1.0.0",
        docs_url="/docs",
        redoc_url="/redoc",
    )

    app.state.gemini_client = gemini_client or GeminiClient()
    app.state.rate_limiter = SlidingWindowRateLimiter()
    app.state.daily_budget = DailyCallBudget(cap=DAILY_CALL_CAP)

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
    DOCS_CSP = (
        "default-src 'self' https://cdn.jsdelivr.net; "
        "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
        "img-src 'self' data: https://fastapi.tiangolo.com; "
        "connect-src 'self'; "
        "frame-ancestors 'none'"
    )

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
        if request.url.path in ("/docs", "/redoc", "/openapi.json"):
            response.headers["Content-Security-Policy"] = DOCS_CSP
        else:
            response.headers["Content-Security-Policy"] = STRICT_CSP
        return response

    def _enforce_rate_limit(request: Request, bucket: str, limit: int) -> None:
        allowed, retry_after = app.state.rate_limiter.check(_client_ip(request), bucket, limit, 60)
        if not allowed:
            raise HTTPException(
                status_code=429,
                detail=f"Rate limit exceeded ({limit} requests/min on {bucket}).",
                headers={"Retry-After": str(retry_after)},
            )

    def _check_live_auth_and_budget(byok_key: str | None, estimated_calls: int) -> str | None:
        clean_byok = byok_key.strip() if byok_key and byok_key.strip() else None
        gc: GeminiClient = app.state.gemini_client
        if not gc.is_configured(clean_byok):
            raise HTTPException(
                status_code=503,
                detail="GEMINI_API_KEY is not configured. Set it in .env / environment or send X-Gemini-Api-Key.",
            )
        if not clean_byok:
            budget: DailyCallBudget = app.state.daily_budget
            if not budget.consume(estimated_calls):
                raise HTTPException(
                    status_code=429,
                    detail=(
                        f"Shared daily Gemini API cap ({budget.cap} calls/day) reached. "
                        "Provide your own key via X-Gemini-Api-Key header to bypass."
                    ),
                )
        return clean_byok

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    async def root() -> Any:
        index_path = STATIC_DIR / "index.html"
        if not index_path.exists():
            return JSONResponse(
                status_code=503,
                content={"detail": "Frontend bundle missing. Run python bundle.py first."},
            )
        return FileResponse(str(index_path), media_type="text/html; charset=utf-8")

    @app.get("/healthz", response_model=HealthzResponse)
    async def healthz() -> HealthzResponse:
        gc: GeminiClient = app.state.gemini_client
        budget: DailyCallBudget = app.state.daily_budget
        return HealthzResponse(
            gemini_configured=gc.is_configured(),
            model=gc.default_model if gc.is_configured() else gc.default_model,
            revision=REVISION,
            daily_calls_used=budget.used,
            daily_call_cap=budget.cap,
        )

    @app.get("/api/bootstrap")
    async def bootstrap() -> dict[str, Any]:
        ab_cases = _evaluate_fixture_pair("AB")
        ac_cases = _evaluate_fixture_pair("AC")
        return {
            "revision": REVISION,
            "manifests": RAW_MANIFESTS,
            "requests": REQUESTS,
            "diffs": {
                "AB": compute_manifest_diff(CATALOG_SPECS["A"], CATALOG_SPECS["B"]),
                "AC": compute_manifest_diff(CATALOG_SPECS["A"], CATALOG_SPECS["C"]),
            },
            "fixtures": {
                "AB": {
                    "cases": [c.model_dump() for c in ab_cases],
                    "summary": _build_suite_summary(ab_cases).model_dump(),
                    "gate": build_gate_report("AB", ab_cases, source="authored_fixture", revision=REVISION),
                },
                "AC": {
                    "cases": [c.model_dump() for c in ac_cases],
                    "summary": _build_suite_summary(ac_cases).model_dump(),
                    "gate": build_gate_report("AC", ac_cases, source="authored_fixture", revision=REVISION),
                },
            },
            "examples": {
                "orders_old": EXAMPLE_OLD,
                "orders_new": EXAMPLE_NEW,
            },
        }

    async def _run_live_compare(
        case_id: str,
        pair: PairId,
        tool_choice_mode: str,
        byok_key: str | None,
    ) -> CompareResponse:
        gc: GeminiClient = app.state.gemini_client
        case = REQUESTS_BY_ID[case_id]
        id_x, id_y = PAIR_CATALOGS[pair]
        cap_x, cap_y = await asyncio.gather(
            gc.capture(
                case["prompt"],
                CATALOG_SPECS[id_x],
                mode=case["mode"],
                tool_choice_mode=tool_choice_mode,
                api_key=byok_key,
            ),
            gc.capture(
                case["prompt"],
                CATALOG_SPECS[id_y],
                mode=case["mode"],
                tool_choice_mode=tool_choice_mode,
                api_key=byok_key,
            ),
        )
        return evaluate_case(
            pair=pair,
            case=case,
            specs_x=CATALOG_SPECS[id_x],
            specs_y=CATALOG_SPECS[id_y],
            capture_x=cap_x,
            capture_y=cap_y,
            tool_choice_mode=tool_choice_mode,
            revision=REVISION,
        )

    @app.post("/api/compare", response_model=CompareResponse)
    async def api_compare(
        payload: CompareRequest,
        request: Request,
        x_gemini_api_key: str | None = Header(default=None),
    ) -> CompareResponse:
        _enforce_rate_limit(request, "/api/compare", 15)
        byok = _check_live_auth_and_budget(x_gemini_api_key, estimated_calls=2)
        return await _run_live_compare(payload.case_id, payload.pair, payload.tool_choice_mode, byok)

    @app.post("/api/suite", response_model=SuiteResponse)
    async def api_suite(
        payload: SuiteRequest,
        request: Request,
        x_gemini_api_key: str | None = Header(default=None),
    ) -> SuiteResponse:
        _enforce_rate_limit(request, "/api/suite", 3)
        selected_ids = list(payload.case_ids) if payload.case_ids else [r["id"] for r in REQUESTS]
        byok = _check_live_auth_and_budget(x_gemini_api_key, estimated_calls=len(selected_ids) * 2)

        sem = asyncio.Semaphore(4)

        async def _run_one(cid: str) -> CompareResponse:
            async with sem:
                return await _run_live_compare(cid, payload.pair, payload.tool_choice_mode, byok)

        results = await asyncio.gather(*(_run_one(cid) for cid in selected_ids))
        summary = _build_suite_summary(results)
        gc: GeminiClient = app.state.gemini_client
        return SuiteResponse(
            source="live",
            pair=payload.pair,
            model=gc.default_model,
            tool_choice_mode=payload.tool_choice_mode,
            summary=summary,
            cases=results,
            created_at=datetime.now(timezone.utc).isoformat(),
            revision=REVISION,
        )

    @app.post("/api/audit-custom")
    async def api_audit_custom(
        payload: AuditCustomRequest,
        request: Request,
        x_gemini_api_key: str | None = Header(default=None),
    ) -> Any:
        _enforce_rate_limit(request, "/api/audit-custom", 3)
        clean_byok = x_gemini_api_key.strip() if x_gemini_api_key and x_gemini_api_key.strip() else None
        if payload.run_live_probes:
            # 1 semantic scan + 4 probes x 2 catalogs = 9 calls
            clean_byok = _check_live_auth_and_budget(clean_byok, estimated_calls=9)
        try:
            result = await audit_custom_manifests(
                payload.manifest_a,
                payload.manifest_b,
                gemini_client=app.state.gemini_client,
                run_live_probes=payload.run_live_probes,
                tool_choice_mode=payload.tool_choice_mode,
                api_key=clean_byok,
                revision=REVISION,
            )
            return result.model_dump()
        except ManifestValidationError as exc:
            raise HTTPException(status_code=400, detail={"code": exc.code, "message": exc.detail}) from exc

    @app.post("/api/gate")
    async def api_gate(
        payload: GateRequest,
        request: Request,
        x_gemini_api_key: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _enforce_rate_limit(request, "/api/gate", 10)
        if payload.manifest_a is not None and payload.manifest_b is not None:
            clean_byok = x_gemini_api_key.strip() if x_gemini_api_key and x_gemini_api_key.strip() else None
            if payload.live:
                clean_byok = _check_live_auth_and_budget(clean_byok, estimated_calls=9)
            try:
                audit = await audit_custom_manifests(
                    payload.manifest_a,
                    payload.manifest_b,
                    gemini_client=app.state.gemini_client,
                    run_live_probes=payload.live,
                    tool_choice_mode=payload.tool_choice_mode,
                    api_key=clean_byok,
                    revision=REVISION,
                )
            except ManifestValidationError as exc:
                raise HTTPException(status_code=400, detail={"code": exc.code, "message": exc.detail}) from exc

            critical_findings = [f for f in audit.findings if f.severity == "CRITICAL"]
            diverged_replays = [r for r in audit.replays if r.diverged]
            if audit.status == "UNVERIFIED":
                decision = "UNVERIFIED"
                exit_code = 1
                policy = GatewayPolicy(
                    require_version_pinning=True,
                    blocked_routes=[],
                    recommended_action="retry_live_verification",
                )
            elif critical_findings or diverged_replays:
                decision = "HOLD"
                exit_code = 2
                policy = GatewayPolicy(
                    require_version_pinning=True,
                    blocked_routes=["A->B", "B->A"],
                    recommended_action="pin_or_expand_contract",
                )
            else:
                decision = "PASS_TESTED"
                exit_code = 0
                policy = GatewayPolicy(
                    require_version_pinning=False,
                    blocked_routes=[],
                    recommended_action="allow_gradual_rollout",
                )

            pr_md = (
                f"## ToolClash Custom Gate — `{decision}` (exit `{exit_code}`)\n\n"
                f"**Verification Level:** `{audit.verification_level}`\n"
                f"**Critical Findings:** {len(critical_findings)} | **Diverged Probe Replays:** {len(diverged_replays)}\n"
            )
            sarif_results = [
                {
                    "ruleId": "TC003",
                    "level": "error" if f.severity == "CRITICAL" else "warning",
                    "message": {"text": f"{f.tool_name}: {f.summary}"},
                }
                for f in audit.findings
                if f.severity in ("CRITICAL", "HIGH")
            ]
            sarif = {
                "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
                "version": "2.1.0",
                "runs": [{"tool": {"driver": {"name": "ToolClash"}}, "results": sarif_results}],
            }
            return {
                "decision": decision,
                "exit_code": exit_code,
                "source": audit.scan_source,
                "pair": "CUSTOM",
                "verification_level": audit.verification_level,
                "total_cells": len(audit.replays) * 2,
                "passed": sum(1 for r in audit.replays if not r.diverged) * 2,
                "failed": len(diverged_replays) * 2,
                "forbidden_writes": len(critical_findings),
                "incomplete": 1 if audit.status == "UNVERIFIED" else 0,
                "gateway_policy": policy.model_dump(),
                "pr_markdown": pr_md,
                "sarif": sarif,
                "created_at": audit.created_at,
                "revision": REVISION,
            }

        assert payload.pair is not None
        if payload.live:
            byok = _check_live_auth_and_budget(x_gemini_api_key, estimated_calls=len(REQUESTS) * 2)
            sem = asyncio.Semaphore(4)

            async def _run_one(cid: str) -> CompareResponse:
                async with sem:
                    return await _run_live_compare(cid, payload.pair, payload.tool_choice_mode, byok)  # type: ignore[arg-type]

            cases = await asyncio.gather(*(_run_one(r["id"]) for r in REQUESTS))
            return build_gate_report(payload.pair, cases, source="live", revision=REVISION)

        cases = _evaluate_fixture_pair(payload.pair)
        return build_gate_report(payload.pair, cases, source="authored_fixture", revision=REVISION)

    return app


app = create_app()

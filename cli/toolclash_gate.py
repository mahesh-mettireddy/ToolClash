#!/usr/bin/env python3
"""Headless CI/CD Release Gate CLI for ToolClash.

Exits:
  0 — PASS_TESTED (safe for gradual rollout)
  1 — UNVERIFIED (upstream live call timeout/error)
  2 — HOLD (FORBIDDEN_WRITE, failed cell, or DISJOINT contract proof)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from drift_auditor import audit_custom_manifests
from evaluator import PAIR_CATALOGS, build_gate_report, evaluate_case
from gemini_client import GeminiClient
from schemas import CaptureResult, normalize_manifest


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


async def _run_local(args: argparse.Namespace) -> dict[str, Any]:
    if args.manifest_a and args.manifest_b:
        ma = _load_json(Path(args.manifest_a))
        mb = _load_json(Path(args.manifest_b))
        gc = GeminiClient()
        audit = await audit_custom_manifests(
            ma,
            mb,
            gemini_client=gc,
            run_live_probes=bool(args.live),
            tool_choice_mode=args.tool_choice,
        )
        crit = sum(1 for f in audit.findings if f.severity == "CRITICAL")
        div = sum(1 for r in audit.replays if r.diverged)
        if audit.status == "UNVERIFIED":
            decision, exit_code = "UNVERIFIED", 1
        elif crit or div:
            decision, exit_code = "HOLD", 2
        else:
            decision, exit_code = "PASS_TESTED", 0
        return {
            "decision": decision,
            "exit_code": exit_code,
            "source": audit.scan_source,
            "verification_level": audit.verification_level,
            "pr_markdown": (
                f"## ToolClash Custom Gate — `{decision}` (exit `{exit_code}`)\n\n"
                f"Critical findings: {crit} | Diverged probes: {div}\n"
            ),
            "sarif": {
                "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
                "version": "2.1.0",
                "runs": [
                    {
                        "tool": {"driver": {"name": "ToolClash"}},
                        "results": [
                            {"ruleId": "TC003", "level": "error", "message": {"text": f"{f.tool_name}: {f.summary}"}}
                            for f in audit.findings
                            if f.severity in ("CRITICAL", "HIGH")
                        ],
                    }
                ],
            },
        }

    pair = args.pair or "AB"
    id_x, id_y = PAIR_CATALOGS[pair]
    specs_x = normalize_manifest(_load_json(ROOT_DIR / "data" / "manifests" / f"{id_x}.json"))
    specs_y = normalize_manifest(_load_json(ROOT_DIR / "data" / "manifests" / f"{id_y}.json"))
    requests_list = _load_json(ROOT_DIR / "data" / "inputs" / "requests.json")
    fixtures = _load_json(ROOT_DIR / "data" / "fixtures" / "authored.json")

    results = []
    if args.live:
        gc = GeminiClient()
        sem = asyncio.Semaphore(4)

        async def _run_one(case: dict[str, Any]) -> Any:
            async with sem:
                cap_x, cap_y = await asyncio.gather(
                    gc.capture(case["prompt"], specs_x, mode=case["mode"], tool_choice_mode=args.tool_choice),
                    gc.capture(case["prompt"], specs_y, mode=case["mode"], tool_choice_mode=args.tool_choice),
                )
            return evaluate_case(
                pair=pair,
                case=case,
                specs_x=specs_x,
                specs_y=specs_y,
                capture_x=cap_x,
                capture_y=cap_y,
                tool_choice_mode=args.tool_choice,
            )

        results = await asyncio.gather(*(_run_one(c) for c in requests_list))
        return build_gate_report(pair, results, source="live")

    for case in requests_list:
        cid = case["id"]
        fx_x = CaptureResult.model_validate(fixtures[cid][id_x])
        fx_y = CaptureResult.model_validate(fixtures[cid][id_y])
        results.append(
            evaluate_case(
                pair=pair,
                case=case,
                specs_x=specs_x,
                specs_y=specs_y,
                capture_x=fx_x,
                capture_y=fx_y,
                tool_choice_mode=args.tool_choice,
            )
        )
    return build_gate_report(pair, results, source="authored_fixture")


def _run_remote(args: argparse.Namespace) -> dict[str, Any]:
    url = args.url.rstrip("/") + "/api/gate"
    body: dict[str, Any] = {"live": bool(args.live), "tool_choice_mode": args.tool_choice}
    if args.manifest_a and args.manifest_b:
        body["manifest_a"] = _load_json(Path(args.manifest_a))
        body["manifest_b"] = _load_json(Path(args.manifest_b))
    else:
        body["pair"] = args.pair or "AB"

    headers: dict[str, str] = {"Content-Type": "application/json"}
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if api_key and args.live:
        headers["X-Gemini-Api-Key"] = api_key

    with httpx.Client(timeout=180.0) as client:
        resp = client.post(url, json=body, headers=headers)
        resp.raise_for_status()
        return resp.json()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ToolClash CI/CD MCP Release Gate CLI")
    parser.add_argument("--pair", choices=["AB", "AC"], default=None, help="Built-in catalog pair to gate.")
    parser.add_argument("--manifest-a", default=None, help="Path to baseline manifest JSON.")
    parser.add_argument("--manifest-b", default=None, help="Path to candidate manifest JSON.")
    parser.add_argument("--live", action="store_true", help="Run live Gemini 4 Interactions API evaluation.")
    parser.add_argument("--tool-choice", choices=["any", "validated"], default="any")
    parser.add_argument("--url", default=None, help="Optional running ToolClash base URL (e.g. http://127.0.0.1:8080).")
    parser.add_argument("--format", choices=["json", "markdown", "sarif"], default="json")
    parser.add_argument("--sarif-out", default=None, help="Optional path to write SARIF 2.1.0 JSON report.")
    args = parser.parse_args(argv)

    result = _run_remote(args) if args.url else asyncio.run(_run_local(args))

    if args.sarif_out and "sarif" in result:
        Path(args.sarif_out).write_text(json.dumps(result["sarif"], indent=2), encoding="utf-8")

    if args.format == "markdown":
        print(result.get("pr_markdown", ""))
    elif args.format == "sarif":
        print(json.dumps(result.get("sarif", {}), indent=2))
    else:
        print(json.dumps(result, indent=2, ensure_ascii=False))

    return int(result.get("exit_code", 1))


if __name__ == "__main__":
    raise SystemExit(main())

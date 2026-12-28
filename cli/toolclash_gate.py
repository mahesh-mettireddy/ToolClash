#!/usr/bin/env python3
"""Headless CI/CD Release Gate CLI for ToolClash.

Uses the exact same authoritative evaluator & drift_auditor decision engine as main.py.
Supports:
  - Built-in control pairs:  --pair AC (expect 0), --pair AB (expect 2)
  - Explicit manifest pair:  --manifest-a old.json --manifest-b new.json
  - Actual PR git diff mode: --git-diff <base_ref> <head_ref>

Exits:
  0 — PASS_TESTED (safe for declared scope)
  1 — UNVERIFIED (missing semantics, zero checks, or upstream failure)
  2 — HOLD (confirmed break, FORBIDDEN_WRITE, or DISJOINT contract)
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import fnmatch
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from drift_auditor import audit_custom_manifests
from evaluator import PAIR_CATALOGS, SARIF_DRIVER_RULES, build_gate_report, check_manifest_compatibility, decide_run, evaluate_case
from gemini_client import GeminiClient
from schemas import CaptureResult, ManifestValidationError, RunCounts, normalize_manifest


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _git_show_json(ref: str, rel_path: str) -> Any:
    proc = subprocess.run(
        ["git", "show", f"{ref}:{rel_path}"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=30,
    )
    return json.loads(proc.stdout)


async def _run_git_diff(
    base_ref: str,
    head_ref: str,
    manifest_glob: str,
    *,
    run_live_probes: bool = False,
    tool_choice_mode: str = "any",
) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            ["git", "-c", "core.quotepath=false", "diff", "-z", "--name-status", "-M", base_ref, head_ref],
            capture_output=True,
            check=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired as exc:
        msg = f"git diff timed out after {exc.timeout}s."
        return {
            "decision": "UNVERIFIED",
            "exit_code": 1,
            "source": "git_diff",
            "verification_level": "static_schema_and_contract_diff",
            "changed_files": [],
            "reasons": [msg],
            "pr_markdown": f"## ToolClash PR Manifest Diff (`{base_ref[:7]}..{head_ref[:7]}`)\n\nUNVERIFIED: {msg}",
            "sarif": {
                "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
                "version": "2.1.0",
                "runs": [{"tool": {"driver": {"name": "ToolClash", "rules": copy.deepcopy(SARIF_DRIVER_RULES)}}, "results": []}],
            },
        }
    tokens = proc.stdout.decode("utf-8", errors="strict").split("\0")
    changed_entries: list[tuple[str, str, str | None]] = []
    idx = 0
    while idx < len(tokens):
        status = tokens[idx]
        idx += 1
        if not status:
            continue
        if status.startswith(("R", "C")):
            if idx + 1 >= len(tokens):
                break
            old_p, new_p = tokens[idx], tokens[idx + 1]
            idx += 2
            if fnmatch.fnmatch(old_p, manifest_glob) or fnmatch.fnmatch(new_p, manifest_glob):
                changed_entries.append((status[0], old_p, new_p))
        else:
            if idx >= len(tokens):
                break
            p = tokens[idx]
            idx += 1
            if fnmatch.fnmatch(p, manifest_glob):
                changed_entries.append((status[0], p, None))

    if not changed_entries:
        return {
            "decision": "PASS_TESTED",
            "exit_code": 0,
            "source": "git_diff",
            "verification_level": "static_schema_and_contract_diff",
            "changed_files": [],
            "pr_markdown": f"## ToolClash PR Manifest Diff (`{base_ref[:7]}..{head_ref[:7]}`)\n\nNo manifest files matching `{manifest_glob}` changed.",
            "sarif": {
                "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
                "version": "2.1.0",
                "runs": [{"tool": {"driver": {"name": "ToolClash", "rules": copy.deepcopy(SARIF_DRIVER_RULES)}}, "results": []}],
            },
        }

    gc = GeminiClient()
    file_reports: list[dict[str, Any]] = []
    sarif_results: list[dict[str, Any]] = []
    overall_exit = 0
    md_lines = [
        f"## ToolClash PR Manifest Diff (`{base_ref[:7]}..{head_ref[:7]}`)",
        "",
        "| Change | Path | Decision | Exit | Details |",
        "| :---: | :--- | :---: | :---: | :--- |",
    ]

    for status, path_a, path_b in changed_entries:
        display_path = f"{path_a} -> {path_b}" if path_b else path_a
        target_uri = path_b or path_a
        if status == "D":
            overall_exit = max(overall_exit, 2)
            msg = f"Manifest '{path_a}' was deleted; active callers referencing it will break."
            file_reports.append({"path": display_path, "change": "D", "decision": "HOLD", "exit_code": 2, "reasons": [msg]})
            sarif_results.append(
                {
                    "ruleId": "TC003",
                    "level": "error",
                    "message": {"text": msg},
                    "locations": [{"physicalLocation": {"artifactLocation": {"uri": path_a}, "region": {"startLine": 1}}}],
                }
            )
            md_lines.append(f"| `D` | `{display_path}` | `HOLD` | `2` | {msg} |")
            continue

        if status == "A":
            try:
                cand = _git_show_json(head_ref, target_uri)
                specs = normalize_manifest(cand)
                missing_disc: list[str] = []
                for s in specs:
                    ec_meta = s.metadata.get("effect_contract")
                    if isinstance(ec_meta, dict) and isinstance(ec_meta.get("discriminator"), str):
                        props = s.input_schema.get("properties") if isinstance(s.input_schema.get("properties"), dict) else {}
                        if ec_meta["discriminator"] not in props:
                            missing_disc.append(f"{s.name}.{ec_meta['discriminator']}")
                has_contracts = all(isinstance(s.metadata.get("effect_contract"), dict) for s in specs)
                if missing_disc:
                    dec, ec = "HOLD", 2
                    note = f"Added manifest declares missing discriminator property(ies): {missing_disc}"
                    sarif_results.append(
                        {
                            "ruleId": "TC003",
                            "level": "error",
                            "message": {"text": note},
                            "locations": [{"physicalLocation": {"artifactLocation": {"uri": target_uri}, "region": {"startLine": 1}}}],
                        }
                    )
                else:
                    dec, ec, reasons = decide_run(
                        counts=RunCounts(total_cells=0),
                        untrusted_semantics=not has_contracts,
                        extra_unverified_reasons=[f"Added {len(specs)} valid tool(s); zero behavioral probes executed."],
                    )
                    note = "; ".join(reasons)
            except subprocess.TimeoutExpired as exc:
                dec, ec, note = "UNVERIFIED", 1, f"git show timed out after {exc.timeout}s."
            except (ManifestValidationError, json.JSONDecodeError, subprocess.CalledProcessError) as exc:
                dec, ec, note = "HOLD", 2, f"Invalid added manifest: {exc}"
                sarif_results.append(
                    {
                        "ruleId": "TC003",
                        "level": "error",
                        "message": {"text": note},
                        "locations": [{"physicalLocation": {"artifactLocation": {"uri": target_uri}, "region": {"startLine": 1}}}],
                    }
                )
            overall_exit = max(overall_exit, ec)
            file_reports.append({"path": display_path, "change": "A", "decision": dec, "exit_code": ec, "reasons": [note]})
            md_lines.append(f"| `A` | `{display_path}` | `{dec}` | `{ec}` | {note} |")
            continue

        # Modified ('M') or Renamed ('R')
        try:
            old_manifest = _git_show_json(base_ref, path_a)
            new_manifest = _git_show_json(head_ref, target_uri)
            audit = await audit_custom_manifests(
                old_manifest,
                new_manifest,
                gemini_client=gc,
                run_live_probes=run_live_probes,
                tool_choice_mode=tool_choice_mode,
                artifact_uri=target_uri,
            )
            dec, ec = audit.decision, audit.exit_code
            note = "; ".join(audit.reasons) if audit.reasons else audit.findings[0].summary
            if audit.export and audit.export.sarif.get("runs"):
                sarif_results.extend(audit.export.sarif["runs"][0].get("results", []))
        except subprocess.TimeoutExpired as exc:
            dec, ec, note = "UNVERIFIED", 1, f"git show timed out after {exc.timeout}s."
        except (ManifestValidationError, json.JSONDecodeError, subprocess.CalledProcessError) as exc:
            dec, ec, note = "HOLD", 2, f"Manifest diff error: {exc}"
            sarif_results.append(
                {
                    "ruleId": "TC003",
                    "level": "error",
                    "message": {"text": note},
                    "locations": [{"physicalLocation": {"artifactLocation": {"uri": target_uri}, "region": {"startLine": 1}}}],
                }
            )
        overall_exit = max(overall_exit, ec)
        file_reports.append({"path": display_path, "change": status, "decision": dec, "exit_code": ec, "reasons": [note]})
        md_lines.append(f"| `{status}` | `{display_path}` | `{dec}` | `{ec}` | {note} |")

    overall_decision = "HOLD" if overall_exit == 2 else ("UNVERIFIED" if overall_exit == 1 else "PASS_TESTED")
    return {
        "decision": overall_decision,
        "exit_code": overall_exit,
        "source": "git_diff",
        "verification_level": "static_schema_and_contract_diff",
        "changed_files": file_reports,
        "pr_markdown": "\n".join(md_lines),
        "sarif": {
            "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
            "version": "2.1.0",
            "runs": [
                {
                    "tool": {"driver": {"name": "ToolClash", "rules": copy.deepcopy(SARIF_DRIVER_RULES)}},
                    "results": sarif_results,
                }
            ],
        },
    }


async def _run_local(args: argparse.Namespace) -> dict[str, Any]:
    if args.git_diff:
        return await _run_git_diff(
            args.git_diff[0],
            args.git_diff[1],
            args.manifest_glob,
            run_live_probes=bool(args.live),
            tool_choice_mode=args.tool_choice,
        )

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
            artifact_uri=str(args.manifest_b),
        )
        assert audit.export is not None and audit.counts is not None
        return {
            "run_id": audit.run_id,
            "decision": audit.decision,
            "exit_code": audit.exit_code,
            "source": audit.scan_source,
            "verification_level": audit.verification_level,
            "counts": audit.counts.model_dump(),
            "reasons": audit.reasons,
            "pr_markdown": audit.export.pr_markdown,
            "sarif": audit.export.sarif,
            "export": audit.export.model_dump(),
        }

    pair = args.pair or "AB"
    id_x, id_y = PAIR_CATALOGS[pair]
    specs_x = normalize_manifest(_load_json(ROOT_DIR / "data" / "manifests" / f"{id_x}.json"))
    specs_y = normalize_manifest(_load_json(ROOT_DIR / "data" / "manifests" / f"{id_y}.json"))
    requests_list = _load_json(ROOT_DIR / "data" / "inputs" / "requests.json")
    fixtures = _load_json(ROOT_DIR / "data" / "fixtures" / "authored.json")

    if args.live:
        gc = GeminiClient()

        async def _run_one(case: dict[str, Any]) -> Any:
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
                scope="release_gate",
                total_scope_cases=len(requests_list),
            )

        results = await asyncio.gather(*(_run_one(c) for c in requests_list))
        compat_breaks = check_manifest_compatibility(specs_x, specs_y, artifact_uri=f"data/manifests/{id_y}.json")
        return build_gate_report(pair, results, source="live", expected_total_cases=len(requests_list), compat_breaks=compat_breaks)

    results = [
        evaluate_case(
            pair=pair,
            case=case,
            specs_x=specs_x,
            specs_y=specs_y,
            capture_x=CaptureResult.model_validate(fixtures[case["id"]][id_x]),
            capture_y=CaptureResult.model_validate(fixtures[case["id"]][id_y]),
            tool_choice_mode=args.tool_choice,
            scope="release_gate",
            total_scope_cases=len(requests_list),
        )
        for case in requests_list
    ]
    compat_breaks = check_manifest_compatibility(specs_x, specs_y, artifact_uri=f"data/manifests/{id_y}.json")
    return build_gate_report(pair, results, source="authored_fixture", expected_total_cases=len(requests_list), compat_breaks=compat_breaks)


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

    try:
        with httpx.Client(timeout=180.0) as client:
            resp = client.post(url, json=body, headers=headers)
            resp.raise_for_status()
            return resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        print(json.dumps({"decision": "UNVERIFIED", "exit_code": 1, "error": str(exc)}), file=sys.stderr)
        raise SystemExit(1) from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ToolClash CI/CD MCP Release Gate CLI")
    parser.add_argument("--pair", choices=["AB", "AC"], default=None, help="Built-in catalog pair to gate.")
    parser.add_argument("--manifest-a", default=None, help="Path to baseline manifest JSON.")
    parser.add_argument("--manifest-b", default=None, help="Path to candidate manifest JSON.")
    parser.add_argument("--git-diff", nargs=2, metavar=("BASE_REF", "HEAD_REF"), default=None, help="Compare actual changed/renamed/added/deleted manifests between git refs.")
    parser.add_argument("--manifest-glob", default="data/manifests/*.json", help="Glob pattern for --git-diff.")
    parser.add_argument("--live", action="store_true", help="Run live Gemini 4 Interactions API evaluation.")
    parser.add_argument("--tool-choice", choices=["any", "validated"], default="any")
    parser.add_argument("--url", default=None, help="Optional running ToolClash base URL (e.g. http://127.0.0.1:8080).")
    parser.add_argument("--format", choices=["json", "markdown", "sarif"], default="json")
    parser.add_argument("--sarif-out", default=None, help="Optional path to write SARIF 2.1.0 JSON report.")
    parser.add_argument("--markdown-out", default=None, help="Optional path to write PR Markdown summary.")
    args = parser.parse_args(argv)

    if args.url and args.git_diff:
        print(json.dumps({"decision": "UNVERIFIED", "exit_code": 1, "error": "--url cannot be combined with --git-diff; run --git-diff locally."}), file=sys.stderr)
        return 1

    result = _run_remote(args) if args.url else asyncio.run(_run_local(args))

    if args.sarif_out and "sarif" in result:
        sarif_path = Path(args.sarif_out)
        sarif_path.parent.mkdir(parents=True, exist_ok=True)
        sarif_path.write_text(json.dumps(result["sarif"], indent=2), encoding="utf-8")
    if args.markdown_out and "pr_markdown" in result:
        md_path = Path(args.markdown_out)
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(result["pr_markdown"], encoding="utf-8")

    if args.format == "markdown":
        print(result.get("pr_markdown", ""))
    elif args.format == "sarif":
        print(json.dumps(result.get("sarif", {}), indent=2))
    else:
        print(json.dumps(result, indent=2, ensure_ascii=False))

    return int(result.get("exit_code", 1))


if __name__ == "__main__":
    raise SystemExit(main())

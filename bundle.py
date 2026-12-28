#!/usr/bin/env python3
"""Deterministic frontend bundler for ToolClash (strict CSP, zero inline assets).

Copies web/{index.html,styles.css,app.js} into static/ with SHA-256 cache-busting
query parameters and fails fast if inline <script> or <style> blocks exist.
Pass --check to verify static/ matches web/ without modifying files.
"""

from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
WEB_DIR = ROOT_DIR / "web"
STATIC_DIR = ROOT_DIR / "static"

INLINE_SCRIPT_RE = re.compile(r"<script(?!\s[^>]*\bsrc=)[^>]*>", re.IGNORECASE)
INLINE_STYLE_RE = re.compile(r"<style\b[^>]*>", re.IGNORECASE)
INLINE_STYLE_ATTR_RE = re.compile(r"""\bstyle\s*=\s*["']""", re.IGNORECASE)
INLINE_EVENT_ATTR_RE = re.compile(r"""\bon[a-z]+\s*=\s*["']""", re.IGNORECASE)
DANGEROUS_JS_SINK_RE = re.compile(r"\b(?:innerHTML|outerHTML|insertAdjacentHTML|document\.write)\b|\beval\s*\(")


def _sha8(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()[:8]


def _read_lf_bytes(path: Path) -> bytes:
    return path.read_bytes().replace(b"\r\n", b"\n")


def _render_outputs() -> tuple[bytes, bytes, bytes, dict[str, str]]:
    for name in ("index.html", "styles.css", "app.js"):
        if not (WEB_DIR / name).exists():
            raise FileNotFoundError(f"Missing frontend source file: {WEB_DIR / name}")

    css_bytes = _read_lf_bytes(WEB_DIR / "styles.css")
    js_bytes = _read_lf_bytes(WEB_DIR / "app.js")
    html_text = _read_lf_bytes(WEB_DIR / "index.html").decode("utf-8")

    if INLINE_SCRIPT_RE.search(html_text):
        raise ValueError("CSP violation: inline <script> detected in web/index.html")
    if INLINE_STYLE_RE.search(html_text):
        raise ValueError("CSP violation: inline <style> detected in web/index.html")
    if INLINE_STYLE_ATTR_RE.search(html_text):
        raise ValueError("CSP violation: inline style= attribute detected in web/index.html")
    if INLINE_EVENT_ATTR_RE.search(html_text):
        raise ValueError("CSP violation: inline on*= handler detected in web/index.html")
    if DANGEROUS_JS_SINK_RE.search(js_bytes.decode("utf-8")):
        raise ValueError("Security violation: dangerous DOM sink detected in web/app.js")

    css_hash = _sha8(css_bytes)
    js_hash = _sha8(js_bytes)

    bundled_html = html_text.replace(
        'href="/static/styles.css"',
        f'href="/static/styles.css?v={css_hash}"',
    ).replace(
        'src="/static/app.js"',
        f'src="/static/app.js?v={js_hash}"',
    )
    html_bytes = bundled_html.encode("utf-8")
    manifest = {
        "styles.css": css_hash,
        "app.js": js_hash,
        "index.html": _sha8(html_bytes),
    }
    return html_bytes, css_bytes, js_bytes, manifest


def build() -> dict[str, str]:
    html_bytes, css_bytes, js_bytes, manifest = _render_outputs()
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    (STATIC_DIR / "styles.css").write_bytes(css_bytes)
    (STATIC_DIR / "app.js").write_bytes(js_bytes)
    (STATIC_DIR / "index.html").write_bytes(html_bytes)
    print(f"Built static/ bundle: styles.css?v={manifest['styles.css']}, app.js?v={manifest['app.js']}, index.html={manifest['index.html']}")
    return manifest


def check() -> int:
    html_bytes, css_bytes, js_bytes, _ = _render_outputs()
    expected = {
        "index.html": html_bytes,
        "styles.css": css_bytes,
        "app.js": js_bytes,
    }
    mismatches: list[str] = []
    for name, content in expected.items():
        path = STATIC_DIR / name
        if not path.exists() or _read_lf_bytes(path) != content:
            mismatches.append(name)
    if mismatches:
        print(f"Bundle check FAILED — out of sync: {', '.join(mismatches)}", file=sys.stderr)
        return 1
    print("Bundle check OK — static/ matches web/ byte-for-byte.")
    return 0


if __name__ == "__main__":
    if "--check" in sys.argv[1:]:
        raise SystemExit(check())
    build()

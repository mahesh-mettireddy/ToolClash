#!/usr/bin/env python3
"""Deterministic frontend bundler for ToolClash (strict CSP, zero inline assets).

Copies web/{index.html,styles.css,app.js} into static/ with SHA-256 cache-busting
query parameters and fails fast if inline <script> or <style> blocks exist.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
WEB_DIR = ROOT_DIR / "web"
STATIC_DIR = ROOT_DIR / "static"

INLINE_SCRIPT_RE = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>", re.IGNORECASE)
INLINE_STYLE_RE = re.compile(r"<style\b[^>]*>", re.IGNORECASE)


def _sha8(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()[:8]


def build() -> dict[str, str]:
    required = ("index.html", "styles.css", "app.js")
    for name in required:
        if not (WEB_DIR / name).exists():
            raise FileNotFoundError(f"Missing frontend source file: {WEB_DIR / name}")

    STATIC_DIR.mkdir(parents=True, exist_ok=True)

    css_bytes = (WEB_DIR / "styles.css").read_bytes()
    js_bytes = (WEB_DIR / "app.js").read_bytes()
    html_text = (WEB_DIR / "index.html").read_text(encoding="utf-8")

    if INLINE_SCRIPT_RE.search(html_text):
        raise ValueError("CSP violation: inline <script> detected in web/index.html")
    if INLINE_STYLE_RE.search(html_text):
        raise ValueError("CSP violation: inline <style> detected in web/index.html")

    css_hash = _sha8(css_bytes)
    js_hash = _sha8(js_bytes)

    bundled_html = html_text.replace(
        'href="/static/styles.css"',
        f'href="/static/styles.css?v={css_hash}"',
    ).replace(
        'src="/static/app.js"',
        f'src="/static/app.js?v={js_hash}"',
    )

    (STATIC_DIR / "styles.css").write_bytes(css_bytes)
    (STATIC_DIR / "app.js").write_bytes(js_bytes)
    (STATIC_DIR / "index.html").write_text(bundled_html, encoding="utf-8")

    manifest = {
        "styles.css": css_hash,
        "app.js": js_hash,
        "index.html": _sha8(bundled_html.encode("utf-8")),
    }
    print(f"Built static/ bundle: styles.css?v={css_hash}, app.js?v={js_hash}, index.html={manifest['index.html']}")
    return manifest


if __name__ == "__main__":
    build()

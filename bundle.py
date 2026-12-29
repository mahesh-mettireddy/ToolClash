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
SHOP_WEB_DIR = ROOT_DIR / "shop" / "web"

INLINE_SCRIPT_RE = re.compile(r"<script(?![^>]*\s+src\s*=)[^>]*>", re.IGNORECASE)
INLINE_SCRIPT_BODY_RE = re.compile(r"<script\b[^>]*>(?!\s*</script>)", re.IGNORECASE)
INLINE_STYLE_RE = re.compile(r"<style\b[^>]*>", re.IGNORECASE)
INLINE_STYLE_ATTR_RE = re.compile(r"""\bstyle\s*=\s*["']""", re.IGNORECASE)
INLINE_EVENT_ATTR_RE = re.compile(r"""\bon[a-z]+\s*=\s*["']""", re.IGNORECASE)
DANGEROUS_JS_SINK_RE = re.compile(
    r"\b(?:innerHTML|outerHTML|insertAdjacentHTML|document\.write)\b"
    r"|\beval\s*\("
    r"|\bnew\s+Function\s*\("
    r"|\bset(?:Timeout|Interval)\s*\(\s*[\"'`]"
)


def _sha8(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()[:8]


def _read_lf_bytes(path: Path) -> bytes:
    return path.read_bytes().replace(b"\r\n", b"\n")


def _validate_csp(name: str, html_text: str, js_text: str) -> None:
    if INLINE_SCRIPT_RE.search(html_text) or INLINE_SCRIPT_BODY_RE.search(html_text):
        raise ValueError(f"CSP violation: inline <script> detected in {name}")
    if INLINE_STYLE_RE.search(html_text):
        raise ValueError(f"CSP violation: inline <style> detected in {name}")
    if INLINE_STYLE_ATTR_RE.search(html_text):
        raise ValueError(f"CSP violation: inline style= attribute detected in {name}")
    if INLINE_EVENT_ATTR_RE.search(html_text):
        raise ValueError(f"CSP violation: inline on*= handler detected in {name}")
    if DANGEROUS_JS_SINK_RE.search(js_text):
        raise ValueError(f"Security violation: dangerous DOM sink detected in {name}")


def _render_shop_html() -> tuple[Path | None, bytes | None, dict[str, str]]:
    if not SHOP_WEB_DIR.exists():
        return None, None, {}
    html_path = SHOP_WEB_DIR / "index.html"
    css_path = SHOP_WEB_DIR / "styles.css"
    js_path = SHOP_WEB_DIR / "app.js"
    if not (html_path.exists() and css_path.exists() and js_path.exists()):
        return None, None, {}
    html_text = _read_lf_bytes(html_path).decode("utf-8")
    css_bytes = _read_lf_bytes(css_path)
    js_bytes = _read_lf_bytes(js_path)
    _validate_csp("shop/web/index.html+app.js", html_text, js_bytes.decode("utf-8"))
    css_hash = _sha8(css_bytes)
    js_hash = _sha8(js_bytes)
    stamped = re.sub(
        r'href="/static/styles\.css(?:\?v=[0-9a-f]{8})?"',
        f'href="/static/styles.css?v={css_hash}"',
        html_text,
    )
    stamped = re.sub(
        r'src="/static/app\.js(?:\?v=[0-9a-f]{8})?"',
        f'src="/static/app.js?v={js_hash}"',
        stamped,
    )
    return html_path, stamped.encode("utf-8"), {"shop/styles.css": css_hash, "shop/app.js": js_hash}


def _validate_shop_csp() -> None:
    _render_shop_html()


def _render_outputs() -> tuple[dict[str, bytes], dict[str, str]]:
    for name in ("index.html", "styles.css", "app.js"):
        if not (WEB_DIR / name).exists():
            raise FileNotFoundError(f"Missing frontend source file: {WEB_DIR / name}")

    css_bytes = _read_lf_bytes(WEB_DIR / "styles.css")
    js_bytes = _read_lf_bytes(WEB_DIR / "app.js")
    html_text = _read_lf_bytes(WEB_DIR / "index.html").decode("utf-8")
    _validate_csp("web/index.html+app.js", html_text, js_bytes.decode("utf-8"))
    _validate_shop_csp()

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
    outputs: dict[str, bytes] = {
        "index.html": html_bytes,
        "styles.css": css_bytes,
        "app.js": js_bytes,
    }
    manifest = {
        "styles.css": css_hash,
        "app.js": js_hash,
        "index.html": _sha8(html_bytes),
    }

    # Include standalone replay bench assets when present under web/
    if all((WEB_DIR / n).exists() for n in ("replay.html", "replay.css", "replay.js")):
        rcss = _read_lf_bytes(WEB_DIR / "replay.css")
        rjs = _read_lf_bytes(WEB_DIR / "replay.js")
        rhtml_text = _read_lf_bytes(WEB_DIR / "replay.html").decode("utf-8")
        _validate_csp("web/replay.html+replay.js", rhtml_text, rjs.decode("utf-8"))
        rcss_hash = _sha8(rcss)
        rjs_hash = _sha8(rjs)
        rhtml_bundled = rhtml_text.replace(
            'href="replay.css"',
            f'href="replay.css?v={rcss_hash}"',
        ).replace(
            'src="replay.js"',
            f'src="replay.js?v={rjs_hash}"',
        )
        rhtml = rhtml_bundled.encode("utf-8")
        outputs["replay.html"] = rhtml
        outputs["replay.css"] = rcss
        outputs["replay.js"] = rjs
        manifest["replay.html"] = _sha8(rhtml)
        manifest["replay.css"] = rcss_hash
        manifest["replay.js"] = rjs_hash

    return outputs, manifest


def build() -> dict[str, str]:
    outputs, manifest = _render_outputs()
    shop_html_path, shop_html_bytes, shop_manifest = _render_shop_html()
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    for name, content in outputs.items():
        (STATIC_DIR / name).write_bytes(content)
    if shop_html_path is not None and shop_html_bytes is not None:
        shop_html_path.write_bytes(shop_html_bytes)
        manifest.update(shop_manifest)
    print(f"Built static/ bundle: {', '.join(f'{k}={v}' for k, v in manifest.items())}")
    return manifest


def check() -> int:
    outputs, _ = _render_outputs()
    shop_html_path, shop_html_bytes, _ = _render_shop_html()
    mismatches: list[str] = []
    for name, content in outputs.items():
        path = STATIC_DIR / name
        if not path.exists() or _read_lf_bytes(path) != content:
            mismatches.append(name)
    if shop_html_path is not None and shop_html_bytes is not None:
        if _read_lf_bytes(shop_html_path) != shop_html_bytes:
            mismatches.append("shop/web/index.html")
    if mismatches:
        print(f"Bundle check FAILED — out of sync: {', '.join(mismatches)}", file=sys.stderr)
        return 1
    print(f"Bundle check OK — static/ matches web/ byte-for-byte ({len(outputs)} files).")
    return 0


if __name__ == "__main__":
    if "--check" in sys.argv[1:]:
        raise SystemExit(check())
    build()

# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Live HTTP and security-header smoke checks for the containerized full-stack runtime."""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request

BASE_URL = os.environ.get("E2E_BASE_URL", "http://127.0.0.1:3001").rstrip("/")


def fetch(path: str) -> tuple[int, dict[str, str], str]:
    url = f"{BASE_URL}{path}"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            headers = {k.lower(): v for k, v in resp.headers.items()}
            body = resp.read().decode("utf-8", errors="replace")
            return resp.status, headers, body
    except urllib.error.HTTPError as exc:
        headers = {k.lower(): v for k, v in exc.headers.items()}
        body = exc.read().decode("utf-8", errors="replace")
        return exc.code, headers, body


def assert_security_headers(headers: dict[str, str], path: str, *, require_csp: bool) -> None:
    assert headers.get("x-content-type-options") == "nosniff", (
        f"{path}: expected X-Content-Type-Options=nosniff, got {headers.get('x-content-type-options')!r}"
    )
    assert headers.get("x-frame-options") == "DENY", (
        f"{path}: expected X-Frame-Options=DENY, got {headers.get('x-frame-options')!r}"
    )
    assert headers.get("referrer-policy") == "strict-origin-when-cross-origin", (
        f"{path}: expected Referrer-Policy=strict-origin-when-cross-origin, "
        f"got {headers.get('referrer-policy')!r}"
    )
    if require_csp:
        csp = headers.get("content-security-policy", "")
        for directive in (
            "default-src 'self'",
            "script-src 'self'",
            "frame-ancestors 'none'",
            "base-uri 'self'",
            "form-action 'self'",
        ):
            assert directive in csp, f"{path}: missing CSP directive {directive!r} in {csp!r}"


def main() -> int:
    # 1. SPA root HTML, security headers, CSP, and no-cache policy
    status, headers, html = fetch("/")
    assert status == 200, f"GET / returned {status}"
    assert_security_headers(headers, "/", require_csp=True)
    cache_control = headers.get("cache-control", "")
    assert "no-cache" in cache_control, f"GET / expected no-cache, got {cache_control!r}"

    # 2. Discover a real fingerprinted asset under /assets/ from served HTML
    asset_match = re.search(r'(?:src|href)="(/assets/[^"]+)"', html)
    assert asset_match is not None, "Could not discover a /assets/* reference in served HTML"
    asset_path = asset_match.group(1)
    a_status, a_headers, _ = fetch(asset_path)
    assert a_status == 200, f"GET {asset_path} returned {a_status}"
    assert_security_headers(a_headers, asset_path, require_csp=False)
    a_cache = a_headers.get("cache-control", "")
    assert "immutable" in a_cache and "max-age=31536000" in a_cache, (
        f"GET {asset_path} expected immutable max-age=31536000, got {a_cache!r}"
    )

    # 3. Nginx /healthz probe
    h_status, h_headers, h_body = fetch("/healthz")
    assert h_status == 200, f"GET /healthz returned {h_status}"
    assert h_body.strip() == "ok", f"GET /healthz unexpected body: {h_body!r}"
    assert_security_headers(h_headers, "/healthz", require_csp=False)

    # 4. Backend API health via Nginx same-origin /api/ proxy
    api_status, _, api_body = fetch("/api/v1/health")
    assert api_status == 200, f"GET /api/v1/health returned {api_status}"
    payload = json.loads(api_body)
    assert payload.get("status") == "healthy", f"Unexpected API health status: {payload!r}"
    assert payload.get("auth_required") is True, f"Unexpected auth_required: {payload!r}"

    print(f"SMOKE_OK base_url={BASE_URL} asset={asset_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

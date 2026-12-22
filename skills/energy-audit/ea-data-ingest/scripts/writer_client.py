from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Callable
from urllib.parse import urlparse


def post_write_plan(
    write_url: str,
    payload: dict[str, Any],
    *,
    token: str | None = None,
    timeout: float = 30.0,
    urlopen: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("写入请求体必须是 JSON 对象")
    parsed = urlparse(write_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("write_url 必须是有效的 http/https 地址")
    if timeout <= 0:
        raise ValueError("timeout 必须大于 0")

    body = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "Accept": "application/json",
        "User-Agent": "ea-data-ingest/0.1.0",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        write_url,
        data=body,
        headers=headers,
        method="POST",
    )
    opener = urlopen or urllib.request.urlopen
    try:
        with opener(request, timeout=timeout) as response:
            status = getattr(response, "status", None) or response.getcode()
            response_headers = getattr(response, "headers", None)
            raw_body = response.read()
        return {
            "ok": 200 <= int(status) < 300,
            "http_status": int(status),
            "response": _decode_response(raw_body, response_headers),
            "error": None,
        }
    except urllib.error.HTTPError as exc:
        response_headers = getattr(exc, "headers", None)
        try:
            raw_body = exc.read()
        except OSError:
            raw_body = b""
        return {
            "ok": False,
            "http_status": exc.code,
            "response": _decode_response(raw_body, response_headers),
            "error": f"HTTP {exc.code}",
        }
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        return {
            "ok": False,
            "http_status": None,
            "response": None,
            "error": f"请求失败: {reason}",
        }


def _decode_response(raw_body: bytes, headers: Any) -> Any:
    charset = None
    if headers is not None and hasattr(headers, "get_content_charset"):
        charset = headers.get_content_charset()
    text = raw_body.decode(charset or "utf-8", errors="replace")
    if not text.strip():
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text

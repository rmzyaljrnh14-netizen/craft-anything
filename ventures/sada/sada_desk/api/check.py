"""Diagnostics: GET /check renders one real turn through the same code path.

The page exists so a person can see whether the function itself works without
opening developer tools. It performs one bounded turn against the configured
mode; it never accepts input and never echoes a key.
"""

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import server  # noqa: E402


def escape(text):
    """Minimal HTML escaping; the page never interpolates anything else."""
    table = str.maketrans({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"})
    return str(text).translate(table)


def _probe():
    report = {
        "schema": 1,
        "mode": os.environ.get("SADA_MOCK", "").strip() in ("1", "true") and "demo" or "live",
        "server_key": bool(
            os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("OPENAI_API_KEY")
        ),
        "site_key_required": bool(os.environ.get("SADA_SITE_KEY")),
        "profiles": [p["key"] for p in server.profiles_for_ui()],
    }
    try:
        data = server.answer(
            {"profile": "terse", "messages": [{"role": "user", "content": "ping"}]}
        )
        report["turn"] = "ok"
        report["reply_chars"] = len(data["reply"])
        report["steering"] = data["steering"]
        report["model"] = data["model"]
    except Exception as error:  # diagnostics must never raise
        report["turn"] = "error"
        report["error"] = f"{type(error).__name__}: {error}"
    return report


def app(environ, start_response):
    if environ.get("REQUEST_METHOD") not in ("GET", "HEAD"):
        start_response("405 Method Not Allowed", [("Allow", "GET"), ("Content-Length", "0")])
        return [b""]
    body = (
        "<!doctype html><html lang=\"ar\" dir=\"rtl\"><meta charset=\"utf-8\">"
        "<title>سدّة · فحص</title><style>body{font:15px/1.6 ui-monospace,monospace;"
        "margin:28px;color:#14161a}pre{background:#f6f4ef;border:1px solid #cfc8b8;"
        "border-radius:10px;padding:14px;white-space:pre-wrap;overflow-wrap:anywhere}</style>"
        "<h1 style=\"font:600 20px system-ui\">فحص الوظيفة</h1>"
        "<pre>" + escape(json.dumps(_probe(), ensure_ascii=False, indent=2)) + "</pre>"
        "</html>"
    ).encode()
    start_response(
        "200 OK",
        [
            ("Content-Type", "text/html; charset=utf-8"),
            ("Content-Length", str(len(body))),
            ("Cache-Control", "no-store"),
            ("X-Content-Type-Options", "nosniff"),
        ],
    )
    return [body if environ.get("REQUEST_METHOD") == "GET" else b""]

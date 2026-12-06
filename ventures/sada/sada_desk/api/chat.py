"""Vercel WSGI Function: /api  (POST a chat turn, GET the profile list).

Everything it imports lives next to this file, because Vercel bundles only the
function directory (``api/``) with its siblings. The tests import this module
from a clean ``sys.path`` to keep that property true.
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import server  # noqa: E402

REASONS = {
    200: "OK",
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden",
    405: "Method Not Allowed",
    429: "Too Many Requests",
    502: "Bad Gateway",
    504: "Gateway Timeout",
}


def _finish(start_response, status, data, extra=None):
    status, headers, body = server.encode(status, data, extra)
    start_response(f"{status} {REASONS.get(status, 'Error')}", headers)
    return [body]


def app(environ, start_response):
    method = environ.get("REQUEST_METHOD", "GET")
    if not server._same_origin(environ):
        return _finish(start_response, 403, {"error": "cross-site request"})
    if method == "GET":
        return _finish(
            start_response,
            200,
            {
                "schema": 1,
                "profiles": server.profiles_for_ui(),
                "disclosure": server.DISCLOSURE,
                "server_key": bool(
                    os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("OPENAI_API_KEY")
                ),
                "server_mode": os.environ.get("SADA_MOCK", "").strip() in ("1", "true"),
                "site_key_required": bool(os.environ.get("SADA_SITE_KEY")),
            },
            {"Cache-Control": "public, max-age=0, must-revalidate"},
        )
    if method != "POST":
        return _finish(start_response, 405, {"error": "method not allowed"}, {"Allow": "GET, POST"})
    try:
        payload = server.read_body(environ)
    except server.steering.PolicyError as error:
        return _finish(start_response, 400, {"error": str(error)})
    status, data, extra = server.respond(payload, client=server.client_of(environ))
    return _finish(start_response, status, data, extra)

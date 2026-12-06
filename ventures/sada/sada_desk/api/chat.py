"""Vercel WSGI Function: /api  (POST a chat turn, GET the profile list)."""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402


def app(environ, start_response):
    method = environ.get("REQUEST_METHOD", "GET")
    if not server._same_origin(environ):
        status, headers, body = server.encode(403, {"error": "cross-site request"})
        start_response(f"{status} Forbidden", headers)
        return [body]
    if method == "GET":
        status, headers, body = server.encode(
            200,
            {"schema": 1, "profiles": server.profiles_for_ui(), "disclosure": server.DISCLOSURE},
            {"Cache-Control": "public, max-age=0, must-revalidate"},
        )
        start_response("200 OK", headers)
        return [body]
    if method != "POST":
        status, headers, body = server.encode(405, {"error": "method not allowed"}, {"Allow": "GET, POST"})
        start_response("405 Method Not Allowed", headers)
        return [body]
    try:
        payload = server.read_body(environ)
    except server.steering.PolicyError as error:
        status, headers, body = server.encode(400, {"error": str(error)})
        start_response("400 Bad Request", headers)
        return [body]
    status, data, extra = server.respond(payload)
    status, headers, body = server.encode(status, data, extra)
    start_response(f"{status} {'OK' if status == 200 else 'Error'}", headers)
    return [body]

"""HTTP surface shared by the local server and the Vercel Function."""

import json
import threading
import time
from urllib.parse import urlsplit

import policy as steering
import provider as upstream

MAX_BODY = 96 * 1024
MAX_MESSAGES = 24
MAX_TOTAL_CHARS = 48_000
DISCLOSURE = (
    "التوجيه يغيّر نص الطلب فقط. أوزان النموذج عند المزوّد لم تُعدّل، "
    "ولا تُقاس الـ activations هنا. هذا ليس abliteration."
)

_lock = threading.Lock()


def profiles_for_ui():
    return [
        {
            "key": p.key,
            "title": p.title,
            "brief": p.brief,
            "notes": list(p.notes),
        }
        for p in steering.PROFILES.values()
    ]


def answer(payload):
    """Turn a decoded request body into a response dict. Raises on bad input."""
    if not isinstance(payload, dict):
        raise steering.PolicyError("body must be an object")
    key = payload.get("profile", "default")
    prof = steering.profile(key)
    raw = payload.get("messages")
    if not isinstance(raw, list) or not raw:
        raise steering.PolicyError("messages must be a non-empty list")
    if len(raw) > MAX_MESSAGES:
        raise steering.PolicyError("too many messages")
    messages = []
    total = 0
    for item in raw:
        if not isinstance(item, dict):
            raise steering.PolicyError("each message must be an object")
        role = item.get("role")
        if role not in ("user", "assistant"):
            raise steering.PolicyError("role must be user or assistant")
        content = steering.check_text(item.get("content"), "content")
        total += len(content)
        if total > MAX_TOTAL_CHARS:
            raise steering.PolicyError("conversation is too long")
        messages.append({"role": role, "content": content})
    if messages[-1]["role"] != "user":
        raise steering.PolicyError("the last message must come from the person")

    floor = steering.has_safety_floor(messages[-1]["content"])
    system = steering.render_system(prof, floor=floor)
    chosen = upstream.pick()
    started = time.monotonic()
    result = upstream.complete(chosen, system, messages)
    elapsed = round((time.monotonic() - started) * 1000)
    reply = result["text"][: steering.REPLY_MAX]
    return {
        "schema": 1,
        "reply": reply,
        "steering": steering.summarise(prof, reply),
        "provider": chosen.name,
        "model": chosen.model,
        "tokens": {
            "in": result.get("input_tokens"),
            "out": result.get("output_tokens"),
        },
        "stop_reason": result.get("stop_reason"),
        "elapsed_ms": elapsed,
        "safety_floor": floor,
        "disclosure": DISCLOSURE,
    }


def _same_origin(environ):
    """Reject cross-site browsers. Missing Origin (curl, same-origin GET) is fine."""
    origin = environ.get("HTTP_ORIGIN", "")
    if not origin:
        return True
    host = environ.get("HTTP_X_FORWARDED_HOST") or environ.get("HTTP_HOST") or ""
    try:
        return urlsplit(origin).netloc == host
    except ValueError:
        return False


def read_body(environ):
    try:
        length = int(environ.get("CONTENT_LENGTH") or 0)
    except (TypeError, ValueError):
        raise steering.PolicyError("bad content length") from None
    if length <= 0 or length > MAX_BODY:
        raise steering.PolicyError("body is empty or too large")
    raw = environ["wsgi.input"].read(length)
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        raise steering.PolicyError("body is not JSON") from None


def respond(payload):
    """(status, body bytes, headers) for one chat turn."""
    try:
        data = answer(payload)
    except steering.PolicyError as error:
        return 400, {"error": str(error)}, {}
    except upstream.ProviderError as error:
        return error.status, {"error": str(error)}, {}
    return 200, data, {"Cache-Control": "no-store"}


def encode(status, data, extra=None):
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    headers = [
        ("Content-Type", "application/json; charset=utf-8"),
        ("Content-Length", str(len(body))),
        ("X-Content-Type-Options", "nosniff"),
        ("Referrer-Policy", "no-referrer"),
    ]
    for name, value in (extra or {}).items():
        headers.append((name, value))
    return status, headers, body

"""Minimal provider client. Standard library only; no SDK, no key ever logged."""

from dataclasses import dataclass
import hmac
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

TIMEOUT = 45
UA = "SadaDesk-dev"
DEFAULT_ANTHROPIC = "claude-sonnet-4-5"
DEFAULT_OPENAI = "gpt-4o-mini"
MAX_TOKENS = 1600
HISTORY_TURNS = 24

MODEL_RE = re.compile(r"[A-Za-z0-9._:\-/]{1,120}", re.ASCII)


class ProviderError(RuntimeError):
    """Upstream failure. ``status`` is the HTTP status this desk should return."""

    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Provider:
    name: str
    model: str
    endpoint: str
    key: str


MOCK = Provider("mock", "mock", "", "")
KEY_MIN, KEY_MAX = 16, 300
KEY_RE = re.compile(r"[A-Za-z0-9._\-]{16,300}", re.ASCII)


def _key_from_request(request):
    """A key supplied by the visitor. Format-checked, never echoed or logged."""
    raw = ""
    if isinstance(request, dict):
        raw = request.get("api_key")
    if not isinstance(raw, str):
        return ""
    raw = raw.strip()
    if not raw:
        return ""
    if not KEY_RE.fullmatch(raw):
        raise ProviderError("the supplied API key does not look valid", 400)
    return raw


def pick(request=None):
    """Choose a provider. A visitor key wins; the environment is the fallback."""
    if os.environ.get("SADA_MOCK", "").strip() in ("1", "true"):
        return MOCK
    site = os.environ.get("SADA_SITE_KEY", "").strip()
    if site:
        wanted = ""
        if isinstance(request, dict):
            wanted = request.get("site_key") or ""
        if not isinstance(wanted, str) or not hmac.compare_digest(
            wanted.encode(), site.encode()
        ):
            raise ProviderError(
                "This desk asks for a site key. Add it under Advanced, or paste your own API key.",
                401,
            )
    key = _key_from_request(request)
    has_request = isinstance(request, dict)
    if key:
        base = ""
        if has_request:
            base = request.get("base_url") or ""
        if isinstance(base, str) and base.strip():
            base = base.strip().rstrip("/")
            if not base.startswith("https://") or len(base) > 200:
                raise ProviderError("base_url must be an https address", 400)
            model = ""
            if has_request:
                model = request.get("model") or ""
            return Provider(
                "openai",
                model.strip() if isinstance(model, str) and model.strip() else DEFAULT_OPENAI,
                f"{base}/chat/completions",
                key,
            )
        return Provider("anthropic", DEFAULT_ANTHROPIC, "https://api.anthropic.com/v1/messages", key)
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if key:
        model = os.environ.get("SADA_MODEL", "").strip() or DEFAULT_ANTHROPIC
        return Provider(
            "anthropic", model, "https://api.anthropic.com/v1/messages", key
        )
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if key:
        base = os.environ.get("OPENAI_BASE_URL", "").strip() or "https://api.openai.com/v1"
        base = base.rstrip("/")
        if not base.startswith("https://"):
            raise ProviderError("OPENAI_BASE_URL must be https", 500)
        model = os.environ.get("SADA_MODEL", "").strip() or DEFAULT_OPENAI
        return Provider("openai", model, f"{base}/chat/completions", key)
    raise ProviderError(
        "No key yet. Paste your own Anthropic or OpenAI-compatible key under Advanced, "
        "or set ANTHROPIC_API_KEY on the server.",
        503,
    )


def _post(provider, payload, headers):
    body = json.dumps(payload, ensure_ascii=False).encode()
    request = Request(provider.endpoint, data=body, method="POST")
    request.add_header("Content-Type", "application/json")
    request.add_header("User-Agent", UA)
    for name, value in headers.items():
        request.add_header(name, value)
    try:
        with urlopen(request, timeout=TIMEOUT) as response:
            raw = response.read(1 << 20)
    except HTTPError as error:
        # Never echo the upstream body: it can quote the request or the key.
        raise ProviderError(f"upstream refused the request ({error.code})", 502) from None
    except (URLError, TimeoutError, OSError):
        raise ProviderError("upstream did not answer", 504) from None
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        raise ProviderError("upstream answer was not JSON", 502) from None


def _clean_model(model):
    return model if MODEL_RE.fullmatch(model) else ""


def _mock(messages, system):
    """Offline stand-in, only when SADA_MOCK=1. Obviously not a model."""
    last = messages[-1]["content"]
    words = len(system.split())
    return {
        "text": (
            "[mock] لا يوجد مزوّد متصل في هذا التشغيل. "
            f"وصلني طلبك: «{last[:200]}». "
            f"طول التوجيه المحقون {words} كلمة. "
            "أضف مفتاح API لتجربة رد حقيقي."
        ),
        "input_tokens": None,
        "output_tokens": None,
        "stop_reason": "mock",
    }


def complete(provider, system, messages):
    """Send one turn. ``messages`` is a list of {"role", "content"} dicts."""
    # Shape checks run before anything else, in every mode.
    turns = [m for m in messages if m.get("role") in ("user", "assistant")][-HISTORY_TURNS:]
    if not turns or turns[-1].get("role") != "user":
        raise ProviderError("the last message must come from the person", 400)
    if provider.name == "mock":
        return _mock(messages, system)
    model = _clean_model(provider.model)
    if not model:
        raise ProviderError("configured model name is not valid", 500)

    if provider.name == "anthropic":
        data = _post(
            provider,
            {
                "model": model,
                "max_tokens": MAX_TOKENS,
                "system": system,
                "messages": turns,
            },
            {
                "x-api-key": provider.key,
                "anthropic-version": "2023-06-01",
            },
        )
        blocks = data.get("content")
        text = ""
        if isinstance(blocks, list):
            text = "".join(
                b.get("text", "")
                for b in blocks
                if isinstance(b, dict) and b.get("type") == "text"
            )
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        return {
            "text": text.strip(),
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "stop_reason": data.get("stop_reason"),
        }

    data = _post(
        provider,
        {
            "model": model,
            "max_tokens": MAX_TOKENS,
            "messages": [{"role": "system", "content": system}, *turns],
        },
        {"Authorization": f"Bearer {provider.key}"},
    )
    choices = data.get("choices")
    text = ""
    finish = None
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        message = choices[0].get("message")
        if isinstance(message, dict) and isinstance(message.get("content"), str):
            text = message["content"]
        finish = choices[0].get("finish_reason")
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    return {
        "text": text.strip(),
        "input_tokens": usage.get("prompt_tokens"),
        "output_tokens": usage.get("completion_tokens"),
        "stop_reason": finish,
    }

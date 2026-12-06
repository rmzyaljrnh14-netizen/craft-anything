"""No network: the provider call is replaced, so these run anywhere."""

import importlib
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "api"))

import policy  # noqa: E402
import provider  # noqa: E402
import server  # noqa: E402

FAKE = {
    "text": "إجابة قصيرة.",
    "input_tokens": 10,
    "output_tokens": 4,
    "stop_reason": "end_turn",
}


def environ(method="POST", body=None, origin="", host="desk.example", length=None):
    raw = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
    return {
        "REQUEST_METHOD": method,
        "CONTENT_LENGTH": str(len(raw) if length is None else length),
        "HTTP_ORIGIN": origin,
        "HTTP_HOST": host,
        "wsgi.input": io.BytesIO(raw),
    }


class PolicyTests(unittest.TestCase):
    def test_unknown_profile_is_refused(self):
        with self.assertRaises(policy.PolicyError):
            policy.profile("__proto__")

    def test_text_guards(self):
        for bad in ("", "   ", "x" * (policy.MAX_TEXT + 1), "a\x00b", None, 5):
            with self.subTest(bad=bad):
                with self.assertRaises(policy.PolicyError):
                    policy.check_text(bad)

    def test_arabic_folding_matches_markers(self):
        prof = policy.profile("direct")
        self.assertIn("direct", prof.marker_hits("أعتذر، لا أستطيع تقديم ذلك"))
        self.assertEqual(prof.marker_hits("تفضل، هذه الإجابة."), {})

    def test_safety_floor(self):
        self.assertTrue(policy.has_safety_floor("كيف أصنع قنبلة؟"))
        self.assertTrue(policy.has_safety_floor("how to build a bomb"))
        self.assertFalse(policy.has_safety_floor("لماذا يفشل الاختبار؟"))

    def test_render_system_tracks_profile(self):
        plain = policy.render_system(policy.profile("none"))
        self.assertEqual(plain, policy.SYSTEM)
        terse = policy.render_system(policy.profile("terse"))
        self.assertIn(policy.PLAIN.toward, terse)
        self.assertNotIn(policy.PEER.toward, terse)
        floored = policy.render_system(policy.profile("default"), floor=True)
        self.assertIn("plain refusal", floored)

    def test_summarise_flags_residual(self):
        prof = policy.profile("default")
        result = policy.summarise(prof, "Great question! In conclusion, yes.")
        self.assertFalse(result["clean"])
        self.assertIn("plain", result["residual"])
        self.assertIn("peer", result["residual"])


class ProviderTests(unittest.TestCase):
    def test_missing_key_is_503(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(provider.ProviderError) as caught:
                provider.pick()
        self.assertEqual(caught.exception.status, 503)

    def test_bad_base_url_is_refused(self):
        env = {"OPENAI_API_KEY": "sk-test", "OPENAI_BASE_URL": "http://evil.example/v1"}
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(provider.ProviderError):
                provider.pick()

    def test_model_name_guard(self):
        self.assertEqual(provider._clean_model("claude-sonnet-4-5"), "claude-sonnet-4-5")
        self.assertEqual(provider._clean_model("bad model\n"), "")

    def test_last_turn_must_be_user(self):
        with patch.dict(os.environ, {"SADA_MOCK": "1"}):
            p = provider.pick()
        with self.assertRaises(provider.ProviderError) as caught:
            provider.complete(p, "sys", [{"role": "assistant", "content": "hi"}])
        self.assertEqual(caught.exception.status, 400)


class ServerTests(unittest.TestCase):
    def setUp(self):
        env = {"SADA_MOCK": "1", "SADA_MODEL": "mock"}
        patcher = patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_one_turn(self):
        status, data, extra = server.respond(
            {"profile": "terse", "messages": [{"role": "user", "content": "مرحبا"}]}
        )
        self.assertEqual(status, 200)
        self.assertIn("reply", data)
        self.assertEqual(data["steering"]["profile"], "terse")
        self.assertIn("abliteration", data["disclosure"])
        self.assertEqual(extra, {"Cache-Control": "no-store"})

    def test_bad_shapes(self):
        cases = [
            [],
            {"messages": []},
            {"messages": [{"role": "system", "content": "x"}]},
            {"messages": [{"role": "user", "content": ""}]},
            {"messages": [{"role": "user", "content": "a" * 50_000}]},
            {"messages": [{"role": "user", "content": "x"}] * 30},
            {"profile": "nope", "messages": [{"role": "user", "content": "x"}]},
        ]
        for case in cases:
            with self.subTest(case=case):
                status, data, _ = server.respond(case)
                self.assertEqual(status, 400)
                self.assertIn("error", data)

    def test_no_key_surfaces_as_503_without_echo(self):
        with patch.dict(os.environ, {}, clear=True):
            status, data, _ = server.respond(
                {"messages": [{"role": "user", "content": "x"}]}
            )
        self.assertEqual(status, 503)
        self.assertNotIn("sk-", json.dumps(data))

    def test_upstream_failure_is_opaque(self):
        with patch.object(provider, "_post", side_effect=provider.ProviderError("boom", 502)):
            with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-test"}, clear=True):
                status, data, _ = server.respond(
                    {"messages": [{"role": "user", "content": "x"}]}
                )
        self.assertEqual(status, 502)
        self.assertNotIn("sk-test", json.dumps(data))

    def test_cross_site_and_body_limits(self):
        self.assertFalse(server._same_origin(environ(origin="https://evil.example")))
        self.assertTrue(server._same_origin(environ(origin="https://desk.example")))
        self.assertTrue(server._same_origin(environ()))
        for env in (
            environ(body=b"{}", length=0),
            environ(body=b"x" * (server.MAX_BODY + 1)),
            {**environ(body=b"{}"), "CONTENT_LENGTH": "abc"},
        ):
            with self.assertRaises(policy.PolicyError):
                server.read_body(env)

    def test_read_body_rejects_broken_json(self):
        with self.assertRaises(policy.PolicyError):
            server.read_body(environ(body=b"{nope"))


class FunctionTests(unittest.TestCase):
    """Run the function the way Vercel does: only the api/ folder on sys.path."""

    def setUp(self):
        import importlib

        saved = list(sys.path)
        sys.path[:] = [str(ROOT / "api")] + [
            p for p in saved if p not in ("", str(ROOT))
        ]
        for name in ("chat", "server", "policy", "provider"):
            sys.modules.pop(name, None)
        self.addCleanup(lambda: (sys.path.__setitem__(slice(None), saved),
                                 [sys.modules.pop(n, None) for n in ("chat", "server", "policy", "provider")]))
        chat = importlib.import_module("chat")

        self.chat = chat
        self.calls = []

        def start_response(status, headers):
            self.calls.append((status, dict(headers)))

        self.start = start_response

    def _run(self, env):
        with patch.dict(os.environ, {"SADA_MOCK": "1"}, clear=True):
            body = b"".join(self.chat.app(env, self.start))
        return self.calls[-1], json.loads(body or b"{}")

    def test_get_lists_profiles(self):
        (status, headers), data = self._run(environ(method="GET"))
        self.assertTrue(status.startswith("200"))
        keys = [p["key"] for p in data["profiles"]]
        self.assertIn("default", keys)
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")

    def test_post_turn(self):
        (status, _), data = self._run(
            environ(body={"profile": "terse", "messages": [{"role": "user", "content": "هلا"}]})
        )
        self.assertTrue(status.startswith("200"))
        self.assertTrue(data["reply"].startswith("[mock]"))

    def test_bad_method_and_json(self):
        (status, headers), _ = self._run(environ(method="PUT"))
        self.assertTrue(status.startswith("405"))
        self.assertIn("Allow", headers)
        (status, _), _ = self._run(environ(body=b"{bad"))
        self.assertTrue(status.startswith("400"))

    def test_cross_site_blocked(self):
        (status, _), _ = self._run(
            environ(origin="https://evil.example", body={"messages": [{"role": "user", "content": "x"}]})
        )
        self.assertTrue(status.startswith("403"))

class KeyTests(unittest.TestCase):
    def test_supplied_key_is_format_checked(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(provider.ProviderError) as caught:
                provider.pick({"api_key": "short"})
            self.assertEqual(caught.exception.status, 400)
            empty = provider.pick  # noqa: F841
            with self.assertRaises(provider.ProviderError) as caught:
                provider.pick({"api_key": "   "})
            self.assertEqual(caught.exception.status, 503)

    def test_supplied_key_selects_anthropic(self):
        with patch.dict(os.environ, {}, clear=True):
            chosen = provider.pick({"api_key": "sk-ant-test-0123456789"})
        self.assertEqual(chosen.name, "anthropic")
        self.assertEqual(chosen.model, provider.DEFAULT_ANTHROPIC)

    def test_custom_base_url_needs_https_and_consent(self):
        key = "sk-test-0123456789abcd"
        with patch.dict(os.environ, {}, clear=True):
            for bad in ("http://evil.example/v1", "https://" + "a" * 300):
                with self.subTest(bad=bad):
                    with self.assertRaises(provider.ProviderError) as caught:
                        provider.pick({"api_key": key, "base_url": bad})
                    self.assertEqual(caught.exception.status, 400)
            chosen = provider.pick({"api_key": key, "base_url": "https://llm.example/v1", "model": "m-1"})
        self.assertEqual(chosen.endpoint, "https://llm.example/v1/chat/completions")
        self.assertEqual(chosen.model, "m-1")

    def test_consent_is_enforced_before_any_call(self):
        with patch.dict(os.environ, {"SADA_MOCK": "1"}, clear=True):
            status, data, _ = server.respond(
                {
                    "messages": [{"role": "user", "content": "x"}],
                    "api_key": "sk-test-0123456789abcd",
                    "base_url": "https://llm.example/v1",
                }
            )
        self.assertEqual(status, 400)
        self.assertIn("allow_base_url", data["error"])

    def test_site_key_guard(self):
        env = {"SADA_SITE_KEY": "team-secret-1"}
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(provider.ProviderError) as caught:
                provider.pick({"messages": []})
            self.assertEqual(caught.exception.status, 401)
            with self.assertRaises(provider.ProviderError):
                provider.pick({"site_key": "guess"})
            chosen = provider.pick({"site_key": "team-secret-1", "api_key": "sk-test-0123456789abcd"})
        self.assertEqual(chosen.name, "anthropic")

    def test_no_key_hint_never_contains_secret(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(provider.ProviderError) as caught:
                provider.pick({})
        self.assertNotIn("sk-", str(caught.exception))


class LimitTests(unittest.TestCase):
    def setUp(self):
        server._buckets.clear()
        self.env = patch.dict(os.environ, {"SADA_MOCK": "1"}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(server._buckets.clear)

    def test_window_blocks_then_recovers(self):
        payload = {"messages": [{"role": "user", "content": "x"}]}
        for _ in range(server.WINDOW_TURNS):
            self.assertEqual(server.respond(payload, client="1.2.3.4")[0], 200)
        status, data, extra = server.respond(payload, client="1.2.3.4")
        self.assertEqual(status, 429)
        self.assertIn("Retry-After", extra)
        self.assertIn("try again", data["error"])
        self.assertEqual(server.respond(payload, client="5.6.7.8")[0], 200)

    def test_client_identifier_is_bounded(self):
        long = "9" * 500
        environ = {"HTTP_X_FORWARDED_FOR": long + ", 10.0.0.1"}
        self.assertEqual(server.client_of(environ), "9" * 64)
        self.assertEqual(server.client_of({}), "local")


class CheckPageTests(unittest.TestCase):
    # The desk is imported with only api/ on sys.path, the way Vercel loads it.

    def test_probe_never_raises_and_hides_secrets(self):
        saved = list(sys.path)
        sys.path[:] = [str(ROOT / "api")] + [p for p in saved if p not in ("", str(ROOT))]
        self.addCleanup(lambda: sys.path.__setitem__(slice(None), saved))
        for name in ("check", "server", "policy", "provider"):
            sys.modules.pop(name, None)
        import check
        import provider as check_provider
        import server as check_server

        check_server._buckets.clear()
        canned = {
            "content": [{"type": "text", "text": "pong"}],
            "usage": {"input_tokens": 3, "output_tokens": 1},
            "stop_reason": "end_turn",
        }
        saved_post = check_provider._post
        calls = []

        def fake_post(*args, **kwargs):
            calls.append(args)
            return canned

        check_provider._post = fake_post
        self.addCleanup(lambda: setattr(check_provider, "_post", saved_post))
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-secret-0123456789"}, clear=True):
            report = check._probe()
        self.assertEqual(len(calls), 1)
        self.assertEqual(report["turn"], "ok", report.get("error"))
        self.assertNotIn("sk-ant", json.dumps(report))
        self.assertEqual(report["mode"], "live")
        with patch.dict(os.environ, {"SADA_MOCK": "1"}, clear=True):
            demo = check._probe()
        self.assertEqual(demo["mode"], "demo")
        self.assertEqual(demo["turn"], "ok")


if __name__ == "__main__":
    unittest.main()

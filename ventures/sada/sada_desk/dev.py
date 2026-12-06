"""Local development server: static page plus the same handler Vercel runs.

    python3 dev.py --port 8080          # uses ANTHROPIC_API_KEY / OPENAI_API_KEY
    SADA_MOCK=1 python3 dev.py --port 8080   # offline replies

Binds 0.0.0.0 so the sandbox preview can reach it. No key is ever printed.
"""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent / "api"))
import check  # noqa: E402
import server  # noqa: E402

ROOT = Path(__file__).resolve().parent
STATIC = {
    "/": ("hosted/index.html", "text/html; charset=utf-8"),
    "/index.html": ("hosted/index.html", "text/html; charset=utf-8"),
    "/app.js": ("hosted/app.js", "text/javascript; charset=utf-8"),
    "/screen.css": ("hosted/screen.css", "text/css; charset=utf-8"),
    "/check.html": ("check.html", "text/html; charset=utf-8"),
}


class Handler(BaseHTTPRequestHandler):
    server_version = "SadaDesk"
    sys_version = ""

    def log_message(self, fmt, *args):  # keep request lines free of bodies
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def _send(self, status, headers, body, head=False):
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/api", "/api/chat"):
            body = json.dumps(
                {
                    "schema": 1,
                    "profiles": server.profiles_for_ui(),
                    "disclosure": server.DISCLOSURE,
                    "server_key": bool(
                        os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("OPENAI_API_KEY")
                    ),
                    "site_key_required": bool(os.environ.get("SADA_SITE_KEY")),
                },
                ensure_ascii=False,
            ).encode()
            self._send(
                200,
                [
                    ("Content-Type", "application/json; charset=utf-8"),
                    ("Content-Length", str(len(body))),
                    ("Cache-Control", "no-store"),
                ],
                body,
            )
            return
        if path == "/check":
            status, headers, body = self._check_page()
            self._send(status, headers, body, head=self.command == "HEAD")
            return
        entry = STATIC.get(path)
        if entry is None:
            self._send(404, [("Content-Length", "0")], b"")
            return
        name, kind = entry
        body = (ROOT / name).read_bytes()
        self._send(
            200,
            [
                ("Content-Type", kind),
                ("Content-Length", str(len(body))),
                ("Cache-Control", "no-store"),
                ("X-Content-Type-Options", "nosniff"),
            ],
            body,
            head=self.command == "HEAD",
        )

    def _check_page(self):
        calls = []

        def start_response(status, headers):
            calls.append((status, headers))

        body = b"".join(check.app({"REQUEST_METHOD": "GET"}, start_response))
        status = int(calls[-1][0].split()[0])
        return status, calls[-1][1], body

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path not in ("/api", "/api/chat"):
            self._send(404, [("Content-Length", "0")], b"")
            return
        environ = {
            "REQUEST_METHOD": "POST",
            "CONTENT_LENGTH": self.headers.get("Content-Length", "0"),
            "CONTENT_TYPE": self.headers.get("Content-Type", ""),
            "HTTP_ORIGIN": self.headers.get("Origin", ""),
            "HTTP_HOST": self.headers.get("Host", ""),
            "REMOTE_ADDR": self.client_address[0],
            "HTTP_X_FORWARDED_FOR": self.headers.get("X-Forwarded-For", ""),
            "wsgi.input": io.BytesIO(self.rfile.read(int(self.headers.get("Content-Length") or 0))),
        }
        if not server._same_origin(environ):
            self._send(403, [("Content-Length", "0")], b"")
            return
        try:
            payload = json.loads(environ["wsgi.input"].getvalue() or b"{}")
        except ValueError:
            self._send(400, [("Content-Length", "0")], b"")
            return
        status, data, extra = server.respond(payload, client=server.client_of(environ))
        status, headers, body = server.encode(status, data, extra)
        self._send(status, headers, body)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--host", default="0.0.0.0")
    args = parser.parse_args()
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    mode = "mock" if server.upstream.pick().name == "mock" else "api key present"
    print(f"Sada desk on http://{args.host}:{args.port} ({mode})", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()

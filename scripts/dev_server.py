"""
Local dev server on :8080 — serves frontend/ *and* proxies the API to :8000.

Why this exists instead of `python -m http.server 8080`:

Razorpay's live-mode checkout refuses to run on an http page, so testing a real
payment needs the site on https. ngrok gives you that, but only for one port —
and a page served from an https ngrok URL cannot call http://127.0.0.1:8000:
browsers treat that as a local-network request from a public page and block it,
and on a phone 127.0.0.1 is the phone itself, so it can never work.

Putting the static files and the API behind one port removes the problem. The
browser only ever talks to one https origin, so there is no CORS, no mixed
content and no local-network prompt, and Razorpay's webhook arrives on the same
URL. This mirrors what Vercel + Render look like from the browser's side.

    python scripts/dev_server.py            # then: ngrok start site

Everything under /api/, plus /health and /docs, is forwarded to the API. Any
other path is a file from frontend/.
"""

from __future__ import annotations

import pathlib
import sys
import urllib.error
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parent.parent / "frontend"
API = "http://127.0.0.1:8000"
PORT = 8080

# Paths the API owns. Everything else is a static file.
API_PREFIXES = ("/api/", "/health", "/docs", "/redoc", "/openapi.json")

# What vercel.json rewrites in production, so the URLs match locally.
REWRITES = {"/admin": "/admin.html", "/login": "/login.html", "/": "/index.html"}

# Headers that describe one hop and must not be copied to the next.
HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade", "host", "accept-encoding",
}


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(ROOT), **kw)

    # ── routing ──────────────────────────────────────────────────────────
    def _is_api(self) -> bool:
        return self.path.startswith(API_PREFIXES)

    def do_GET(self):
        if self._is_api():
            return self._proxy("GET")
        self.path = REWRITES.get(self.path.split("?")[0], self.path)
        return super().do_GET()

    def do_HEAD(self):
        if self._is_api():
            return self._proxy("HEAD")
        return super().do_HEAD()

    def do_POST(self):
        return self._proxy("POST")

    def do_PUT(self):
        return self._proxy("PUT")

    def do_PATCH(self):
        return self._proxy("PATCH")

    def do_DELETE(self):
        return self._proxy("DELETE")

    def do_OPTIONS(self):
        return self._proxy("OPTIONS")

    # ── the proxy ────────────────────────────────────────────────────────
    def _proxy(self, method: str) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None

        req = urllib.request.Request(API + self.path, data=body, method=method)
        for name, value in self.headers.items():
            if name.lower() not in HOP_BY_HOP:
                req.add_header(name, value)
        # Let the API know who really asked, the way a real proxy would.
        req.add_header("X-Forwarded-For", self.client_address[0])
        req.add_header("X-Forwarded-Proto", "https")

        try:
            upstream = urllib.request.urlopen(req, timeout=60)
        except urllib.error.HTTPError as err:
            # 401/402/409 and friends are answers, not failures — pass them on.
            upstream = err
        except urllib.error.URLError as err:
            self.send_error(502, f"API on {API} is not reachable: {err.reason}")
            return

        with upstream:
            payload = upstream.read()
            self.send_response(upstream.status)
            for name, value in upstream.headers.items():
                if name.lower() not in HOP_BY_HOP | {"content-length"}:
                    self.send_header(name, value)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            if method != "HEAD":
                self.wfile.write(payload)

    def log_message(self, fmt, *args):  # one tidy line per request
        sys.stderr.write("  %s\n" % (fmt % args))


def main() -> None:
    if not ROOT.is_dir():
        sys.exit(f"frontend/ not found at {ROOT}")
    print(f"frontend  {ROOT}")
    print(f"API       {API}  (proxied under {', '.join(API_PREFIXES)})")
    print(f"serving   http://127.0.0.1:{PORT}\n")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()

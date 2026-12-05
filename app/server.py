#!/usr/bin/env python3
"""Fantasy Bags — HTTP server (Python 3.12 stdlib only, spec §7.1).

Day-1 scaffold: serves the placeholder home page (with the CoinGecko
attribution badge) and a health endpoint. Routing, pages and the game
itself land per the day-by-day plan in the spec (§12).

Run:  python3 -m app.server        (PORT env, default 8080)
"""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

STATIC_DIR = Path(__file__).parent / "static"

PLACEHOLDER_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Fantasy Bags — draft the market, settle it on-chain</title>
<link rel="stylesheet" href="/static/style.css">
</head>
<body>
<main class="wrap">
  <h1>Fantasy Bags</h1>
  <p class="tagline">Fantasy football, but you draft the market.
  Pick ten assets, lock the draft on Solana, and let real prices
  settle the season.</p>
  <p class="status">Coming soon — the pitch is being marked out.</p>
  <footer>
    <span class="badge">Data by Coingecko API</span>
  </footer>
</main>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/healthz":
            body = json.dumps({"ok": True, "app": "fantasy-bags"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path.startswith("/static/"):
            name = self.path[len("/static/"):]
            f = STATIC_DIR / name
            if f.is_file() and ".." not in name:
                body = f.read_bytes()
                ctype = "text/css" if name.endswith(".css") else "text/plain"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_error(404)
        elif self.path == "/" or self.path == "":
            body = PLACEHOLDER_HTML.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_error(404)

    def log_message(self, fmt, *args):
        pass


def main():
    port = int(os.environ.get("PORT", "8080"))
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"fantasy-bags scaffold listening on :{port}")
    srv.serve_forever()


if __name__ == "__main__":
    main()

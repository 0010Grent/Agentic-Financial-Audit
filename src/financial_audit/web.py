"""Local, read-only demo. No arbitrary file serving or model calls."""

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .audit import audit
from .sources import Query

PAGE = Path(__file__).with_name("desk.html")


class Desk(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/":
            data, mime = PAGE.read_bytes(), "text/html"
        elif url.path == "/audit":
            try:
                params = parse_qs(url.query)
                result = audit(params["case"][0], Query(cutoff=params["cutoff"][0]))
            except (KeyError, ValueError):
                return self.send_error(400)
            data, mime = (
                json.dumps(result, ensure_ascii=False).encode(),
                "application/json",
            )
        else:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def serve():
    with HTTPServer(("127.0.0.1", 8765), Desk) as server:
        print("http://127.0.0.1:8765/  按 Ctrl+C 结束", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass

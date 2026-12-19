"""本机投研工作台，仅展示仓库内的合成案例。"""

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from app.main import run

FRONTEND = Path(__file__).parent / "frontend"
FILES = {
    "index.html": "text/html",
    "chat.html": "text/html",
    "assets/style.css": "text/css",
    "assets/sankey.js": "text/javascript",
    "assets/app.js": "text/javascript",
}


class Workbench(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urlsplit(self.path).path.removeprefix("/") or "index.html"
        if path == "api/research":
            try:
                reply = run(
                    query="核查合成公司 A 的股权、公告和财务风险", as_of="2025-04-30"
                )
                data = json.dumps(
                    reply.model_dump(mode="json"), ensure_ascii=False
                ).encode()
            except Exception:
                return self.send_error(500, "Research request failed")
            mime = "application/json"
        elif path in FILES:
            data, mime = (FRONTEND / path).read_bytes(), FILES[path]
        else:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 8765), Workbench) as server:
        print("http://127.0.0.1:8765/  按 Ctrl+C 结束", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass

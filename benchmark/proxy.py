"""Local forwarder: lets the extension's own model calls (delegated sub-tasks) reach OpenRouter.

The extension only sees http://127.0.0.1:PORT and a dummy token; the real key stays in this process.
"""
import http.server
import json
import os
import socketserver
import sys
import urllib.error
import urllib.request

PORT = int(sys.argv[1])
KEY = os.environ["OPENROUTER_API_KEY"]
EFFORT = os.environ.get("EFFORT")


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def _forward(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else None
        if EFFORT and body:
            payload = json.loads(body)
            payload.setdefault("reasoning", {"effort": EFFORT})
            body = json.dumps(payload).encode()
        path = self.path[3:] if self.path.startswith("/v1") else self.path
        req = urllib.request.Request("https://openrouter.ai/api/v1" + path, body, method=self.command,
                                     headers={"Authorization": "Bearer " + KEY, "Content-Type": "application/json"})
        try:
            resp = urllib.request.urlopen(req, timeout=600)
            code = resp.status
        except urllib.error.HTTPError as exc:
            resp, code = exc, exc.code
        self.send_response(code)
        self.send_header("Content-Type", resp.headers.get("Content-Type", "application/json"))
        self.end_headers()
        while chunk := resp.read(1024):
            self.wfile.write(chunk)
            self.wfile.flush()

    do_GET = do_POST = _forward

    def log_message(self, *args):
        pass


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


Server(("127.0.0.1", PORT), Handler).serve_forever()

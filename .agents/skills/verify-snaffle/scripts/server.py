"""Serve the CLI fixtures on loopback. Only a matching POST earns a 201."""

import json
from http.server import HTTPServer, SimpleHTTPRequestHandler


class _Handler(SimpleHTTPRequestHandler):
    def do_POST(self) -> None:
        """Check the request on the wire without echoing credentials."""
        if self.path != "/items":
            self.send_error(404)
            return
        if (
            self.headers.get("Authorization") != "Bearer test-secret"
            or self.headers.get("X-Trace") != "verify"
            or self.headers.get_content_type() != "application/json"
        ):
            self.send_error(400, "Unexpected headers")
            return
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        try:
            data = json.loads(body)
        except ValueError:
            self.send_error(400, "Invalid JSON")
            return
        if data != {"key": "value"}:
            self.send_error(400, "Unexpected body")
            return
        self.send_response(201)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"created": true}')


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 0), _Handler) as server:
        print(server.server_port, flush=True)
        server.serve_forever()

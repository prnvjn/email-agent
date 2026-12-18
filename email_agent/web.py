"""Hosted HTTP service: health check and an authenticated scheduler tick.

This is the deploy skeleton for the Render free web service. It does not run
the pipeline yet: the tick only acknowledges an authorized call, and later
work (issue #19) processes due tenants from it.
"""
import hmac
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

DEFAULT_PORT = 10000


def tick_authorized(headers, secret):
    """True only when a tick secret is configured and the request presents it."""
    if not secret:
        return False
    supplied = headers.get("X-Tick-Secret", "")
    auth = headers.get("Authorization", "")
    if not supplied and auth.startswith("Bearer "):
        supplied = auth[len("Bearer "):]
    return hmac.compare_digest(supplied.encode(), secret.encode())


class ServiceHandler(BaseHTTPRequestHandler):
    server_version = "email-agent"

    def log_message(self, format, *args):
        pass

    def respond(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/healthz":
            return self.respond(200, {"status": "ok"})
        self.respond(404, {"error": "Not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        if path != "/internal/tick":
            return self.respond(404, {"error": "Not found"})
        if not tick_authorized(self.headers, os.environ.get("TICK_SECRET", "")):
            return self.respond(401, {"error": "Tick authorization required"})
        # Placeholder until issue #19 processes due tenants.
        self.respond(200, {"status": "accepted", "processed": 0})


def serve(args):
    port = args.port if args.port is not None else int(os.environ.get("PORT", DEFAULT_PORT))
    server = ThreadingHTTPServer((args.host, port), ServiceHandler)
    print("Email agent service: http://" + args.host + ":" + str(server.server_port), flush=True)
    if not os.environ.get("TICK_SECRET"):
        print("TICK_SECRET is not set; /internal/tick will reject every request.", flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0

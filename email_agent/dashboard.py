"""Loopback-only monitor for the local Gmail agent."""
import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from .monitor import AgentMonitor


STATIC = Path(__file__).parent / "static"


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True


class DashboardHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def allowed_host(self):
        port = self.server.server_port
        return self.headers.get("Host", "").casefold() in ("127.0.0.1:" + str(port), "localhost:" + str(port))

    def respond(self, code, body, content_type="application/json"):
        data = json.dumps(body, ensure_ascii=False).encode() if content_type == "application/json" else body
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self.allowed_host():
            return self.respond(403, {"error": "Local access only"})
        path = urlparse(self.path).path
        if path == "/api/state":
            try:
                return self.respond(200, self.server.monitor.snapshot())
            except Exception:
                return self.respond(503, {"error": "Agent state temporarily unavailable"})
        files = {"/": ("dashboard.html", "text/html; charset=utf-8"),
                 "/app.js": ("dashboard.js", "text/javascript; charset=utf-8"),
                 "/app.css": ("dashboard.css", "text/css; charset=utf-8")}
        if path not in files:
            return self.respond(404, {"error": "Not found"})
        name, mime = files[path]
        body = (STATIC / name).read_bytes()
        if path == "/":
            body = body.replace(b"__CONTROL_TOKEN__", self.server.control_token.encode())
        self.respond(200, body, mime)

    def do_POST(self):
        port = self.server.server_port
        origin = self.headers.get("Origin")
        valid_origin = origin in ("http://127.0.0.1:" + str(port), "http://localhost:" + str(port))
        token = self.headers.get("X-Control-Token", "")
        if not self.allowed_host() or not valid_origin or not secrets.compare_digest(token, self.server.control_token):
            return self.respond(403, {"error": "Local dashboard authorization required"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096 or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                return self.respond(400, {"error": "A small JSON body is required"})
            data = json.loads(self.rfile.read(length))
            path = urlparse(self.path).path
            if path == "/api/control":
                self.server.monitor.control(data["action"])
            elif path == "/api/handled":
                self.server.monitor.mark_handled(data["mailbox"], data["message_id"])
            else:
                return self.respond(404, {"error": "Not found"})
            self.respond(200, {"ok": True})
        except (ValueError, KeyError, TypeError):
            self.respond(400, {"error": "Invalid action or message"})
        except Exception:
            self.respond(503, {"error": "Unable to save the action; try again"})


def serve(args):
    server = DashboardServer(("127.0.0.1", args.port), DashboardHandler)
    try:
        server.control_token = secrets.token_urlsafe(32)
        server.monitor = AgentMonitor(args.config, args.directory, args.database, interval=args.interval, send=args.send)
        server.monitor.start()
        print("Agent dashboard: http://127.0.0.1:" + str(server.server_port), flush=True)
        print("Delivery: " + ("automatic verified replies" if args.send else "drafts only"), flush=True)
        print("Monitoring new matching emails from activation time. Stop with Ctrl+C.", flush=True)
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        if hasattr(server, "monitor"):
            server.monitor.stop()
        server.server_close()
    return 0

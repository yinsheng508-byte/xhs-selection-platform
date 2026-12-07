"""Bounded local control channel with per-run authentication on Windows."""

import hmac
import json
import os
import socket
import socketserver
import threading

from .models import CaptureError, canonical

INPUT_LIMIT = 65536
OUTPUT_LIMIT = 8 * 1024 * 1024


def call(path, method, payload=None, *, timeout=5, authkey=None):
    if os.name == "nt" and not authkey:
        try:
            authkey = json.loads(path.read_text(encoding="utf-8"))["auth"]
        except (OSError, ValueError, KeyError, TypeError):
            raise CaptureError("control_auth_required", "validation") from None
    message = canonical({"method": method, "payload": payload or {},
                         **({"auth": authkey} if os.name == "nt" else {})})
    if len(message) > INPUT_LIMIT:
        raise CaptureError("control_budget", "validation")
    try:
        if os.name == "nt":
            endpoint = json.loads(path.read_text(encoding="utf-8"))
            address = ("127.0.0.1", int(endpoint["port"]))
            sock = socket.create_connection(address, timeout=timeout)
        else:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(timeout)
            sock.connect(str(path))
        with sock:
            sock.sendall(message + b"\n")
            with sock.makefile("rb") as stream:
                raw = stream.readline(OUTPUT_LIMIT + 1)
        if not raw.endswith(b"\n") or len(raw) > OUTPUT_LIMIT:
            raise CaptureError("control_budget")
        result = json.loads(raw)
        if result.get("error"):
            code = result["error"]["code"]
            raise CaptureError(
                code.removeprefix("CAPTURE_"), result["error"].get("category", "technical")
            )
        return result["result"]
    except (OSError, ValueError, KeyError, TypeError):
        raise CaptureError("control_unavailable") from None


class Control:
    def __init__(self, path, dispatch, *, authkey=None):
        self.path, self.dispatch, self.authkey = path, dispatch, authkey
        if path.exists():
            raise CaptureError("control_path_busy", "conflict")
        if os.name == "nt" and not authkey:
            raise CaptureError("control_auth_required", "validation")
        if os.name != "nt" and len(os.fsencode(path)) > 100:
            raise CaptureError("control_path_too_long", "validation")
        outer = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                self.connection.settimeout(3)
                try:
                    raw = self.rfile.readline(INPUT_LIMIT + 1)
                    if len(raw) > INPUT_LIMIT or not raw.endswith(b"\n"):
                        raise CaptureError("control_budget")
                    request = json.loads(raw)
                    if os.name == "nt" and not hmac.compare_digest(
                        str(request.get("auth", "")), outer.authkey
                    ):
                        raise CaptureError("control_unauthorized", "conflict")
                    result = outer.dispatch(request["method"], request.get("payload", {}))
                    response = {"result": result}
                except (ValueError, KeyError, TypeError, OSError, CaptureError) as error:
                    error = (
                        error
                        if isinstance(error, CaptureError)
                        else CaptureError("invalid_control", "validation")
                    )
                    response = {"error": error.public()}
                packed = canonical(response)
                if len(packed) > OUTPUT_LIMIT:
                    packed = canonical({"error": CaptureError("control_budget").public()})
                try:
                    self.wfile.write(packed + b"\n")
                except OSError:
                    pass

        if os.name == "nt":
            self.server = socketserver.TCPServer(("127.0.0.1", 0), Handler)
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump({"port": self.server.server_address[1],
                           **({"auth": authkey} if authkey else {})}, stream)
                stream.flush()
                os.fsync(stream.fileno())
        else:
            self.server = socketserver.UnixStreamServer(str(path), Handler)
            os.chmod(path, 0o600)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.path.unlink(missing_ok=True)

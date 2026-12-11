"""Standalone UNO Q Linux helper for an Arduino IDE-uploaded sketch."""
import json
import hmac
import socket
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock

import msgpack


class Router:
    def call(self, method, *args, timeout=2):
        # One outstanding request per connection; decode a potentially split frame.
        deadline = time.monotonic() + timeout
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(timeout)
            client.connect("/var/run/arduino-router.sock")
            client.sendall(msgpack.packb([0, 1, method, list(args)], use_bin_type=True))
            unpacker = msgpack.Unpacker(raw=False, max_buffer_size=65536)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("MCU response timed out")
                client.settimeout(remaining)
                data = client.recv(4096)
                if not data:
                    raise ConnectionError("Arduino router closed the connection")
                unpacker.feed(data)
                for message in unpacker:
                    if not isinstance(message, list) or len(message) != 4:
                        continue
                    if message[0:2] != [1, 1]:
                        continue
                    if message[2] is not None:
                        raise RuntimeError(str(message[2]))
                    return message[3]


bridge = Router()

rpc_lock = Lock()
token = json.loads((Path(__file__).resolve().parents[1] / "connection.json").read_text())["token"]


class Handler(BaseHTTPRequestHandler):
    def authorized(self):
        if not hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + token):
            self.reply(401, {"error": "Unauthorized"})
            return False
        return True

    def reply(self, status, data):
        encoded = json.dumps(data, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self):
        if not self.authorized():
            return
        if self.path != "/status":
            self.reply(404, {"error": "Unknown endpoint"})
            return
        try:
            with rpc_lock:
                result = bridge.call("stage_status", timeout=2)
            self.reply(200, json.loads(result))
        except Exception as error:
            self.reply(503, {"error": str(error)})

    def do_POST(self):
        if not self.authorized():
            return
        if self.path != "/command":
            self.reply(404, {"error": "Unknown endpoint"})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 512:
                raise ValueError("Invalid request size")
            data = json.loads(self.rfile.read(size))
            command = data.get("command")
            if not isinstance(command, str) or len(command) > 160:
                raise ValueError("Invalid command")
            with rpc_lock:
                result = bridge.call("stage_command", command, timeout=2)
            self.reply(200, {"ok": result == "OK", "message": result})
        except Exception as error:
            self.reply(503, {"error": str(error)})

    def log_message(self, *_):
        pass


if __name__ == "__main__":
    print("UNO Q stage bridge listening on port 7000 (authenticated)", flush=True)
    ThreadingHTTPServer(("127.0.0.1", 7000), Handler).serve_forever()

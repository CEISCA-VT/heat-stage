import importlib.util
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import msgpack

path = Path(__file__).resolve().parents[1] / "python" / "main.py"
spec = importlib.util.spec_from_file_location("stage_bridge", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class Tests(unittest.TestCase):
    def test_fragmented_router_response(self):
        wire = msgpack.packb([1, 1, None, "OK"], use_bin_type=True)
        client = MagicMock()
        client.__enter__.return_value = client
        client.recv.side_effect = [wire[:3], wire[3:]]
        with patch.object(module.socket, "AF_UNIX", 1, create=True), \
             patch.object(module.socket, "socket", return_value=client):
            self.assertEqual(module.Router().call("stage_command", "STOP"), "OK")
        client.connect.assert_called_once_with("/var/run/arduino-router.sock")
        request = msgpack.unpackb(client.sendall.call_args.args[0], raw=False)
        self.assertEqual(request, [0, 1, "stage_command", ["STOP"]])

    def test_router_error_not_treated_as_success(self):
        client = MagicMock()
        client.__enter__.return_value = client
        client.recv.return_value = msgpack.packb([1, 1, "Unknown method", None])
        with patch.object(module.socket, "AF_UNIX", 1, create=True), \
             patch.object(module.socket, "socket", return_value=client):
            with self.assertRaisesRegex(RuntimeError, "Unknown method"):
                module.Router().call("stage_status")

    def test_unauthorized_request_cannot_reach_mcu(self):
        server = module.ThreadingHTTPServer(("127.0.0.1", 0), module.Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        base = "http://127.0.0.1:" + str(server.server_port)
        try:
            with patch.object(module.bridge, "call", return_value='{"state":"IDLE"}') as call:
                with self.assertRaises(HTTPError) as error:
                    urlopen(base + "/status", timeout=2)
                self.assertEqual(error.exception.code, 401)
                error.exception.close()
                call.assert_not_called()
                request = Request(base + "/status", headers={"Authorization": "Bearer " + module.token})
                with urlopen(request, timeout=2) as response:
                    self.assertEqual(json.load(response), {"state": "IDLE"})
                request = Request(base + "/command", data=b'{"command":"STOP"}',
                                  headers={"Authorization": "Bearer " + module.token})
                call.return_value = "OK"
                with urlopen(request, timeout=2) as response:
                    self.assertTrue(json.load(response)["ok"])
                call.assert_called_with("stage_command", "STOP", timeout=2)
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=2)


if __name__ == "__main__":
    unittest.main()

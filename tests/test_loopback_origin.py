import http.client
import io
import threading
import unittest
from http.server import ThreadingHTTPServer

from opg.engine import ToyEngine
from opg.server import Room, handlers


class LoopbackOriginTests(unittest.TestCase):
    def setUp(self):
        self.room = Room(ToyEngine(), io.StringIO())
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handlers(self.room))
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01})
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def request(self, method, target, headers=(), body=b""):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=1)
        try:
            connection.putrequest(method, target, skip_host=True)
            for name, value in headers:
                connection.putheader(name, value)
            connection.endheaders(body)
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def test_local_aliases_and_explicit_same_origin(self):
        for host in (f"127.0.0.1:{self.port}", f"localhost:{self.port}"):
            with self.subTest(host=host):
                self.assertEqual(self.request("GET", "/status", [("Host", host)])[0], 200)
                self.assertEqual(self.request("GET", "/protocol", [
                    ("Host", host), ("Origin", f"http://{host}")
                ])[0], 200)
        authority = f"localhost:{self.port}"
        body = b'{"role":"car","mode":"manual"}'
        self.assertEqual(self.request("POST", "/join", [
            ("Host", authority), ("Origin", f"http://{authority}"),
            ("Content-Length", str(len(body)))
        ], body)[0], 201)

    def test_reject_nonlocal_or_ambiguous_authority(self):
        authority = f"127.0.0.1:{self.port}"
        bad = [
            [], [("Host", "127.0.0.1")], [("Host", "localhost:1")],
            [("Host", "not-local.example")],
            [("Host", authority), ("Host", authority)],
            [("Host", authority), ("Origin", "null")],
            [("Host", authority), ("Origin", f"https://{authority}")],
            [("Host", authority), ("Origin", f"http://localhost:{self.port}")],
            [("Host", authority), ("Origin", f"http://{authority}"),
             ("Origin", f"http://{authority}")],
        ]
        for headers in bad:
            with self.subTest(headers=headers):
                code, body = self.request("GET", "/status", headers)
                self.assertEqual(code, 403)
                self.assertEqual(body, b'{"error": "Local same-origin request required"}')
        self.assertEqual(self.request("GET", f"http://{authority}/status", [("Host", authority)])[0], 400)

    def test_denial_does_not_wait_for_body_or_claim_seat(self):
        authority = f"127.0.0.1:{self.port}"
        code, _ = self.request("POST", "/join", [
            ("Host", authority), ("Origin", "http://not-local.example"),
            ("Content-Length", "100")
        ])
        self.assertEqual(code, 403)
        self.assertFalse(self.room.actors)


if __name__ == "__main__":
    unittest.main()

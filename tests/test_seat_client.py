"""Seat invites are never stored or sent outside the one join request."""
import json
from unittest import TestCase
from unittest.mock import patch

from opg.client import LiveClient, RoomHTTPError


class SeatClientTests(TestCase):
    def test_invite_is_only_used_in_one_loopback_header(self):
        seat = "a" * 64
        with patch("opg.client.http.client.HTTPConnection") as factory:
            connection = factory.return_value
            response = connection.getresponse.return_value
            response.status = 201
            response.read.return_value = b'{"actor":"actor-public","token":"ordinary-actor-token"}'
            client = LiveClient("car", url="http://127.0.0.1:9876")
            self.assertEqual(client.join(invite=seat), "actor-public")
            self.assertEqual(factory.call_args.args, ("127.0.0.1", 9876))
            method, path, body, headers = connection.request.call_args.args
            self.assertEqual((method, path, json.loads(body)), ("POST", "/join", {"role": "car", "mode": "policy"}))
            self.assertEqual(headers["X-OPG-Seat-Invite"], seat)
            self.assertNotIn("Authorization", headers)
            self.assertNotIn(seat, repr(client))
            response.status = 200
            response.read.return_value = b'{"left":true}'
            client.release()
            _, path, _, headers = connection.request.call_args.args
            self.assertEqual(path, "/leave")
            self.assertNotIn("X-OPG-Seat-Invite", headers)
            self.assertEqual(headers["Authorization"], "Bearer ordinary-actor-token")

    def test_invalid_and_refused_invites_are_not_echoed(self):
        client = LiveClient("walker")
        with patch("opg.client.http.client.HTTPConnection") as factory:
            for bad in ("", "A" * 64, "b" * 64 + "\n", "bad secret", True):
                with self.assertRaisesRegex(ValueError, "^Invalid seat invite format$"):
                    client.join(invite=bad)
            factory.assert_not_called()
            response = factory.return_value.getresponse.return_value
            response.status = 403
            secret = "b" * 64
            response.read.return_value = json.dumps({"error": secret}).encode()
            with self.assertRaises(RoomHTTPError) as refused:
                client.join(invite=secret)
            self.assertEqual(refused.exception.status, 403)
            self.assertNotIn(secret, str(refused.exception))
            self.assertIsNone(client.actor_id)

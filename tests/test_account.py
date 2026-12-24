"""Exercise the actual ACME client with simulated CA responses."""
import unittest
from unittest.mock import patch
from requests import Response
import acme_portal as portal


class AccountTests(unittest.TestCase):
    def setUp(self):
        key = portal.rsa.generate_private_key(65537, 2048)
        for target, attr, result in [
            (portal, "_load_account_key", key),
            (portal.ClientNetwork, "get", self.response(200, b'{"newOrder":"https://ca.test/order","newNonce":"https://ca.test/nonce","newAccount":"https://ca.test/new"}')),
        ]:
            mock = patch.object(target, attr, return_value=result)
            mock.start()
            self.addCleanup(mock.stop)

    @staticmethod
    def response(status, body=b'{"status":"valid"}'):
        response = Response()
        response.status_code = status
        response.headers["Location"] = "https://ca.test/account/1"
        response._content = body
        return response

    def check_account(self, statuses):
        with patch.object(portal.ClientNetwork, "post",
                          side_effect=[self.response(n) for n in statuses]) as post:
            _, _, net, cli = portal._make_engine("example.org")
        self.assertIs(cli.net, net)
        self.assertEqual(net.account.uri, "https://ca.test/account/1")
        self.assertEqual(net.account.body.status, "valid")
        self.assertEqual(post.call_count, len(statuses))
        first = post.call_args_list[0]
        self.assertEqual(first.args[0], "https://ca.test/new")
        self.assertIsInstance(first.args[1], portal.NewRegistration)
        self.assertTrue(first.args[1].terms_of_service_agreed)
        self.assertNotIn("acme_version", first.kwargs)
        if len(statuses) > 1:
            self.assertTrue(post.call_args.args[1].only_return_existing)

    def test_new_account(self):
        self.check_account([201])

    def test_existing_account(self):
        self.check_account([200, 200])

    def test_network_error_propagates(self):
        with patch.object(portal.ClientNetwork, "post", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                portal._make_engine("example.org")

    def test_dns_order_and_pending_retry(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path

        order = self.response(201, b'{"status":"pending","authorizations":["https://ca.test/auth"],'
                                   b'"finalize":"https://ca.test/finalize"}')
        order.headers["Location"] = "https://ca.test/order"
        auth = self.response(200, b'{"identifier":{"type":"dns","value":"example.org"},'
                                  b'"status":"pending","challenges":[{"type":"dns-01",'
                                  b'"url":"https://ca.test/dns","status":"pending",'
                                  b'"token":"QUJDREVGR0hJSktMTU5PUA"}]}')
        with TemporaryDirectory() as tmp, patch.multiple(
            portal, STATE_ROOT=Path(tmp), DB_PATH=Path(tmp)/"portal.db",
            ADMIN_EMAIL="test@example.org"
        ), patch.object(portal.ClientNetwork, "post",
                        side_effect=[self.response(201), order, auth]) as post:
            portal.init_db()
            portal.seed_admin()
            token = portal.jwt_encode(dict(user_id=1, email=portal.ADMIN_EMAIL, is_admin=True))
            web = portal.app.test_client()
            for _ in range(2):
                result = web.post("/api/acme/generate", json={"domain":"example.org"},
                                  headers={"Authorization":"Bearer "+token}).get_json()
                item = result["domains"][0]
                self.assertEqual(item.get("status"), "challenge_generated", item.get("error"))
                self.assertEqual(item["txt_name"], "_acme-challenge.example.org")
                self.assertTrue(item["txt_value"])
            self.assertEqual(post.call_count, 3)

"""pushbroker.keychain: secret references in configs, with the `security` command injected.

    python -m unittest room.tests.test_push_keychain

No real Keychain item is read or written: every call to `security` is a fake with the real signature.
"""
import unittest

from pushbroker import keychain
from pushbroker.policy import Refused


class Done:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


class References(unittest.TestCase):
    def test_a_reference_round_trips_and_a_plain_value_is_not_one(self):
        ref = keychain.reference("broker.telegram")
        self.assertEqual(keychain.parse(ref), (keychain.SERVICE, "broker.telegram"))
        for plain in ("plain-token", "", None, 5):
            with self.subTest(plain=plain):
                self.assertIsNone(keychain.parse(plain))

    def test_a_malformed_reference_refuses_instead_of_reading_as_plain(self):
        for bad in ("keychain:", "keychain:svc", "keychain:svc:", "keychain:bad name:acct", "keychain:svc:ac ct"):
            with self.subTest(bad=bad), self.assertRaises(Refused):
                keychain.parse(bad)

    def test_names_are_restricted(self):
        with self.assertRaises(Refused):
            keychain.reference("bad account")


class Store(unittest.TestCase):
    def test_get_reads_the_item_and_strips_the_newline(self):
        calls = []

        def run(argv, **kwargs):
            calls.append(argv)
            return Done(0, stdout="value\n")

        self.assertEqual(keychain.get("svc", "acct", run=run), "value")
        self.assertEqual(calls, [["/usr/bin/security", "find-generic-password", "-s", "svc", "-a", "acct", "-w"]])

    def test_a_missing_or_empty_item_refuses(self):
        for done in (Done(44), Done(0, stdout="")):
            with self.subTest(returncode=done.returncode), self.assertRaisesRegex(Refused, "keychain item unreadable"):
                keychain.get("svc", "acct", run=lambda *a, **k: done)

    def test_an_unavailable_command_refuses_without_its_message(self):
        def broken(*args, **kwargs):
            raise OSError("private sentinel")

        with self.assertRaisesRegex(Refused, "keychain command unavailable") as caught:
            keychain.get("svc", "acct", run=broken)
        self.assertNotIn("sentinel", str(caught.exception))

    def test_put_sends_the_secret_on_stdin_never_argv(self):
        calls = []

        def run(argv, **kwargs):
            calls.append((argv, kwargs))
            return Done(0)

        keychain.put("svc", "acct", "s3cret", run=run)
        (argv, kwargs), = calls
        self.assertEqual(argv, ["/usr/bin/security", "-i"])
        self.assertIn("s3cret", kwargs["input"])
        self.assertNotIn("s3cret", " ".join(argv))

    def test_put_refuses_an_unsafe_secret_and_a_failed_write(self):
        for secret in ("", "with space", 'quote"', "back\\slash"):
            with self.subTest(secret=secret), self.assertRaises(Refused):
                keychain.put("svc", "acct", secret, run=lambda *a, **k: Done(0))
        with self.assertRaisesRegex(Refused, "keychain write refused"):
            keychain.put("svc", "acct", "ok", run=lambda *a, **k: Done(1))


class Hydration(unittest.TestCase):
    def setUp(self):
        self.seen = []

    def fake_run(self, argv, **kwargs):
        account = argv[argv.index("-a") + 1]
        self.seen.append(account)
        return Done(0, stdout=account + "-value\n")

    def test_broker_and_client_references_are_resolved_and_plain_values_kept(self):
        broker = {"telegram": {"token": keychain.reference("broker.telegram"), "user_id": 1},
                  "clients": {"machine_client": {"credential": keychain.reference("client.machine_client")}},
                  "registry": "/rooms.json"}
        out = keychain.hydrate(broker, "broker", run=self.fake_run)
        self.assertEqual(out["telegram"]["token"], "broker.telegram-value")
        self.assertEqual(out["clients"]["machine_client"]["credential"], "client.machine_client-value")
        self.assertEqual(out["registry"], "/rooms.json")
        self.assertEqual(broker["telegram"]["token"], keychain.reference("broker.telegram"))  # input unchanged
        client = {"credential": keychain.reference("client.machine_client"), "client_id": "machine_client"}
        self.assertEqual(keychain.hydrate(client, "client", run=self.fake_run)["credential"], "client.machine_client-value")
        self.assertEqual(keychain.hydrate({"credential": "plain"}, "client", run=self.fake_run)["credential"], "plain")
        self.assertEqual(self.seen, ["broker.telegram", "client.machine_client", "client.machine_client"])

    def test_an_unreadable_reference_refuses_rather_than_emptying(self):
        with self.assertRaisesRegex(Refused, "keychain item unreadable"):
            keychain.hydrate({"credential": keychain.reference("client.machine_client")}, "client",
                             run=lambda *a, **k: Done(44))


if __name__ == "__main__":
    unittest.main()

"""Tests SRP6 (lancer : python -m unittest discover tests)."""
import unittest

from ohana.auth import srp6


class TestSRP6(unittest.TestCase):
    def test_verifier_matches_cmangos(self):
        # Compte ADMINISTRATOR / ADMINISTRATOR fourni par sql/base/realmd.sql de CMaNGOS
        s = int("8EB5DE915AA3D805FA7099CF61C0BB8A77990EA869078A0C5B9EEE55828F4505", 16)
        _, v = srp6.make_verifier("ADMINISTRATOR", "ADMINISTRATOR", s)
        self.assertEqual(srp6.to_db_hex(v), "312B99EEF1C0196BB73B79D114CE161C5D089319E6EF54FAA6117DAB8B672C14")

    def test_handshake(self):
        for _ in range(200):  # beaucoup d'essais : couvre les cas ou S/B/A ont des octets nuls
            s, v = srp6.make_verifier("AURORA", "secret")
            server = srp6.ServerSRP6("AURORA", v, s)
            client = srp6.ClientSRP6("AURORA", "secret")
            A, M1 = client.process_challenge(srp6.to_le(server.B, 32), srp6.to_le(s, 32))
            self.assertTrue(server.verify_client(A, M1))
            self.assertEqual(server.server_proof(), client.expected_server_proof())
            self.assertEqual(server.K, client.K)
            self.assertEqual(len(srp6.session_key_db_hex(server.K)), 80)

    def test_wrong_password(self):
        s, v = srp6.make_verifier("AURORA", "secret")
        server = srp6.ServerSRP6("AURORA", v, s)
        client = srp6.ClientSRP6("AURORA", "mauvais")
        A, M1 = client.process_challenge(srp6.to_le(server.B, 32), srp6.to_le(s, 32))
        self.assertFalse(server.verify_client(A, M1))

    def test_zero_A_rejected(self):
        s, v = srp6.make_verifier("AURORA", "secret")
        server = srp6.ServerSRP6("AURORA", v, s)
        self.assertFalse(server.verify_client(srp6.to_le(srp6.N, 32), b"\0" * 20))


if __name__ == "__main__":
    unittest.main()

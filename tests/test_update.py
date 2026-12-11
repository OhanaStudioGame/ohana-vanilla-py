"""Tests de SMSG_UPDATE_OBJECT (lancer : python -m unittest discover tests)."""
import struct
import unittest

from ohana.shared.bytebuf import PacketWriter
from ohana.world import update_fields as F
from ohana.world.crypt import HeaderCrypt
from ohana.world.update import UpdateValues, pack_guid


class TestUpdate(unittest.TestCase):
    def test_pack_guid(self):
        self.assertEqual(pack_guid(0), b"\x00")
        self.assertEqual(pack_guid(1), b"\x01\x01")
        self.assertEqual(pack_guid(0x0100000000000005), b"\x81\x05\x01")

    def test_values_mask(self):
        v = UpdateValues(F.PLAYER_END)
        v.set_uint32(F.UNIT_FIELD_LEVEL, 60)
        v.set_float(F.OBJECT_FIELD_SCALE_X, 1.0)
        v.set_uint32(F.UNIT_FIELD_HEALTH, 0)          # les champs nuls ne sont pas envoyes
        w = PacketWriter()
        v.write(w)
        data = w.data()
        blocks = data[0]
        self.assertEqual(blocks, 41)                  # 1282 champs -> 41 mots de 32 bits
        masks = struct.unpack_from("<41I", data, 1)
        self.assertEqual(masks[0], 1 << F.OBJECT_FIELD_SCALE_X)
        self.assertEqual(masks[F.UNIT_FIELD_LEVEL // 32], 1 << (F.UNIT_FIELD_LEVEL % 32))
        self.assertEqual(len(data), 1 + 41 * 4 + 2 * 4)
        self.assertEqual(struct.unpack_from("<2I", data, 1 + 41 * 4), (0x3F800000, 60))

    def test_header_crypt_roundtrip(self):
        key = bytes(range(40))
        server, client = HeaderCrypt(key), HeaderCrypt(key)
        for _ in range(100):                          # l'etat avance : tester plusieurs en-tetes de suite
            header = bytearray(b"\x00\x08\xa9\x00")
            client.decrypt(server.encrypt(header))
            self.assertEqual(header, bytearray(b"\x00\x08\xa9\x00"))


if __name__ == "__main__":
    unittest.main()

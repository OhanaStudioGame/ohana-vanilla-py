"""
Faux client 1.12.1 pour le serveur de monde : authentification complete puis ecran des personnages.

    python tests/fake_world_client.py NOM MOTDEPASSE [hote] [port_auth] [port_monde]
"""
import asyncio
import os
import struct
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ohana.auth import srp6  # noqa: E402
from ohana.world.crypt import HeaderCrypt  # noqa: E402
from ohana.world.opcodes import Opcode, opcode_name  # noqa: E402
from fake_client import login  # noqa: E402


class WorldClient:
    def __init__(self, reader, writer):
        self.r, self.w = reader, writer
        self.crypt = None

    async def send(self, opcode, payload=b""):
        header = bytearray(struct.pack(">H", len(payload) + 4) + struct.pack("<I", opcode))
        if self.crypt:
            self.crypt.encrypt(header)              # cote client : 6 octets chiffres
        self.w.write(bytes(header) + payload)
        await self.w.drain()

    async def recv(self):
        header = bytearray(await self.r.readexactly(4))
        if self.crypt:
            self.crypt.decrypt(header)              # cote client : 4 octets dechiffres
        size = struct.unpack(">H", header[:2])[0]
        opcode = struct.unpack("<H", header[2:])[0]
        return opcode, await self.r.readexactly(size - 2)

    async def expect(self, opcode):
        while True:
            op, data = await asyncio.wait_for(self.recv(), 5)
            if op == opcode:
                return data


def parse_char_enum(data):
    n, pos, out = data[0], 1, []
    for _ in range(n):
        guid = struct.unpack_from("<Q", data, pos)[0]
        pos += 8
        end = data.index(b"\0", pos)
        name = data[pos:end].decode()
        pos = end + 1
        race, cls, gender = data[pos], data[pos + 1], data[pos + 2]
        pos += 3 + 5
        level = data[pos]
        pos += 1
        zone, mapid = struct.unpack_from("<II", data, pos)
        pos += 8 + 12 + 4 + 4 + 1 + 12 + 20 * 5
        out.append({"guid": guid, "name": name, "race": race, "class": cls, "level": level, "zone": zone, "map": mapid})
    assert pos == len(data), "taille SMSG_CHAR_ENUM incoherente"
    return out


async def world_session(username, password, host, auth_port, world_port, scenario):
    res = await login(username, password, host, auth_port)
    assert res["ok"], res
    K = res["K"]
    r, w = await asyncio.open_connection(host, world_port)
    c = WorldClient(r, w)
    try:
        op, data = await c.recv()
        assert op == Opcode.SMSG_AUTH_CHALLENGE, opcode_name(op)
        server_seed = struct.unpack("<I", data)[0]
        client_seed = struct.unpack("<I", os.urandom(4))[0]
        account = username.upper().encode()
        digest = srp6.sha1(account, struct.pack("<I", 0), struct.pack("<I", client_seed),
                           struct.pack("<I", server_seed), K)
        addons = b"".join(n + b"\0" + bytes([1]) + struct.pack("<II", 0x4C1C776D, 0)
                          for n in (b"Blizzard_AuctionUI", b"Blizzard_RaidUI"))
        payload = (struct.pack("<II", 5875, 0) + account + b"\0" + struct.pack("<I", client_seed) + digest
                   + struct.pack("<I", len(addons)) + zlib.compress(addons))
        await c.send(Opcode.CMSG_AUTH_SESSION, payload)
        c.crypt = HeaderCrypt(K)
        resp = await c.expect(Opcode.SMSG_AUTH_RESPONSE)
        assert resp[0] == 0x0C, "AUTH_RESPONSE = 0x%02X" % resp[0]
        return await scenario(c)
    finally:
        w.close()


async def demo(c: WorldClient):
    await c.send(Opcode.CMSG_PING, struct.pack("<II", 1234, 50))
    assert struct.unpack("<I", await c.expect(Opcode.SMSG_PONG))[0] == 1234
    await c.send(Opcode.CMSG_CHAR_ENUM)
    chars = parse_char_enum(await c.expect(Opcode.SMSG_CHAR_ENUM))
    print("Personnages :", chars)
    return chars


if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) < 2:
        sys.exit(__doc__)
    host = a[2] if len(a) > 2 else "127.0.0.1"
    asyncio.run(world_session(a[0], a[1], host, int(a[3]) if len(a) > 3 else 3724,
                              int(a[4]) if len(a) > 4 else 8095, demo))

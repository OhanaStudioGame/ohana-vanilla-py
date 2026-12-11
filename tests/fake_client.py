"""
Faux client 1.12.1 : se connecte au serveur d'authentification comme le ferait WoW.exe.
Utile pour tester sans lancer le jeu :

    python tests/fake_client.py NOM MOTDEPASSE [hote] [port]
"""
import asyncio
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ohana.auth import srp6  # noqa: E402


def build_challenge(username: str, build: int = 5875) -> bytes:
    name = username.upper().encode()
    body = (b"WoW\0" + bytes([1, 12, 1]) + struct.pack("<H", build) + b"68x\0" + b"niW\0" + b"RFrf"
            + struct.pack("<I", 60) + bytes([127, 0, 0, 1]) + bytes([len(name)]) + name)
    return bytes([0x00, 0x03]) + struct.pack("<H", len(body)) + body


async def login(username, password, host="127.0.0.1", port=3724, build=5875) -> dict:
    r, w = await asyncio.open_connection(host, port)
    try:
        w.write(build_challenge(username, build))
        head = await r.readexactly(3)
        if head[2] != 0:
            return {"ok": False, "step": "challenge", "error": head[2]}
        B = await r.readexactly(32)
        glen = (await r.readexactly(1))[0]
        await r.readexactly(glen)
        nlen = (await r.readexactly(1))[0]
        await r.readexactly(nlen)
        s = await r.readexactly(32)
        await r.readexactly(16 + 1)

        client = srp6.ClientSRP6(username, password)
        A, M1 = client.process_challenge(B, s)
        w.write(bytes([0x01]) + A + M1 + b"\0" * 20 + bytes([0, 0]))
        res = await r.readexactly(2)
        if res[1] != 0:
            return {"ok": False, "step": "proof", "error": res[1]}
        M2 = await r.readexactly(20)
        await r.readexactly(4)
        if M2 != client.expected_server_proof():
            return {"ok": False, "step": "M2 du serveur invalide"}

        w.write(bytes([0x10, 0, 0, 0, 0]))
        hdr = await r.readexactly(3)
        size = struct.unpack("<H", hdr[1:])[0]
        body = await r.readexactly(size)
        count = body[4]
        pos, realms = 5, []
        for _ in range(count):
            icon, flags = struct.unpack_from("<IB", body, pos)
            pos += 5
            end = body.index(b"\0", pos)
            name = body[pos:end].decode()
            pos = end + 1
            end = body.index(b"\0", pos)
            addr = body[pos:end].decode()
            pos = end + 1
            pop, chars, cat, _ = struct.unpack_from("<fBBB", body, pos)
            pos += 7
            realms.append({"name": name, "address": addr, "flags": flags, "chars": chars, "icon": icon, "category": cat})
        return {"ok": True, "K": client.K, "realms": realms}
    finally:
        w.close()


if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) < 2:
        sys.exit(__doc__)
    res = asyncio.run(login(a[0], a[1], a[2] if len(a) > 2 else "127.0.0.1", int(a[3]) if len(a) > 3 else 3724))
    if res["ok"]:
        print("Connexion OK. Royaumes :")
        for rl in res["realms"]:
            etat = "hors ligne" if rl["flags"] & 2 else "en ligne"
            print("  - %-20s %-18s %s, %d perso(s)" % (rl["name"], rl["address"], etat, rl["chars"]))
    else:
        print("Echec :", res)

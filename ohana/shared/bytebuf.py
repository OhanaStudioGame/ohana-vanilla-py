"""
Lecture / ecriture de paquets binaires.

Le client WoW envoie des entiers en little-endian ("<" dans le module struct) :
  uint8 = B, uint16 = H, uint32 = I, uint64 = Q, float = f
Les chaines sont terminees par un octet nul (style C).
"""
from __future__ import annotations

import struct


class PacketWriter:
    def __init__(self):
        self.buf = bytearray()

    def uint8(self, v: int):
        self.buf += struct.pack("<B", v)
        return self

    def uint16(self, v: int):
        self.buf += struct.pack("<H", v)
        return self

    def uint32(self, v: int):
        self.buf += struct.pack("<I", v)
        return self

    def uint64(self, v: int):
        self.buf += struct.pack("<Q", v)
        return self

    def float(self, v: float):
        self.buf += struct.pack("<f", v)
        return self

    def bytes(self, b: bytes):
        self.buf += b
        return self

    def cstring(self, s: str):
        self.buf += s.encode("utf-8") + b"\x00"
        return self

    def data(self) -> bytes:
        return bytes(self.buf)

    def __len__(self):
        return len(self.buf)


class PacketReader:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def _take(self, fmt: str):
        size = struct.calcsize(fmt)
        if self.pos + size > len(self.data):
            raise ValueError("paquet trop court")
        (v,) = struct.unpack_from(fmt, self.data, self.pos)
        self.pos += size
        return v

    def uint8(self) -> int:
        return self._take("<B")

    def uint16(self) -> int:
        return self._take("<H")

    def uint32(self) -> int:
        return self._take("<I")

    def uint64(self) -> int:
        return self._take("<Q")

    def packed_guid(self) -> int:
        """Guid compresse : un octet-masque, puis seulement les octets non nuls."""
        mask, guid = self.uint8(), 0
        for i in range(8):
            if mask & (1 << i):
                guid |= self.uint8() << (8 * i)
        return guid

    def float(self) -> float:
        return self._take("<f")

    def bytes(self, n: int) -> bytes:
        if self.pos + n > len(self.data):
            raise ValueError("paquet trop court")
        b = self.data[self.pos:self.pos + n]
        self.pos += n
        return b

    def fourcc(self) -> str:
        """Champ de 4 octets ecrit a l'envers par le client ("68x\\0" -> "x86")."""
        return self.bytes(4)[::-1].strip(b"\x00").decode("ascii", "replace")

    def remaining(self) -> int:
        return len(self.data) - self.pos

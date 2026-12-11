"""
Construction de SMSG_UPDATE_OBJECT, LE paquet central du jeu.

    SMSG_UPDATE_OBJECT
      uint32  nombre de blocs
      uint8   0 (pas de transport)
      blocs...

Un bloc "creation d'objet" :
      uint8   type de mise a jour (3 = CREATE_OBJECT2 : un objet qui vient d'apparaitre)
      guid    compacte (voir pack_guid)
      uint8   type d'objet (4 = joueur)
      [bloc de mouvement]   drapeaux + position + vitesses
      [bloc de valeurs]     masque de bits + valeurs des champs presents

Le masque de bits est l'idee cle : sur 1282 champs, on n'envoie que ceux qui sont
non nuls. Le masque (41 x 32 bits) dit au client lesquels suivent, dans l'ordre.
"""
from __future__ import annotations

import struct

from ..shared.bytebuf import PacketWriter
from . import update_fields as F

UPDATETYPE_VALUES = 0            # quelques champs ont change
UPDATETYPE_CREATE_OBJECT = 2     # un objet existant entre dans ton champ de vision
UPDATETYPE_CREATE_OBJECT2 = 3    # un objet qui vient d'apparaitre (ou toi-meme a la connexion)

UPDATEFLAG_SELF = 0x01            # "cet objet, c'est toi"
UPDATEFLAG_ALL = 0x10
UPDATEFLAG_LIVING = 0x20          # unite vivante : position + vitesses
UPDATEFLAG_HAS_POSITION = 0x40

SPEED_WALK, SPEED_RUN, SPEED_RUN_BACK = 2.5, 7.0, 4.5
SPEED_SWIM, SPEED_SWIM_BACK, SPEED_TURN = 4.722222, 2.5, 3.141594


def pack_guid(guid: int) -> bytes:
    """GUID compacte : 1 octet-masque puis seulement les octets non nuls du GUID (sur 8)."""
    raw = struct.pack("<Q", guid)
    mask, out = 0, bytearray()
    for i, b in enumerate(raw):
        if b:
            mask |= 1 << i
            out.append(b)
    return bytes([mask]) + bytes(out)


class UpdateValues:
    """Tableau de champs 32 bits ; seuls les champs definis sont envoyes."""

    def __init__(self, count: int):
        self.count = count
        self.values: dict[int, int] = {}

    def set_uint32(self, index: int, value: int):
        self.values[index] = value & 0xFFFFFFFF

    def set_uint64(self, index: int, value: int):
        self.set_uint32(index, value & 0xFFFFFFFF)
        self.set_uint32(index + 1, value >> 32)

    def set_float(self, index: int, value: float):
        self.values[index] = struct.unpack("<I", struct.pack("<f", value))[0]

    def set_bytes(self, index: int, b0: int, b1: int = 0, b2: int = 0, b3: int = 0):
        self.set_uint32(index, b0 | (b1 << 8) | (b2 << 16) | (b3 << 24))

    def get(self, index: int) -> int:
        return self.values.get(index, 0)

    def set_byte(self, index: int, byte_pos: int, value: int):
        cur = self.get(index) & ~(0xFF << (byte_pos * 8))
        self.set_uint32(index, cur | ((value & 0xFF) << (byte_pos * 8)))

    def write(self, w: PacketWriter, only: list[int] | None = None, exclude: set[int] | None = None):
        """Ecrit le masque + les valeurs. `only` : liste de champs a envoyer meme s'ils valent 0
        (mise a jour) ; sinon tous les champs non nuls (creation), sauf ceux de `exclude`."""
        blocks = (self.count + 31) // 32
        mask = [0] * blocks
        if only is not None:
            present = sorted(set(only))
        else:
            present = sorted(i for i, v in self.values.items() if v and not (exclude and i in exclude))
        for i in present:
            mask[i // 32] |= 1 << (i % 32)
        w.uint8(blocks)
        for m in mask:
            w.uint32(m)
        for i in present:
            w.uint32(self.values.get(i, 0))


def movement_block(w: PacketWriter, flags: int, x: float, y: float, z: float, o: float, time_ms: int,
                   move_flags: int = 0):
    w.uint8(flags)
    if flags & UPDATEFLAG_LIVING:
        w.uint32(move_flags)                         # drapeaux de deplacement (0 = immobile)
        w.uint32(time_ms & 0xFFFFFFFF)
        w.float(x).float(y).float(z).float(o)
        w.uint32(0)                                  # temps de chute
        for speed in (SPEED_WALK, SPEED_RUN, SPEED_RUN_BACK, SPEED_SWIM, SPEED_SWIM_BACK, SPEED_TURN):
            w.float(speed)
    elif flags & UPDATEFLAG_HAS_POSITION:
        w.float(x).float(y).float(z).float(o)
    if flags & UPDATEFLAG_ALL:
        w.uint32(1)


def create_object_packet(guid: int, type_id: int, flags: int, pos: tuple, time_ms: int,
                         values: UpdateValues, update_type: int = UPDATETYPE_CREATE_OBJECT2,
                         move_flags: int = 0, exclude: set[int] | None = None) -> bytes:
    w = PacketWriter()
    w.uint32(1).uint8(0)                             # 1 bloc, pas de transport
    w.uint8(update_type)
    w.bytes(pack_guid(guid))
    w.uint8(type_id)
    movement_block(w, flags, *pos, time_ms, move_flags)
    values.write(w, exclude=exclude)
    return w.data()


def values_update_packet(guid: int, values: UpdateValues, fields: list[int]) -> bytes:
    """Bloc VALUES : seuls les champs qui ont change (ex. UNIT_FIELD_BYTES_1 quand on s'assoit)."""
    w = PacketWriter()
    w.uint32(1).uint8(0)
    w.uint8(UPDATETYPE_VALUES)
    w.bytes(pack_guid(guid))
    values.write(w, only=fields)
    return w.data()


__all__ = ["UpdateValues", "create_object_packet", "values_update_packet", "pack_guid", "F",
           "UPDATEFLAG_SELF", "UPDATEFLAG_ALL", "UPDATEFLAG_LIVING", "UPDATEFLAG_HAS_POSITION"]

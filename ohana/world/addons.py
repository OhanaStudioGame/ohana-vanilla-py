"""
Reponse a la liste des addons (SMSG_ADDON_INFO).

Dans CMSG_AUTH_SESSION, le client envoie la liste de ses addons, compressee avec zlib.
Pour chacun : nom, flags, CRC de la cle publique et CRC de l'URL.
Le serveur repond pour chaque addon. Si le CRC ne correspond pas a la cle Blizzard,
il renvoie la cle publique (256 octets) pour que le client fasse confiance aux addons
Blizzard_* (sinon l'interface peut etre "taintee").
"""
from __future__ import annotations

import logging
import zlib

from ..shared.bytebuf import PacketReader, PacketWriter

log = logging.getLogger("world")

BLIZZARD_MODULUS_CRC = 0x4C1C776D
BLIZZARD_MODULUS = bytes.fromhex(
    "C35B5084B93E32428CD0C748FA0E5D545AA30E14BA9E0DB95D8BEEB684934575"
    "FF31FE2F643F3D6D07D9449B408559344E10E1E74369EF7C16FCB4ED1B9528A8"
    "2376513157302B790850101C4A1A2CC88B8F052D223DDB5A247A0F1350378F5A"
    "CC9E04440E8701D4A315941634C6C2C3FB49FEE1F9DA8C503CBE2CBB57ED46B9"
    "AD8BC6DF0ED60FBE80B38B1E77CFAD22CFB74BCFFBF06B11452D7A8118F2927E"
    "98565D5E69720A0D030A85A2859CCBFB566E8F44BB8F0222686397BC85BAA8F7"
    "B540683C77866F4BD788CA8AD7CE36F0456ED564790F17FC64DD106FF3F5E0A6"
    "C3FB1B8C29EF8EE534CBD12ACE79C39A0D36EA01E0AA912054F072D81EC789D2"
)


def parse_addons(data: bytes) -> list[dict]:
    """data = la fin de CMSG_AUTH_SESSION : uint32 taille decompressee + bloc zlib."""
    if len(data) < 4:
        return []
    r = PacketReader(data)
    size = r.uint32()
    if not size or size > 0xFFFFF:
        return []
    try:
        raw = zlib.decompress(data[4:])
    except zlib.error:
        log.warning("Liste d'addons illisible")
        return []
    addons, pos = [], 0
    while pos < len(raw):
        end = raw.find(b"\0", pos)
        if end < 0 or end + 10 > len(raw):
            break
        name = raw[pos:end].decode("utf-8", "replace")
        r = PacketReader(raw[end + 1:end + 10])
        addons.append({"name": name, "flags": r.uint8(), "modulus_crc": r.uint32(), "url_crc": r.uint32()})
        pos = end + 10
    return addons


def build_addon_info(addons: list[dict]) -> bytes:
    w = PacketWriter()
    for a in addons:
        w.uint8(2)                                   # etat : addon Blizzard / reconnu
        flags = a["flags"]
        w.uint8(flags)
        if flags:
            send_key = a["modulus_crc"] != BLIZZARD_MODULUS_CRC
            w.uint8(1 if send_key else 0)
            if send_key:
                w.bytes(BLIZZARD_MODULUS)
            w.uint32(0)
        w.uint8(0)                                   # pas de nouvelle URL (octet obligatoire, sinon le client plante)
    return w.data()

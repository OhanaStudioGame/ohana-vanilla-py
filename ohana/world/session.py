"""
Une connexion d'un client au serveur de monde.

Format d'un paquet :
  client -> serveur : [taille: uint16 big-endian][opcode: uint32 LE][contenu]
  serveur -> client : [taille: uint16 big-endian][opcode: uint16 LE][contenu]
  ("taille" compte l'opcode + le contenu, pas les 2 octets de taille eux-memes)

Deroulement :
  1. le serveur envoie SMSG_AUTH_CHALLENGE (une graine aleatoire), en clair
  2. le client repond CMSG_AUTH_SESSION : compte + preuve SHA1 calculee avec la cle de session K
  3. le serveur verifie la preuve, active le chiffrement des en-tetes, repond SMSG_AUTH_RESPONSE
  4. ecran des personnages : CMSG_CHAR_ENUM / CHAR_CREATE / CHAR_DELETE
"""
from __future__ import annotations

import asyncio
import logging
import os
import struct
import unicodedata

from ..auth import srp6
from ..shared.bytebuf import PacketReader, PacketWriter
from .addons import build_addon_info, parse_addons
from .crypt import HeaderCrypt
from .opcodes import Opcode, opcode_name

log = logging.getLogger("world")

# Codes de reponse (ResponseCodes de CMaNGOS Classic)
AUTH_OK = 0x0C
AUTH_FAILED = 0x0D
AUTH_VERSION_MISMATCH = 0x14
AUTH_UNKNOWN_ACCOUNT = 0x15
AUTH_BANNED = 0x1C

CHAR_CREATE_SUCCESS = 0x2E
CHAR_CREATE_ERROR = 0x2F
CHAR_CREATE_FAILED = 0x30
CHAR_CREATE_NAME_IN_USE = 0x31
CHAR_CREATE_ACCOUNT_LIMIT = 0x35
CHAR_DELETE_SUCCESS = 0x39
CHAR_DELETE_FAILED = 0x3A
CHAR_LOGIN_NO_WORLD = 0x01       # CharLoginFailReasons (SMSG_CHARACTER_LOGIN_FAILED)
CHAR_NAME_NO_NAME = 0x43
CHAR_NAME_TOO_SHORT = 0x44
CHAR_NAME_TOO_LONG = 0x45
CHAR_NAME_INVALID_CHARACTER = 0x46

MAX_CHARACTERS = 10
SUPPORTED_BUILDS = (5875, 6005, 6141)
EQUIPMENT_SLOTS = 20       # 19 emplacements d'equipement + le 1er sac, affiches a l'ecran de selection

RACES = {1: "Humain", 2: "Orc", 3: "Nain", 4: "Elfe de la nuit", 5: "Mort-vivant", 6: "Tauren", 7: "Gnome", 8: "Troll"}
CLASSES = {1: "Guerrier", 2: "Paladin", 3: "Chasseur", 4: "Voleur", 5: "Pretre", 7: "Chaman", 8: "Mage", 9: "Demoniste", 11: "Druide"}


def normalize_name(raw: str) -> tuple[str | None, int]:
    """Comme CMaNGOS : 1re lettre en majuscule, le reste en minuscules, lettres uniquement."""
    name = raw.strip()
    if not name:
        return None, CHAR_NAME_NO_NAME
    if len(name) < 2:
        return None, CHAR_NAME_TOO_SHORT
    if len(name) > 12:
        return None, CHAR_NAME_TOO_LONG
    if not all(unicodedata.category(ch).startswith("L") for ch in name):
        return None, CHAR_NAME_INVALID_CHARACTER
    return name[0].upper() + name[1:].lower(), 0


class WorldSession:
    def __init__(self, server, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.server = server
        self.reader = reader
        self.writer = writer
        self.ip = (writer.get_extra_info("peername") or ("?",))[0]
        self.seed = int.from_bytes(os.urandom(4), "little")
        self.crypt: HeaderCrypt | None = None
        self.account_id = 0
        self.account = ""
        self.gmlevel = 0
        self.handlers = {
            Opcode.CMSG_PING: self.handle_ping,
            Opcode.CMSG_CHAR_ENUM: self.handle_char_enum,
            Opcode.CMSG_CHAR_CREATE: self.handle_char_create,
            Opcode.CMSG_CHAR_DELETE: self.handle_char_delete,
            Opcode.CMSG_PLAYER_LOGIN: self.handle_player_login,
        }

    # ------------------------------------------------------------------ reseau
    async def send(self, opcode: int, payload: bytes = b""):
        header = bytearray(struct.pack(">H", len(payload) + 2) + struct.pack("<H", opcode))
        if self.crypt:
            self.crypt.encrypt(header)
        self.writer.write(bytes(header) + payload)
        await self.writer.drain()
        log.debug("-> %s (%d octets)", opcode_name(opcode), len(payload))

    async def read_packet(self) -> tuple[int, bytes]:
        header = bytearray(await self.reader.readexactly(6))
        if self.crypt:
            self.crypt.decrypt(header)
        size = struct.unpack(">H", header[:2])[0]
        opcode = struct.unpack("<I", header[2:])[0]
        if size < 4 or size > 0x2800:
            raise ConnectionError("en-tete invalide (taille %d)" % size)
        payload = await self.reader.readexactly(size - 4)
        return opcode, payload

    async def run(self):
        log.debug("Connexion de %s", self.ip)
        try:
            await self.send(Opcode.SMSG_AUTH_CHALLENGE, struct.pack("<I", self.seed))
            opcode, payload = await asyncio.wait_for(self.read_packet(), 30)
            if opcode != Opcode.CMSG_AUTH_SESSION or not await self.handle_auth_session(payload):
                return
            while True:
                opcode, payload = await asyncio.wait_for(self.read_packet(), 120)
                handler = self.handlers.get(opcode)
                if handler is None:
                    log.debug("<- %s ignore (%d octets)", opcode_name(opcode), len(payload))
                    continue
                log.debug("<- %s", opcode_name(opcode))
                await handler(PacketReader(payload))
        except (asyncio.IncompleteReadError, ConnectionError, asyncio.TimeoutError):
            pass
        except Exception:
            log.exception("Erreur avec %s (%s)", self.account or self.ip, self.ip)
        finally:
            self.writer.close()
            if self.account:
                log.info("%s s'est deconnecte", self.account)

    # ------------------------------------------------------------------ authentification
    async def handle_auth_session(self, payload: bytes) -> bool:
        p = PacketReader(payload)
        build = p.uint32()
        p.uint32()                                  # identifiant du serveur (inutilise)
        end = payload.index(b"\0", p.pos)
        account = payload[p.pos:end].decode("utf-8", "replace").upper()
        p.pos = end + 1
        client_seed = p.uint32()
        digest = p.bytes(20)
        addons = parse_addons(payload[p.pos:])

        if build not in SUPPORTED_BUILDS:
            await self.send(Opcode.SMSG_AUTH_RESPONSE, bytes([AUTH_VERSION_MISMATCH]))
            return False

        row = await self.server.realmd.query_one(
            "SELECT a.id, a.gmlevel, a.sessionkey,"
            " (SELECT COUNT(*) FROM account_banned WHERE account_id = a.id AND active = 1"
            "    AND (expires_at = banned_at OR expires_at > UNIX_TIMESTAMP())) AS banned"
            " FROM account a WHERE a.username = %s", (account,))
        if row is None:
            await self.send(Opcode.SMSG_AUTH_RESPONSE, bytes([AUTH_UNKNOWN_ACCOUNT]))
            return False
        if row["banned"]:
            await self.send(Opcode.SMSG_AUTH_RESPONSE, bytes([AUTH_BANNED]))
            return False
        key_hex = row["sessionkey"] or ""
        if len(key_hex) != 80:                      # pas de cle valide : le compte ne s'est pas authentifie
            await self.send(Opcode.SMSG_AUTH_RESPONSE, bytes([AUTH_FAILED]))
            return False

        # La cle K, telle que l'a enregistree le serveur d'authentification (etape 1)
        K = srp6.to_le(int(key_hex, 16), 40)
        expected = srp6.sha1(account.encode(), struct.pack("<I", 0), struct.pack("<I", client_seed),
                             struct.pack("<I", self.seed), K)
        if expected != digest:
            log.warning("Preuve de session invalide pour %s", account)
            await self.send(Opcode.SMSG_AUTH_RESPONSE, bytes([AUTH_FAILED]))
            return False

        self.account_id, self.account, self.gmlevel = row["id"], account, row["gmlevel"]
        self.crypt = HeaderCrypt(K)                 # a partir d'ici, les en-tetes sont chiffres

        if addons:
            await self.send(Opcode.SMSG_ADDON_INFO, build_addon_info(addons))
        await self.send(Opcode.SMSG_AUTH_RESPONSE,
                        PacketWriter().uint8(AUTH_OK).uint32(0).uint8(0).uint32(0).data())
        # Tutoriels deja vus (8 x 32 bits). Tout a 1 = aucune bulle d'aide ; on les enregistrera plus tard.
        await self.send(Opcode.SMSG_TUTORIAL_FLAGS, struct.pack("<8I", *([0xFFFFFFFF] * 8)))
        await self.server.realmd.execute(
            "INSERT INTO account_logons (accountId, ip, loginTime, loginSource) VALUES (%s, %s, NOW(), 1)",
            (self.account_id, self.ip))
        log.info("\x1b[92m%s est connecte au monde\x1b[0m (%d addon(s))", account, len(addons))
        return True

    async def handle_ping(self, p: PacketReader):
        ping = p.uint32()
        await self.send(Opcode.SMSG_PONG, struct.pack("<I", ping))

    # ------------------------------------------------------------------ ecran des personnages
    async def handle_char_enum(self, p: PacketReader):
        chars = (await self.server.chars.list_for_account(self.account_id))[:MAX_CHARACTERS]
        w = PacketWriter().uint8(len(chars))
        for c in chars:
            w.uint64(c["guid"])
            w.cstring(c["name"])
            w.uint8(c["race"]).uint8(c["class"]).uint8(c["gender"])
            w.uint8(c["skin"]).uint8(c["face"]).uint8(c["hair_style"]).uint8(c["hair_color"])
            w.uint8(c["facial_hair"])
            w.uint8(0 if c["first_login"] and c["level"] == 1 else c["level"])
            w.uint32(c["zone"]).uint32(c["map"])
            w.float(c["x"]).float(c["y"]).float(c["z"])
            w.uint32(0)                             # guilde
            w.uint32(0)                             # flags (casque/cape caches, fantome...)
            w.uint8(1 if c["first_login"] else 0)   # premiere connexion -> cinematique
            w.uint32(0).uint32(0).uint32(0)         # familier : modele, niveau, famille
            for _ in range(EQUIPMENT_SLOTS):        # equipement visible : rien pour l'instant
                w.uint32(0).uint8(0)
        await self.send(Opcode.SMSG_CHAR_ENUM, w.data())
        log.info("Liste des personnages envoyee a %s (%d)", self.account, len(chars))

    async def handle_char_create(self, p: PacketReader):
        end = p.data.index(b"\0", p.pos)
        raw_name = p.data[p.pos:end].decode("utf-8", "replace")
        p.pos = end + 1
        race, cls, gender, skin, face, hair_style, hair_color, facial_hair, _outfit = (p.uint8() for _ in range(9))

        async def reply(code: int):
            await self.send(Opcode.SMSG_CHAR_CREATE, bytes([code]))

        name, err = normalize_name(raw_name)
        if err:
            return await reply(err)
        if await self.server.chars.name_exists(name):
            return await reply(CHAR_CREATE_NAME_IN_USE)
        if await self.server.chars.count_for_account(self.account_id) >= MAX_CHARACTERS:
            return await reply(CHAR_CREATE_ACCOUNT_LIMIT)

        # Point de depart lu dans la base du monde de CMaNGOS (et la combinaison race/classe validee au passage)
        start = await self.server.world_db.query_one(
            "SELECT map, zone, position_x, position_y, position_z, orientation"
            " FROM playercreateinfo WHERE race = %s AND class = %s", (race, cls))
        if start is None:
            log.warning("Combinaison race %d / classe %d refusee", race, cls)
            return await reply(CHAR_CREATE_FAILED)

        guid = await self.server.chars.create({
            "account": self.account_id, "name": name, "race": race, "class": cls, "gender": gender,
            "skin": skin, "face": face, "hair_style": hair_style, "hair_color": hair_color,
            "facial_hair": facial_hair, "map": start["map"], "zone": start["zone"],
            "x": start["position_x"], "y": start["position_y"], "z": start["position_z"],
            "orientation": start["orientation"],
        })
        await self.server.update_realm_characters(self.account_id)
        await reply(CHAR_CREATE_SUCCESS)
        log.info("Personnage cree : %s (%s %s, guid %d) pour %s", name, RACES.get(race, race),
                 CLASSES.get(cls, cls), guid, self.account)

    async def handle_char_delete(self, p: PacketReader):
        guid = p.uint32() | (p.uint32() << 32)
        c = await self.server.chars.get(guid)
        if c is None or c["account"] != self.account_id:
            await self.send(Opcode.SMSG_CHAR_DELETE, bytes([CHAR_DELETE_FAILED]))
            return
        await self.server.chars.delete(guid)
        await self.server.update_realm_characters(self.account_id)
        await self.send(Opcode.SMSG_CHAR_DELETE, bytes([CHAR_DELETE_SUCCESS]))
        log.info("Personnage supprime : %s (guid %d) par %s", c["name"], guid, self.account)

    async def handle_player_login(self, p: PacketReader):
        guid = p.uint32() | (p.uint32() << 32)
        c = await self.server.chars.get(guid)
        log.info("%s veut entrer dans le monde avec %s : ce sera l'etape 3 !", self.account,
                 c["name"] if c else guid)
        await self.send(Opcode.SMSG_CHARACTER_LOGIN_FAILED, bytes([CHAR_LOGIN_NO_WORLD]))

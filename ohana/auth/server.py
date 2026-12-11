"""
Serveur d'authentification (l'equivalent de realmd), port 3724.

Une connexion client se deroule ainsi :

    client                                   serveur
    ------                                   -------
    LOGON_CHALLENGE (nom du compte)  ---->
                                     <----   challenge SRP6 (B, g, N, s)
    LOGON_PROOF (A, M1)              ---->
                                     <----   preuve M2 (ou erreur "mot de passe")
    REALM_LIST                       ---->
                                     <----   liste des royaumes
    (le client se deconnecte et rejoint le serveur de monde du royaume choisi)

Chaque paquet commence par un octet de commande (AuthCmd). Il n'y a pas de taille
generique : chaque commande a son propre format, d'ou un "dispatcher" par commande.
"""
from __future__ import annotations

import asyncio
import logging

from ..shared.bytebuf import PacketReader, PacketWriter
from ..shared.database import Database
from . import srp6
from .opcodes import (AuthCmd, AuthResult, CLASSIC_REALM_CATEGORY, RealmFlags, SUPPORTED_BUILDS,
                      VERSION_CHALLENGE)

log = logging.getLogger("auth")

READ_TIMEOUT = 60          # secondes sans rien recevoir -> deconnexion
MAX_NAME = 16


class AuthSession:
    """Une connexion d'un client au serveur d'authentification."""

    def __init__(self, server: "AuthServer", reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.server = server
        self.db = server.db
        self.reader = reader
        self.writer = writer
        peer = writer.get_extra_info("peername") or ("?", 0)
        self.ip = peer[0]
        self.username = ""
        self.build = 0
        self.locale = ""
        self.os = ""
        self.platform = ""
        self.account_id = 0
        self.gmlevel = 0
        self.srp: srp6.ServerSRP6 | None = None
        self.authed = False

    # ------------------------------------------------------------------ boucle
    async def run(self):
        handlers = {
            AuthCmd.LOGON_CHALLENGE: self.handle_logon_challenge,
            AuthCmd.LOGON_PROOF: self.handle_logon_proof,
            AuthCmd.REALM_LIST: self.handle_realm_list,
        }
        log.debug("Connexion de %s", self.ip)
        try:
            while True:
                cmd_byte = await asyncio.wait_for(self.reader.readexactly(1), READ_TIMEOUT)
                cmd = cmd_byte[0]
                handler = handlers.get(cmd)
                if handler is None:
                    log.warning("%s : commande inconnue ou non geree 0x%02X, deconnexion", self.ip, cmd)
                    break
                # ordre impose : pas de preuve sans challenge, pas de liste sans authentification
                if cmd == AuthCmd.LOGON_PROOF and self.srp is None:
                    break
                if cmd == AuthCmd.REALM_LIST and not self.authed:
                    break
                if not await handler():
                    break
        except (asyncio.IncompleteReadError, ConnectionError, asyncio.TimeoutError):
            pass
        except Exception:
            log.exception("Erreur avec %s", self.ip)
        finally:
            self.writer.close()
            log.debug("Deconnexion de %s", self.ip)

    async def send(self, data: bytes):
        self.writer.write(data)
        await self.writer.drain()

    # ------------------------------------------------------------------ LOGON_CHALLENGE
    async def handle_logon_challenge(self) -> bool:
        # en-tete : error (1 octet) + taille du reste (2 octets)
        header = PacketReader(await self.reader.readexactly(3))
        header.uint8()
        size = header.uint16()
        if size < 30 or size > 30 + MAX_NAME + 4:
            return False
        p = PacketReader(await self.reader.readexactly(size))

        p.bytes(4)                                  # "WoW\0"
        version = (p.uint8(), p.uint8(), p.uint8())
        self.build = p.uint16()
        self.platform = p.fourcc()                  # "x86"
        self.os = p.fourcc()                        # "Win"
        self.locale = p.fourcc()                    # "frFR"
        p.uint32()                                  # decalage horaire
        p.bytes(4)                                  # IP locale du client
        name_len = p.uint8()
        if name_len > MAX_NAME:
            return False
        self.username = p.bytes(name_len).decode("utf-8", "replace").upper()

        log.info("Challenge : compte %s, client %d.%d.%d (build %d, %s) depuis %s",
                 self.username, *version, self.build, self.locale, self.ip)

        out = PacketWriter().uint8(AuthCmd.LOGON_CHALLENGE).uint8(0)

        if self.build not in SUPPORTED_BUILDS:
            log.warning("Build %d refuse (seul Vanilla 1.12.x est gere)", self.build)
            await self.send(out.uint8(AuthResult.FAILED_VERSION_INVALID).data())
            return False

        # Compte + bannissements en une seule requete
        row = await self.db.query_one(
            "SELECT a.id, a.gmlevel, a.v, a.s, a.locked, a.lockedIp,"
            " (SELECT COUNT(*) FROM ip_banned WHERE ip = %s AND (expires_at = banned_at OR expires_at > UNIX_TIMESTAMP())) AS ip_ban,"
            " (SELECT COUNT(*) FROM account_banned WHERE account_id = a.id AND active = 1"
            "    AND (expires_at = banned_at OR expires_at > UNIX_TIMESTAMP())) AS acc_ban"
            " FROM account a WHERE a.username = %s", (self.ip, self.username))

        if row is None:
            # CMaNGOS envoie un faux challenge pour ne pas reveler quels comptes existent ;
            # en local on reste simple et on dit directement "compte inconnu".
            log.info("Compte %s inconnu", self.username)
            await self.send(out.uint8(AuthResult.FAILED_UNKNOWN_ACCOUNT).data())
            return False
        if row["ip_ban"]:
            await self.send(out.uint8(AuthResult.FAILED_NOACCESS).data())
            return False
        if row["acc_ban"]:
            log.info("Compte %s banni", self.username)
            await self.send(out.uint8(AuthResult.FAILED_BANNED).data())
            return False
        if row["locked"] and row["lockedIp"] != self.ip:
            await self.send(out.uint8(AuthResult.FAILED_SUSPENDED).data())
            return False
        try:
            v, s = int(row["v"], 16), int(row["s"], 16)
        except (TypeError, ValueError):
            log.error("Colonnes v/s invalides pour %s", self.username)
            await self.send(out.uint8(AuthResult.FAILED_NOACCESS).data())
            return False

        self.account_id = row["id"]
        self.gmlevel = row["gmlevel"]
        self.srp = srp6.ServerSRP6(self.username, v, s)

        out.uint8(AuthResult.SUCCESS)
        out.bytes(srp6.to_le(self.srp.B, 32))       # B
        out.uint8(1).bytes(srp6.to_le(srp6.G))      # longueur de g, g
        out.uint8(32).bytes(srp6.to_le(srp6.N, 32))  # longueur de N, N
        out.bytes(srp6.to_le(s, 32))                # sel
        out.bytes(VERSION_CHALLENGE)                # 16 octets
        out.uint8(0)                                # securityFlags : ni PIN ni authenticator
        await self.send(out.data())
        return True

    # ------------------------------------------------------------------ LOGON_PROOF
    async def handle_logon_proof(self) -> bool:
        p = PacketReader(await self.reader.readexactly(74))
        A = p.bytes(32)
        M1 = p.bytes(20)
        p.bytes(20)                                 # crc_hash (verification des fichiers du client, ignoree)
        p.uint8()                                   # number_of_keys
        p.uint8()                                   # securityFlags

        if not self.srp.verify_client(A, M1):
            log.info("Mot de passe incorrect pour %s", self.username)
            # le client 1.x attend ici un paquet de 2 octets
            await self.send(bytes([AuthCmd.LOGON_PROOF, AuthResult.FAILED_UNKNOWN_ACCOUNT]))
            await self.db.execute("UPDATE account SET failed_logins = failed_logins + 1 WHERE id = %s",
                                  (self.account_id,))
            self.srp = None
            return True                              # le client peut reessayer sur la meme connexion

        # Mot de passe correct : on enregistre la cle de session pour le serveur de monde
        await self.db.execute(
            "UPDATE account SET sessionkey = %s, locale = %s, os = %s, platform = %s, failed_logins = 0"
            " WHERE id = %s",
            (srp6.session_key_db_hex(self.srp.K), self.locale[:4], self.os[:4], self.platform[:4], self.account_id))
        await self.db.execute(
            "INSERT INTO account_logons (accountId, ip, loginTime, loginSource) VALUES (%s, %s, NOW(), 0)",
            (self.account_id, self.ip))

        out = PacketWriter().uint8(AuthCmd.LOGON_PROOF).uint8(AuthResult.SUCCESS)
        out.bytes(self.srp.server_proof())          # M2
        out.uint32(0)                               # LoginFlags (format 1.12)
        await self.send(out.data())
        self.authed = True
        log.info("\x1b[92mCompte %s authentifie\x1b[0m", self.username)
        return True

    # ------------------------------------------------------------------ REALM_LIST
    async def handle_realm_list(self) -> bool:
        await self.reader.readexactly(4)            # 4 octets inutilises

        realms = await self.db.query(
            "SELECT r.id, r.name, r.address, r.port, r.icon, r.realmflags, r.timezone,"
            " r.allowedSecurityLevel, r.population, r.realmbuilds,"
            " COALESCE(c.numchars, 0) AS numchars"
            " FROM realmlist r LEFT JOIN realmcharacters c ON c.realmid = r.id AND c.acctid = %s"
            " WHERE (r.realmflags & 1) = 0 ORDER BY r.name", (self.account_id,))

        body = PacketWriter()
        visible = []
        for r in realms:
            if r["allowedSecurityLevel"] > self.gmlevel:
                continue                             # royaume reserve aux MJ
            visible.append(r)

        body.uint32(0)
        body.uint8(len(visible))
        for r in visible:
            builds = {int(b) for b in str(r["realmbuilds"] or "").split() if b.isdigit()}
            flags = r["realmflags"] & ~RealmFlags.SPECIFY_BUILD
            if builds and self.build not in builds:
                flags |= RealmFlags.OFFLINE          # royaume d'une autre extension : grise
            tz = r["timezone"] if r["timezone"] < len(CLASSIC_REALM_CATEGORY) else 1
            body.uint32(r["icon"])                   # type : 0 normal, 1 JcJ, 6 RP, 8 RP-JcJ
            body.uint8(flags)
            body.cstring(r["name"])
            body.cstring("%s:%d" % (r["address"], r["port"]))
            body.float(float(r["population"]))
            body.uint8(min(int(r["numchars"]), 255))
            body.uint8(CLASSIC_REALM_CATEGORY[tz])
            body.uint8(0)
        body.uint16(0x0002)

        out = PacketWriter().uint8(AuthCmd.REALM_LIST).uint16(len(body)).bytes(body.data())
        await self.send(out.data())
        log.info("Liste des royaumes envoyee a %s (%d royaume(s))", self.username, len(visible))
        return True


class AuthServer:
    def __init__(self, cfg: dict, db: Database):
        self.cfg = cfg
        self.db = db

    async def handle_client(self, reader, writer):
        await AuthSession(self, reader, writer).run()

    async def serve(self):
        host = self.cfg["auth"].get("bind", "0.0.0.0")
        port = int(self.cfg["auth"].get("port", 3724))
        server = await asyncio.start_server(self.handle_client, host, port)
        log.info("Serveur d'authentification a l'ecoute sur %s:%d", host, port)
        async with server:
            await server.serve_forever()

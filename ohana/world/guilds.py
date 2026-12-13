"""
Les guildes (etape 23).

CREER UNE GUILDE : LA CHARTE (PetitionsHandler.cpp)
  Le maitre des guildes (drapeaux PNJ « petitioner » 0x200 + « tabard designer » 0x400) vend une Charte de guilde
  (objet 5863, 10 pa) avec le nom choisi :
    CMSG_PETITION_SHOWLIST / SMSG_PETITION_SHOWLIST  ce qu'il propose
    CMSG_PETITION_BUY (pnj, ..., nom, ...)          achat : l'objet + une ligne dans `petition`
  On fait signer la charte (clic droit dessus, puis « Demander une signature » en ciblant un joueur) :
    CMSG_OFFER_PETITION (charte, joueur)            l'autre recoit SMSG_PETITION_SHOW_SIGNATURES
    CMSG_PETITION_SIGN (charte)                     -> SMSG_PETITION_SIGN_RESULTS aux deux
    MSG_PETITION_DECLINE                            refus
  Avec assez de signatures (9 sur un vrai serveur, reglable ici), on la rend au maitre des guildes :
    CMSG_TURN_IN_PETITION (charte)                  -> la guilde est creee ; les signataires en sont membres

LA GUILDE
  Rangs : 0 Maitre de guilde, 1 Officier, 2 Veteran, 3 Membre, 4 Initie (5 a 10 rangs), chacun avec des droits
  (parler et ecouter sur /g et /o, inviter, exclure, promouvoir, message du jour, notes...).
  Champs du joueur : PLAYER_GUILDID et PLAYER_GUILDRANK (publics : les autres voient « <Ma Guilde> » sous le nom,
  apres avoir demande le nom avec CMSG_GUILD_QUERY).
  /ginvite, /gpromote, /gdemote, /gremove, /gquit, /gleader, /gmotd, notes, rangs : un paquet CMSG_GUILD_* chacun,
  repondu par SMSG_GUILD_COMMAND_RESULT (erreur) ou SMSG_GUILD_EVENT (annonce a toute la guilde).
  SMSG_GUILD_ROSTER : la liste (en ligne ou non, niveau, classe, zone, notes, droits de chaque rang).
  Tabard : le dessinateur de tabards (MSG_TABARDVENDOR_ACTIVATE) ; MSG_SAVE_GUILD_EMBLEM coute 10 po au chef.
"""
from __future__ import annotations

import logging
import struct
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..shared.bytebuf import PacketReader, PacketWriter
from . import update_fields as F
from .opcodes import Opcode

if TYPE_CHECKING:
    from .session import WorldSession

log = logging.getLogger("world")

GR_GUILDMASTER, GR_OFFICER = 0, 1
RIGHT_GCHATLISTEN, RIGHT_GCHATSPEAK, RIGHT_OFFCHATLISTEN, RIGHT_OFFCHATSPEAK = 0x41, 0x42, 0x44, 0x48
RIGHT_PROMOTE, RIGHT_DEMOTE, RIGHT_INVITE, RIGHT_REMOVE = 0xC0, 0x140, 0x50, 0x60
RIGHT_SETMOTD, RIGHT_EPNOTE, RIGHT_VIEWOFFNOTE, RIGHT_EOFFNOTE = 0x1040, 0x2040, 0x4040, 0x8040
RIGHT_MODIFY_INFO, RIGHT_ALL = 0x10040, 0xFF1FF
RANKS_MIN, RANKS_MAX = 5, 10
# SMSG_GUILD_COMMAND_RESULT
GUILD_CREATE_S, GUILD_INVITE_S, GUILD_QUIT_S, GUILD_FOUNDER_S = 0x00, 0x01, 0x03, 0x0E
ERR_PLAYER_NO_MORE_IN_GUILD, ERR_ALREADY_IN_GUILD_S, ERR_ALREADY_INVITED_TO_GUILD_S = 0x00, 0x03, 0x05
ERR_GUILD_NAME_INVALID, ERR_GUILD_NAME_EXISTS_S, ERR_GUILD_LEADER_LEAVE, ERR_GUILD_PERMISSIONS = 0x06, 0x07, 0x08, 0x08
ERR_GUILD_PLAYER_NOT_IN_GUILD, ERR_GUILD_PLAYER_NOT_IN_GUILD_S, ERR_GUILD_PLAYER_NOT_FOUND_S = 0x09, 0x0A, 0x0B
ERR_GUILD_NOT_ALLIED, ERR_GUILD_RANK_TOO_HIGH_S, ERR_GUILD_RANK_TOO_LOW_S, ERR_GUILD_RANK_IN_USE = 0x0C, 0x0D, 0x0E, 0x12
# SMSG_GUILD_EVENT
GE_PROMOTION, GE_DEMOTION, GE_MOTD, GE_JOINED, GE_LEFT, GE_REMOVED = 0, 1, 2, 3, 4, 5
GE_LEADER_IS, GE_LEADER_CHANGED, GE_DISBANDED, GE_TABARDCHANGE, GE_SIGNED_ON, GE_SIGNED_OFF = 6, 7, 8, 9, 12, 13
# Chartes
GUILD_CHARTER, GUILD_CHARTER_COST, CHARTER_DISPLAY_ID = 5863, 1000, 16161
PETITION_TURN_OK, PETITION_TURN_ALREADY_IN_GUILD, PETITION_TURN_NEED_MORE_SIGNATURES = 0, 2, 4
PETITION_SIGN_OK, PETITION_SIGN_ALREADY_SIGNED = 0, 1
UNIT_NPC_FLAG_PETITIONER, UNIT_NPC_FLAG_TABARDDESIGNER = 0x200, 0x400
EMBLEM_SUCCESS, EMBLEM_NOGUILD, EMBLEM_NOTGUILDMASTER, EMBLEM_NOTENOUGHMONEY, EMBLEM_INVALIDVENDOR = 0, 2, 3, 4, 5
EMBLEM_COST = 10 * 10000
CHAT_MSG_GUILD, CHAT_MSG_OFFICER = 0x03, 0x04
DEFAULT_RANKS = {
    "frFR": ["Maître de guilde", "Officier", "Vétéran", "Membre", "Initié"],
    "enUS": ["Guild Master", "Officer", "Veteran", "Member", "Initiate"],
}
DEFAULT_RIGHTS = [RIGHT_ALL, RIGHT_ALL] + [RIGHT_GCHATLISTEN | RIGHT_GCHATSPEAK] * 3


@dataclass
class Member:
    rank: int
    pnote: str = ""
    offnote: str = ""


@dataclass
class Guild:
    id: int
    name: str
    leader: int
    motd: str = ""
    info: str = ""
    created: int = 0
    emblem: tuple = (-1, -1, -1, -1, -1)
    ranks: list = field(default_factory=list)        # [[nom, droits]]
    members: dict = field(default_factory=dict)      # guid -> Member

    def has_right(self, rank: int, right: int) -> bool:
        return 0 <= rank < len(self.ranks) and (self.ranks[rank][1] & right) == right

    def lowest_rank(self) -> int:
        return len(self.ranks) - 1


class GuildManager:
    def __init__(self, server):
        self.server = server
        self.guilds: dict[int, Guild] = {}
        self.invited: dict[int, tuple[int, int]] = {}  # invite -> (guilde, qui l'a invite)

    @property
    def db(self):
        return self.server.chars

    def signatures_needed(self) -> int:
        return int(self.server.wcfg.get("guild_charter_signatures", 9))

    # ------------------------------------------------------------------ chargement
    async def load(self):
        for g in await self.db.query("SELECT * FROM guild"):
            self.guilds[g["guildid"]] = Guild(g["guildid"], g["name"], g["leaderguid"], g["motd"], g["info"],
                                              g["createdate"], (g["emblem_style"], g["emblem_color"], g["border_style"],
                                                                g["border_color"], g["background_color"]))
        for r in await self.db.query("SELECT * FROM guild_rank ORDER BY guildid, rid"):
            if r["guildid"] in self.guilds:
                self.guilds[r["guildid"]].ranks.append([r["rname"], r["rights"]])
        for m in await self.db.query("SELECT * FROM guild_member"):
            if m["guildid"] in self.guilds:
                self.guilds[m["guildid"]].members[m["guid"]] = Member(m["rank"], m["pnote"], m["offnote"])
        log.info("%d guilde(s) chargee(s)", len(self.guilds))

    def of(self, s: "WorldSession") -> Guild | None:
        gid = s.player.values.get(F.PLAYER_GUILDID) if s.player and s.player.values else 0
        return self.guilds.get(gid)

    def guild_of_guid(self, guid: int) -> Guild | None:
        return next((g for g in self.guilds.values() if guid in g.members), None)

    def by_name(self, name: str) -> Guild | None:
        return next((g for g in self.guilds.values() if g.name.lower() == name.lower()), None)

    def rank_of(self, s: "WorldSession") -> int:
        return s.player.values.get(F.PLAYER_GUILDRANK)

    def online(self, g: Guild) -> list["WorldSession"]:
        out = []
        for guid in g.members:
            s = self.server.world.sessions.get(guid)
            if s is not None and s.player is not None:
                out.append(s)
        return out

    async def member_by_name(self, g: Guild, name: str) -> int:
        rows = await self.db.query("SELECT guid FROM characters WHERE name = ?", (name,))
        return rows[0]["guid"] if rows and rows[0]["guid"] in g.members else 0

    # ------------------------------------------------------------------ paquets
    async def result(self, s: "WorldSession", cmd: int, name: str, err: int):
        await s.send(Opcode.SMSG_GUILD_COMMAND_RESULT, struct.pack("<I", cmd) + name.encode() + b"\0" + struct.pack("<I", err))

    async def event(self, g: Guild, ev: int, *strings: str, guid: int = 0, only=None):
        data = struct.pack("<BB", ev, len(strings)) + b"".join(x.encode() + b"\0" for x in strings)
        if guid:
            data += struct.pack("<Q", guid)
        for m in (only if only is not None else self.online(g)):
            await m.send(Opcode.SMSG_GUILD_EVENT, data)

    async def set_fields(self, s: "WorldSession", gid: int, rank: int):
        v = s.player.values
        v.set_uint32(F.PLAYER_GUILDID, gid)
        v.set_uint32(F.PLAYER_GUILDRANK, rank)
        fields = [F.PLAYER_GUILDID, F.PLAYER_GUILDRANK]
        await self.server.combat.update_player(s, fields, fields)

    async def send_query(self, s: "WorldSession", g: Guild):
        w = PacketWriter().uint32(g.id).cstring(g.name)
        for i in range(RANKS_MAX):
            w.cstring(g.ranks[i][0] if i < len(g.ranks) else "")
        for e in g.emblem:
            w.uint32(e & 0xFFFFFFFF)
        await s.send(Opcode.SMSG_GUILD_QUERY_RESPONSE, w.data())

    async def send_roster(self, s: "WorldSession", g: Guild):
        """SMSG_GUILD_ROSTER : la fenetre de guilde (Guild::Roster)."""
        offline = [guid for guid in g.members if guid not in self.server.world.sessions]
        info = {}
        if offline:
            marks = ",".join("?" * len(offline))
            for r in await self.db.query("SELECT guid, name, level, class, zone, logout_time FROM characters"
                                         " WHERE guid IN (%s)" % marks, tuple(offline)):
                info[r["guid"]] = r
        view_off = g.has_right(self.rank_of(s), RIGHT_VIEWOFFNOTE)
        w = PacketWriter().uint32(len(g.members)).cstring(g.motd).cstring(g.info).uint32(len(g.ranks))
        for _name, rights in g.ranks:
            w.uint32(rights)
        now = time.time()
        for guid, m in g.members.items():
            o = self.server.world.sessions.get(guid)
            w.uint64(guid)
            if o is not None and o.player is not None:
                p = o.player
                w.uint8(1).cstring(p.name).uint32(m.rank).uint8(p.level).uint8(p.cls).uint32(p.zone)
            else:
                r = info.get(guid, {"name": "?", "level": 1, "class": 1, "zone": 0, "logout_time": 0})
                w.uint8(0).cstring(r["name"]).uint32(m.rank).uint8(r["level"]).uint8(r["class"]).uint32(r["zone"])
                w.float(max(0.0, (now - (r["logout_time"] or now)) / 86400))
            w.cstring(m.pnote).cstring(m.offnote if view_off else "")
        await s.send(Opcode.SMSG_GUILD_ROSTER, w.data())

    async def roster_all(self, g: Guild):
        for m in self.online(g):
            await self.send_roster(m, g)

    # ------------------------------------------------------------------ creation / membres
    async def create(self, leader: "WorldSession", name: str) -> Guild:
        now = int(time.time())
        gid = await self.db.execute("INSERT INTO guild (name, leaderguid, motd, info, createdate) VALUES (?, ?, ?, '', ?)",
                                    (name, leader.player.guid, "", now))
        g = Guild(gid, name, leader.player.guid, "", "", now)
        names = DEFAULT_RANKS.get(leader.locale, DEFAULT_RANKS["enUS"])
        for rid, (rname, rights) in enumerate(zip(names, DEFAULT_RIGHTS)):
            g.ranks.append([rname, rights])
            await self.db.execute("INSERT INTO guild_rank VALUES (?, ?, ?, ?)", (gid, rid, rname, rights))
        self.guilds[gid] = g
        await self.add_member(g, leader.player.guid, GR_GUILDMASTER)
        log.info("Guilde <%s> creee par %s", name, leader.player.name)
        return g

    async def add_member(self, g: Guild, guid: int, rank: int):
        g.members[guid] = Member(rank)
        await self.db.execute("INSERT OR REPLACE INTO guild_member (guildid, guid, rank) VALUES (?, ?, ?)", (g.id, guid, rank))
        s = self.server.world.sessions.get(guid)
        if s is not None and s.player is not None:
            await self.set_fields(s, g.id, rank)

    async def del_member(self, g: Guild, guid: int):
        g.members.pop(guid, None)
        await self.db.execute("DELETE FROM guild_member WHERE guid = ?", (guid,))
        s = self.server.world.sessions.get(guid)
        if s is not None and s.player is not None:
            await self.set_fields(s, 0, 0)

    async def set_rank(self, g: Guild, guid: int, rank: int):
        g.members[guid].rank = rank
        await self.db.execute("UPDATE guild_member SET rank = ? WHERE guid = ?", (rank, guid))
        s = self.server.world.sessions.get(guid)
        if s is not None and s.player is not None:
            await self.set_fields(s, g.id, rank)

    async def disband(self, g: Guild):
        await self.event(g, GE_DISBANDED)
        for guid in list(g.members):
            await self.del_member(g, guid)
        for table in ("guild", "guild_rank", "guild_member"):
            await self.db.execute("DELETE FROM %s WHERE guildid = ?" % table, (g.id,))
        self.guilds.pop(g.id, None)
        log.info("Guilde <%s> dissoute", g.name)

    async def check(self, s: "WorldSession", right: int = 0) -> Guild | None:
        """La guilde du joueur, s'il a le droit demande (sinon le message d'erreur)."""
        g = self.of(s)
        if g is None:
            await self.result(s, GUILD_CREATE_S, "", ERR_GUILD_PLAYER_NOT_IN_GUILD)
            return None
        if right and not g.has_right(self.rank_of(s), right):
            await self.result(s, GUILD_INVITE_S, "", ERR_GUILD_PERMISSIONS)
            return None
        return g

    # ------------------------------------------------------------------ connexion
    async def on_login(self, s: "WorldSession"):
        g = self.guild_of_guid(s.player.guid)
        if g is None:
            return
        await self.set_fields(s, g.id, g.members[s.player.guid].rank)
        await self.event(g, GE_MOTD, g.motd, only=[s])
        await self.event(g, GE_SIGNED_ON, s.player.name, guid=s.player.guid,
                         only=[m for m in self.online(g) if m is not s])

    async def on_logout(self, s: "WorldSession"):
        """Appele apres le retrait du monde."""
        self.invited.pop(s.player.guid, None)
        await self.db.execute("UPDATE characters SET logout_time = ? WHERE guid = ?", (int(time.time()), s.player.guid))
        g = self.guild_of_guid(s.player.guid)
        if g is not None:
            await self.event(g, GE_SIGNED_OFF, s.player.name, guid=s.player.guid)

    async def chat(self, s: "WorldSession", officer: bool, lang: int, text: str):
        from .chat import chat_packet
        g = self.of(s)
        if g is None:
            return await self.result(s, GUILD_CREATE_S, "", ERR_GUILD_PLAYER_NOT_IN_GUILD)
        speak, listen = (RIGHT_OFFCHATSPEAK, RIGHT_OFFCHATLISTEN) if officer else (RIGHT_GCHATSPEAK, RIGHT_GCHATLISTEN)
        if not g.has_right(self.rank_of(s), speak):
            return await self.result(s, GUILD_INVITE_S, "", ERR_GUILD_PERMISSIONS)
        data = chat_packet(CHAT_MSG_OFFICER if officer else CHAT_MSG_GUILD, lang, s.player.guid, text)
        for m in self.online(g):
            if g.has_right(g.members[m.player.guid].rank, listen):
                await m.send(Opcode.SMSG_MESSAGECHAT, data)

    # ------------------------------------------------------------------ CMSG_GUILD_*
    async def handle_query(self, s: "WorldSession", p: PacketReader):
        g = self.guilds.get(p.uint32())
        if g is not None:
            await self.send_query(s, g)

    async def handle_invite(self, s: "WorldSession", p: PacketReader):
        from .chat import read_cstring
        from .groups import team
        name = read_cstring(p)
        target = self.server.world.find_by_name(name)
        if target is None or target.player is None:
            return await self.result(s, GUILD_INVITE_S, name, ERR_GUILD_PLAYER_NOT_FOUND_S)
        g = await self.check(s)
        if g is None:
            return
        if team(target.player.race) != team(s.player.race):
            return await self.result(s, GUILD_INVITE_S, name, ERR_GUILD_NOT_ALLIED)
        if self.guild_of_guid(target.player.guid):
            return await self.result(s, GUILD_INVITE_S, target.player.name, ERR_ALREADY_IN_GUILD_S)
        if target.player.guid in self.invited:
            return await self.result(s, GUILD_INVITE_S, target.player.name, ERR_ALREADY_INVITED_TO_GUILD_S)
        if not g.has_right(self.rank_of(s), RIGHT_INVITE):
            return await self.result(s, GUILD_INVITE_S, "", ERR_GUILD_PERMISSIONS)
        self.invited[target.player.guid] = (g.id, s.player.guid)
        await target.send(Opcode.SMSG_GUILD_INVITE, s.player.name.encode() + b"\0" + g.name.encode() + b"\0")
        await self.result(s, GUILD_INVITE_S, target.player.name, 0)
        log.info("%s invite %s dans <%s>", s.player.name, target.player.name, g.name)

    async def handle_accept(self, s: "WorldSession", p: PacketReader):
        gid, _inviter = self.invited.pop(s.player.guid, (0, 0))
        g = self.guilds.get(gid)
        if g is None or self.guild_of_guid(s.player.guid):
            return
        await self.add_member(g, s.player.guid, g.lowest_rank())
        await self.event(g, GE_JOINED, s.player.name, guid=s.player.guid)
        log.info("%s rejoint <%s>", s.player.name, g.name)

    async def handle_decline(self, s: "WorldSession", p: PacketReader):
        _gid, inviter = self.invited.pop(s.player.guid, (0, 0))
        o = self.server.world.sessions.get(inviter)
        if o is not None and o.player is not None:
            await o.send(Opcode.SMSG_GUILD_DECLINE, s.player.name.encode() + b"\0")

    async def handle_info(self, s: "WorldSession", p: PacketReader):
        g = await self.check(s)
        if g is None:
            return
        t = time.localtime(g.created)
        accounts = len({r["account"] for r in await self.db.query(
            "SELECT account FROM characters WHERE guid IN (%s)" % ",".join("?" * len(g.members)), tuple(g.members))})
        await s.send(Opcode.SMSG_GUILD_INFO, g.name.encode() + b"\0" +
                     struct.pack("<IIIII", t.tm_mday, t.tm_mon, t.tm_year, len(g.members), accounts))

    async def handle_roster(self, s: "WorldSession", p: PacketReader):
        g = self.of(s)
        if g is not None:
            await self.send_roster(s, g)

    async def handle_promote(self, s: "WorldSession", p: PacketReader, demote: bool = False):
        from .chat import read_cstring
        name = read_cstring(p)
        g = await self.check(s, RIGHT_DEMOTE if demote else RIGHT_PROMOTE)
        if g is None:
            return
        guid = await self.member_by_name(g, name)
        if not guid:
            return await self.result(s, GUILD_INVITE_S, name, ERR_GUILD_PLAYER_NOT_IN_GUILD_S)
        if guid == s.player.guid:
            return await self.result(s, GUILD_INVITE_S, "", ERR_GUILD_NAME_INVALID)
        mine, theirs = self.rank_of(s), g.members[guid].rank
        if demote:
            if mine >= theirs:
                return await self.result(s, GUILD_INVITE_S, name, ERR_GUILD_RANK_TOO_HIGH_S)
            if theirs >= g.lowest_rank():
                return await self.result(s, GUILD_INVITE_S, name, ERR_GUILD_RANK_TOO_LOW_S)
            new = theirs + 1
        else:
            if mine + 1 >= theirs:
                return await self.result(s, GUILD_INVITE_S, name, ERR_GUILD_RANK_TOO_HIGH_S)
            new = theirs - 1
        await self.set_rank(g, guid, new)
        await self.event(g, GE_DEMOTION if demote else GE_PROMOTION, s.player.name, name, g.ranks[new][0])

    async def handle_demote(self, s: "WorldSession", p: PacketReader):
        await self.handle_promote(s, p, demote=True)

    async def handle_leave(self, s: "WorldSession", p: PacketReader):
        g = await self.check(s)
        if g is None:
            return
        if s.player.guid == g.leader:
            if len(g.members) > 1:
                return await self.result(s, GUILD_QUIT_S, "", ERR_GUILD_LEADER_LEAVE)
            return await self.disband(g)
        await self.result(s, GUILD_QUIT_S, g.name, ERR_PLAYER_NO_MORE_IN_GUILD)
        await self.del_member(g, s.player.guid)
        await self.event(g, GE_LEFT, s.player.name, guid=s.player.guid)

    async def handle_remove(self, s: "WorldSession", p: PacketReader):
        from .chat import read_cstring
        name = read_cstring(p)
        g = await self.check(s, RIGHT_REMOVE)
        if g is None:
            return
        guid = await self.member_by_name(g, name)
        if not guid:
            return await self.result(s, GUILD_INVITE_S, name, ERR_GUILD_PLAYER_NOT_IN_GUILD_S)
        if g.members[guid].rank == GR_GUILDMASTER:
            return await self.result(s, GUILD_QUIT_S, "", ERR_GUILD_LEADER_LEAVE)
        if self.rank_of(s) >= g.members[guid].rank:
            return await self.result(s, GUILD_QUIT_S, name, ERR_GUILD_RANK_TOO_HIGH_S)
        await self.del_member(g, guid)
        await self.event(g, GE_REMOVED, name, s.player.name)
        o = self.server.world.sessions.get(guid)
        if o is not None and o.player is not None:
            await self.event(g, GE_REMOVED, name, s.player.name, only=[o])

    async def handle_disband(self, s: "WorldSession", p: PacketReader):
        g = await self.check(s)
        if g is None:
            return
        if s.player.guid != g.leader:
            return await self.result(s, GUILD_INVITE_S, "", ERR_GUILD_PERMISSIONS)
        await self.disband(g)

    async def handle_leader(self, s: "WorldSession", p: PacketReader):
        from .chat import read_cstring
        name = read_cstring(p)
        g = await self.check(s)
        if g is None:
            return
        if s.player.guid != g.leader:
            return await self.result(s, GUILD_INVITE_S, "", ERR_GUILD_PERMISSIONS)
        guid = await self.member_by_name(g, name)
        if not guid:
            return await self.result(s, GUILD_INVITE_S, name, ERR_GUILD_PLAYER_NOT_IN_GUILD_S)
        g.leader = guid
        await self.db.execute("UPDATE guild SET leaderguid = ? WHERE guildid = ?", (guid, g.id))
        await self.set_rank(g, guid, GR_GUILDMASTER)
        await self.set_rank(g, s.player.guid, GR_OFFICER)
        await self.event(g, GE_LEADER_CHANGED, s.player.name, name)

    async def handle_motd(self, s: "WorldSession", p: PacketReader):
        from .chat import read_cstring
        motd = read_cstring(p) if p.remaining() else ""
        g = await self.check(s, RIGHT_SETMOTD)
        if g is None:
            return
        g.motd = motd
        await self.db.execute("UPDATE guild SET motd = ? WHERE guildid = ?", (motd, g.id))
        await self.event(g, GE_MOTD, motd)

    async def handle_info_text(self, s: "WorldSession", p: PacketReader):
        from .chat import read_cstring
        text = read_cstring(p)
        g = await self.check(s, RIGHT_MODIFY_INFO)
        if g is None:
            return
        g.info = text
        await self.db.execute("UPDATE guild SET info = ? WHERE guildid = ?", (text, g.id))

    async def handle_note(self, s: "WorldSession", p: PacketReader, officer: bool = False):
        from .chat import read_cstring
        name = read_cstring(p)
        g = await self.check(s, RIGHT_EOFFNOTE if officer else RIGHT_EPNOTE)
        if g is None:
            return
        guid = await self.member_by_name(g, name)
        if not guid:
            return await self.result(s, GUILD_INVITE_S, name, ERR_GUILD_PLAYER_NOT_IN_GUILD_S)
        note = read_cstring(p)[:31]
        if officer:
            g.members[guid].offnote = note
        else:
            g.members[guid].pnote = note
        await self.db.execute("UPDATE guild_member SET %s = ? WHERE guid = ?" % ("offnote" if officer else "pnote"),
                              (note, guid))
        await self.send_roster(s, g)

    async def handle_officer_note(self, s: "WorldSession", p: PacketReader):
        await self.handle_note(s, p, officer=True)

    async def handle_rank(self, s: "WorldSession", p: PacketReader):
        from .chat import read_cstring
        g = await self.check(s)
        if g is None:
            return
        if s.player.guid != g.leader:
            return await self.result(s, GUILD_INVITE_S, "", ERR_GUILD_PERMISSIONS)
        rid, rights, name = p.uint32(), p.uint32(), read_cstring(p)
        if rid >= len(g.ranks):
            return
        if rid == GR_GUILDMASTER:
            rights = RIGHT_ALL                                # le chef garde tous ses droits
        g.ranks[rid] = [name, rights]
        await self.db.execute("UPDATE guild_rank SET rname = ?, rights = ? WHERE guildid = ? AND rid = ?",
                              (name, rights, g.id, rid))
        for m in self.online(g):
            await self.send_query(m, g)
        await self.roster_all(g)

    async def handle_add_rank(self, s: "WorldSession", p: PacketReader):
        from .chat import read_cstring
        name = read_cstring(p)
        g = await self.check(s)
        if g is None:
            return
        if s.player.guid != g.leader:
            return await self.result(s, GUILD_INVITE_S, "", ERR_GUILD_PERMISSIONS)
        if len(g.ranks) >= RANKS_MAX:
            return
        rights = RIGHT_GCHATLISTEN | RIGHT_GCHATSPEAK
        g.ranks.append([name, rights])
        await self.db.execute("INSERT INTO guild_rank VALUES (?, ?, ?, ?)", (g.id, len(g.ranks) - 1, name, rights))
        for m in self.online(g):
            await self.send_query(m, g)
        await self.roster_all(g)

    async def handle_del_rank(self, s: "WorldSession", p: PacketReader):
        g = await self.check(s)
        if g is None:
            return
        if s.player.guid != g.leader:
            return await self.result(s, GUILD_INVITE_S, "", ERR_GUILD_PERMISSIONS)
        if len(g.ranks) <= RANKS_MIN:
            return
        last = len(g.ranks) - 1
        if any(m.rank == last for m in g.members.values()):
            return await self.result(s, GUILD_INVITE_S, "", ERR_GUILD_RANK_IN_USE)
        g.ranks.pop()
        await self.db.execute("DELETE FROM guild_rank WHERE guildid = ? AND rid = ?", (g.id, last))
        for m in self.online(g):
            await self.send_query(m, g)
        await self.roster_all(g)

    # ------------------------------------------------------------------ tabard
    def npc(self, s: "WorldSession", guid: int, flag: int):
        from .gossip import visible_creature
        c = visible_creature(s, guid)
        if c is None or not c.values.get(F.UNIT_NPC_FLAGS) & flag:
            return None
        return c

    async def handle_save_emblem(self, s: "WorldSession", p: PacketReader):
        guid = p.uint64()
        emblem = tuple(p.uint32() for _ in range(5))
        reply = lambda code: s.send(Opcode.MSG_SAVE_GUILD_EMBLEM, struct.pack("<I", code))   # noqa: E731
        if self.npc(s, guid, UNIT_NPC_FLAG_TABARDDESIGNER) is None:
            return await reply(EMBLEM_INVALIDVENDOR)
        g = self.of(s)
        if g is None:
            return await reply(EMBLEM_NOGUILD)
        if g.leader != s.player.guid:
            return await reply(EMBLEM_NOTGUILDMASTER)
        if s.inventory.money < EMBLEM_COST:
            return await reply(EMBLEM_NOTENOUGHMONEY)
        await s.inventory.modify_money(-EMBLEM_COST)
        g.emblem = tuple(x if x < 0x80000000 else x - 0x100000000 for x in emblem)
        await self.db.execute("UPDATE guild SET emblem_style = ?, emblem_color = ?, border_style = ?, border_color = ?,"
                              " background_color = ? WHERE guildid = ?", (*g.emblem, g.id))
        await reply(EMBLEM_SUCCESS)
        for m in self.online(g):
            await self.send_query(m, g)
        log.info("<%s> a un nouveau tabard", g.name)

    async def tabard_vendor(self, s: "WorldSession", guid: int):
        await s.send(Opcode.MSG_TABARDVENDOR_ACTIVATE, struct.pack("<Q", guid))

    # ------------------------------------------------------------------ chartes
    async def send_petition_list(self, s: "WorldSession", guid: int):
        if self.npc(s, guid, UNIT_NPC_FLAG_PETITIONER) is None:
            return
        await s.send(Opcode.SMSG_PETITION_SHOWLIST, struct.pack("<QBIIIIII", guid, 1, 1, GUILD_CHARTER, CHARTER_DISPLAY_ID,
                                                                 GUILD_CHARTER_COST, 1, self.signatures_needed()))

    async def handle_petition_showlist(self, s: "WorldSession", p: PacketReader):
        await self.send_petition_list(s, p.uint64())

    async def handle_petition_buy(self, s: "WorldSession", p: PacketReader):
        from .chat import read_cstring
        from .gossip import BUY_ERR_NOT_ENOUGH_MONEY
        guid = p.uint64()
        p.uint32()
        p.uint64()
        name = read_cstring(p).strip()
        npc = self.npc(s, guid, UNIT_NPC_FLAG_PETITIONER)
        if npc is None or self.guild_of_guid(s.player.guid):
            return
        if self.by_name(name):
            return await self.result(s, GUILD_CREATE_S, name, ERR_GUILD_NAME_EXISTS_S)
        if not (2 <= len(name) <= 24) or not all(ch.isalpha() or ch == " " for ch in name):
            return await self.result(s, GUILD_CREATE_S, name, ERR_GUILD_NAME_INVALID)
        inv = s.inventory
        await self.server.items.load_templates([GUILD_CHARTER])
        if GUILD_CHARTER not in self.server.items.templates:
            return
        if inv.money < GUILD_CHARTER_COST:
            return await s.send(Opcode.SMSG_BUY_FAILED, struct.pack("<QIB", guid, GUILD_CHARTER, BUY_ERR_NOT_ENOUGH_MONEY))
        if not inv.can_store(GUILD_CHARTER, 1):
            from .equipment import EQUIP_ERR_INVENTORY_FULL, send_error
            return await send_error(s, EQUIP_ERR_INVENTORY_FULL)
        await inv.modify_money(-GUILD_CHARTER_COST)
        it = await inv.add(GUILD_CHARTER, 1)
        await inv.push_result(it, 1)
        await self.mark_charter(s, it)
        old = await self.db.query("SELECT petitionguid FROM petition WHERE ownerguid = ?", (s.player.guid,))
        for r in old:                                         # une seule charte en cours par personnage
            await self.db.execute("DELETE FROM petition_sign WHERE petitionguid = ?", (r["petitionguid"],))
        await self.db.execute("DELETE FROM petition WHERE ownerguid = ?", (s.player.guid,))
        await self.db.execute("INSERT OR REPLACE INTO petition VALUES (?, ?, ?)", (it.low, s.player.guid, name))
        log.info("%s achete une charte pour <%s>", s.player.name, name)

    async def mark_charter(self, s: "WorldSession", it):
        """ITEM_FIELD_ENCHANTMENT d'une charte = son numero : le client s'en sert pour demander son contenu."""
        it.values.set_uint32(F.ITEM_FIELD_ENCHANTMENT, it.low)
        from .update import values_update_packet
        await s.send(Opcode.SMSG_UPDATE_OBJECT, values_update_packet(it.guid, it.values, [F.ITEM_FIELD_ENCHANTMENT]))

    async def petition(self, petition_guid: int):
        low = petition_guid & 0xFFFFFFFF
        rows = await self.db.query("SELECT * FROM petition WHERE petitionguid = ?", (low,))
        if not rows:
            return low, None, []
        signs = [r["playerguid"] for r in await self.db.query(
            "SELECT playerguid FROM petition_sign WHERE petitionguid = ?", (low,))]
        return low, rows[0], signs

    async def send_signatures(self, to: "WorldSession", petition_guid: int):
        low, pet, signs = await self.petition(petition_guid)
        if pet is None:
            return
        data = struct.pack("<QQIB", petition_guid, pet["ownerguid"], low, len(signs))
        data += b"".join(struct.pack("<QI", g, 0) for g in signs)
        await to.send(Opcode.SMSG_PETITION_SHOW_SIGNATURES, data)

    async def handle_show_signatures(self, s: "WorldSession", p: PacketReader):
        await self.send_signatures(s, p.uint64())

    async def handle_petition_query(self, s: "WorldSession", p: PacketReader):
        p.uint32()
        petition_guid = p.uint64()
        low, pet, _signs = await self.petition(petition_guid)
        if pet is None:
            return
        need = self.signatures_needed()
        w = PacketWriter().uint32(low).uint64(pet["ownerguid"]).cstring(pet["name"]).uint8(0)
        w.uint32(1).uint32(need).uint32(max(need, 9)).uint32(0).uint32(0).uint32(0).uint32(0).uint32(0)
        w.uint16(0).uint32(0).uint32(0).uint32(0).uint32(0)
        await s.send(Opcode.SMSG_PETITION_QUERY_RESPONSE, w.data())

    async def handle_offer_petition(self, s: "WorldSession", p: PacketReader):
        from .groups import team
        petition_guid, target_guid = p.uint64(), p.uint64()
        target = self.server.world.sessions.get(target_guid)
        if target is None or target.player is None:
            return
        if team(target.player.race) != team(s.player.race):
            return await self.result(s, GUILD_CREATE_S, "", ERR_GUILD_NOT_ALLIED)
        if self.guild_of_guid(target_guid):
            return await self.result(s, GUILD_INVITE_S, target.player.name, ERR_ALREADY_IN_GUILD_S)
        await self.send_signatures(target, petition_guid)

    async def handle_petition_sign(self, s: "WorldSession", p: PacketReader):
        petition_guid = p.uint64()
        low, pet, signs = await self.petition(petition_guid)
        if pet is None or pet["ownerguid"] == s.player.guid:
            return
        if self.guild_of_guid(s.player.guid):
            return await self.result(s, GUILD_INVITE_S, s.player.name, ERR_ALREADY_IN_GUILD_S)
        owner = self.server.world.sessions.get(pet["ownerguid"])
        result = PETITION_SIGN_OK
        same_account = await self.db.query("SELECT 1 FROM petition_sign WHERE petitionguid = ? AND player_account = ?",
                                           (low, s.account_id))
        if s.player.guid in signs or same_account:
            result = PETITION_SIGN_ALREADY_SIGNED
        elif len(signs) >= 9:
            return
        else:
            await self.db.execute("INSERT INTO petition_sign VALUES (?, ?, ?)", (low, s.player.guid, s.account_id))
            log.info("%s signe la charte de <%s>", s.player.name, pet["name"])
        data = struct.pack("<QQI", petition_guid, s.player.guid, result)
        await s.send(Opcode.SMSG_PETITION_SIGN_RESULTS, data)
        if owner is not None and owner.player is not None:
            await owner.send(Opcode.SMSG_PETITION_SIGN_RESULTS, data)

    async def handle_petition_decline(self, s: "WorldSession", p: PacketReader):
        _low, pet, _ = await self.petition(p.uint64())
        owner = self.server.world.sessions.get(pet["ownerguid"]) if pet else None
        if owner is not None and owner.player is not None:
            await owner.send(Opcode.MSG_PETITION_DECLINE, struct.pack("<Q", s.player.guid))

    async def handle_turn_in(self, s: "WorldSession", p: PacketReader):
        petition_guid = p.uint64()
        low, pet, signs = await self.petition(petition_guid)
        if pet is None:
            return
        reply = lambda code: s.send(Opcode.SMSG_TURN_IN_PETITION_RESULTS, struct.pack("<I", code))   # noqa: E731
        if self.guild_of_guid(s.player.guid):
            return await reply(PETITION_TURN_ALREADY_IN_GUILD)
        if pet["ownerguid"] != s.player.guid:
            return
        if len(signs) < self.signatures_needed():
            return await reply(PETITION_TURN_NEED_MORE_SIGNATURES)
        if self.by_name(pet["name"]):
            return await self.result(s, GUILD_CREATE_S, pet["name"], ERR_GUILD_NAME_EXISTS_S)
        it = s.inventory.by_guid(petition_guid)
        if it is None:
            return
        await s.inventory.remove(it)
        g = await self.create(s, pet["name"])
        await self.result(s, GUILD_CREATE_S, pet["name"], 0)
        for guid in signs:                                     # les signataires deviennent membres
            if self.guild_of_guid(guid):
                continue
            await self.add_member(g, guid, g.lowest_rank())
            o = self.server.world.sessions.get(guid)
            if o is not None and o.player is not None:
                await self.result(o, GUILD_FOUNDER_S, pet["name"], 0)
        await self.db.execute("DELETE FROM petition WHERE petitionguid = ?", (low,))
        await self.db.execute("DELETE FROM petition_sign WHERE petitionguid = ?", (low,))
        await reply(PETITION_TURN_OK)
        for m in self.online(g):
            await self.send_query(m, g)

"""
Les groupes (etape 19).

INVITER, ACCEPTER
  /inviter Bob     -> CMSG_GROUP_INVITE (nom)
                   <- SMSG_GROUP_INVITE (nom de l'inviteur) chez Bob : la fenetre « X vous invite a rejoindre son groupe »
                   <- SMSG_PARTY_COMMAND_RESULT (operation, nom, resultat) chez l'inviteur : « Vous avez invite Bob »
  Bob accepte      -> CMSG_GROUP_ACCEPT : le groupe est vraiment cree a ce moment-la (comme dans CMaNGOS,
                      un groupe « en attente » n'existe que tant qu'une invitation court)
  Bob refuse       -> CMSG_GROUP_DECLINE ; l'inviteur recoit SMSG_GROUP_DECLINE (« Bob refuse votre invitation »)

LA LISTE DU GROUPE : SMSG_GROUP_LIST, envoyee a chaque membre a chaque changement
  type (0 groupe, 1 raid), mes drapeaux, nombre d'AUTRES membres, puis pour chacun : nom, guid, en ligne, drapeaux ;
  puis le guid du chef, et s'il y a des membres : methode de butin, maitre du butin, seuil de qualite, 0.
  Une liste vide (3 x uint64 a 0) fait disparaitre les cadres de groupe.

LES CADRES DE GROUPE : SMSG_PARTY_MEMBER_STATS
  Quand un membre est loin (on ne le « voit » pas), le client ne recoit pas ses champs de valeurs : le serveur
  envoie alors un resume (masque + vie, mana, niveau, zone, position sur la carte, buffs...).
  Ici : un tour par seconde, on n'envoie que ce qui a change, et seulement aux membres qui ne le voient pas.
  CMSG_REQUEST_PARTY_MEMBER_STATS (guid) -> SMSG_PARTY_MEMBER_STATS_FULL : tout d'un coup.

PARTIR, EXCLURE, CHEF
  /quitter -> CMSG_GROUP_DISBAND ; /exclure -> CMSG_GROUP_UNINVITE(_GUID) ; promouvoir -> CMSG_GROUP_SET_LEADER.
  Un groupe de 2 qui perd un membre est dissous : SMSG_GROUP_DESTROYED + liste vide pour tout le monde.

EXPERIENCE ET QUETES (Group::RewardGroupAtKill)
  Membres vivants a moins de 74 metres : xp = gain du membre non gris de plus haut niveau
  x taux de groupe (1 ; 1 ; 1,166 ; 1,3 ; 1,4 selon le nombre) x niveau du membre / somme des niveaux.
  Chaque membre proche compte la creature pour ses quetes.

BUTIN
  Les membres proches ont droit au corps ; ce que chacun voit depend de la methode de butin (group_loot.py :
  chacun pour soi, chacun son tour, maitre du butin, butin de groupe, besoin avant cupidite).
  L'argent est partage entre les membres proches (SMSG_LOOT_MONEY_NOTIFY : « Votre part du butin est de... »).

Simplification : les groupes sont en memoire. Ils survivent a une deconnexion (on revient dans son groupe),
mais pas a un redemarrage du serveur.
"""
from __future__ import annotations

import logging
import struct
from typing import TYPE_CHECKING

from ..shared.bytebuf import PacketReader
from . import update_fields as F
from .opcodes import Opcode
from .update import pack_guid

if TYPE_CHECKING:
    from .session import WorldSession

log = logging.getLogger("world")

MAX_GROUP_SIZE = 5
MAX_RAID_SIZE, MAX_RAID_SUBGROUPS, TARGET_ICON_COUNT = 40, 8, 8
GROUP_FLAG_RAID, MEMBER_FLAG_ASSISTANT = 1, 0x80
CHAT_MSG_RAID, CHAT_MSG_RAID_LEADER, CHAT_MSG_RAID_WARNING = 0x02, 0x57, 0x58
REWARD_DISTANCE = 74.0
PARTY_OP_INVITE, PARTY_OP_LEAVE = 0, 2
ERR_PARTY_RESULT_OK, ERR_BAD_PLAYER_NAME_S, ERR_TARGET_NOT_IN_GROUP_S, ERR_GROUP_FULL = 0, 1, 2, 3
ERR_ALREADY_IN_GROUP_S, ERR_NOT_IN_GROUP, ERR_NOT_LEADER, ERR_PLAYER_WRONG_FACTION = 4, 5, 6, 7
FREE_FOR_ALL, ROUND_ROBIN = 0, 1
MEMBER_STATUS_OFFLINE, MEMBER_STATUS_ONLINE, MEMBER_STATUS_DEAD = 0, 1, 4
ALLIANCE_RACES = (1, 3, 4, 7)
# SMSG_PARTY_MEMBER_STATS : les morceaux du masque (GroupUpdateFlags), dans l'ordre
U_STATUS, U_CUR_HP, U_MAX_HP, U_POWER_TYPE, U_CUR_POWER, U_MAX_POWER = 0x1, 0x2, 0x4, 0x8, 0x10, 0x20
U_LEVEL, U_ZONE, U_POSITION, U_AURAS, U_AURAS_NEGATIVE = 0x40, 0x80, 0x100, 0x200, 0x400
U_FULL = 0x7FF                                      # tout sauf le familier
STATS_INTERVAL = 1.0
POWER_FIELDS = [F.UNIT_FIELD_POWER1 + i for i in range(5)]
MAX_POWER_FIELDS = [F.UNIT_FIELD_MAXPOWER1 + i for i in range(5)]


def team(race: int) -> int:
    return 469 if race in ALLIANCE_RACES else 67


def xp_group_rate(count: int) -> float:
    """MaNGOS::XP::xp_in_group_rate : le bonus d'experience d'un groupe nombreux."""
    return {0: 1.0, 1: 1.0, 2: 1.0, 3: 1.166, 4: 1.3}.get(count, 1.4)


class Group:
    def __init__(self, leader: "WorldSession"):
        self.leader = leader.player.guid
        self.members: list[tuple[int, str]] = []      # (guid, nom), le chef en premier
        self.invites: set[int] = set()
        self.created = False
        self.loot_method, self.looter, self.threshold = 3, 0, 2      # par defaut : butin de groupe, seuil vert
        self.next_looter = 0                           # pour « chacun son tour »
        self.leader_name = leader.player.name
        # Raid (etape 24)
        self.raid = False
        self.subgroup: dict[int, int] = {}             # membre -> sous-groupe 0-7
        self.assistants: set[int] = set()
        self.icons = [0] * TARGET_ICON_COUNT            # marqueurs de cible : etoile, cercle, losange...
        self.instances: dict[int, int] = {}            # carte -> instance du groupe (etape 28)

    def max_size(self) -> int:
        return MAX_RAID_SIZE if self.raid else MAX_GROUP_SIZE

    def free_subgroup(self) -> int:
        for sg in range(MAX_RAID_SUBGROUPS if self.raid else 1):
            if sum(1 for v in self.subgroup.values() if v == sg) < MAX_GROUP_SIZE:
                return sg
        return 0

    def flags_of(self, guid: int) -> int:
        return self.subgroup.get(guid, 0) | (MEMBER_FLAG_ASSISTANT if guid in self.assistants else 0)

    def is_leader_or_assistant(self, guid: int) -> bool:
        return guid == self.leader or guid in self.assistants

    def guids(self) -> list[int]:
        return [g for g, _ in self.members]

    def name_of(self, guid: int) -> str:
        return next((n for g, n in self.members if g == guid), "")

    def is_full(self) -> bool:
        return len(self.members) + (0 if self.created else 1) >= self.max_size()


class GroupManager:
    def __init__(self, server):
        self.server = server
        self.by_member: dict[int, Group] = {}
        self.invited: dict[int, Group] = {}            # invite -> groupe qui l'a invite
        self.pending: dict[int, Group] = {}            # chef d'un groupe pas encore cree -> groupe
        self.last_stats: dict[int, dict] = {}          # guid -> dernier resume envoye
        self.next_stats = 0.0

    # ------------------------------------------------------------------ outils
    def session(self, guid: int) -> "WorldSession | None":
        return self.server.world.sessions.get(guid)

    def group_of(self, s: "WorldSession") -> Group | None:
        return self.by_member.get(s.player.guid)

    def online_members(self, g: Group) -> list["WorldSession"]:
        return [x for x in (self.session(guid) for guid in g.guids()) if x is not None and x.player is not None]

    async def result(self, s: "WorldSession", op: int, name: str, res: int):
        await s.send(Opcode.SMSG_PARTY_COMMAND_RESULT,
                     struct.pack("<I", op) + name.encode() + b"\0" + struct.pack("<I", res))

    async def broadcast(self, g: Group, opcode: int, data: bytes, skip: int = 0):
        for m in self.online_members(g):
            if m.player.guid != skip:
                await m.send(opcode, data)

    # ------------------------------------------------------------------ la liste
    async def send_list(self, g: Group):
        for m in self.online_members(g):
            me = m.player.guid
            others = [(guid, name) for guid, name in g.members if guid != me]
            data = struct.pack("<BBI", GROUP_FLAG_RAID if g.raid else 0, g.flags_of(me), len(others))
            for guid, name in others:
                o = self.session(guid)
                status = MEMBER_STATUS_OFFLINE if o is None or o.player is None else MEMBER_STATUS_ONLINE
                data += name.encode() + b"\0" + struct.pack("<QBB", guid, status, g.flags_of(guid))
            data += struct.pack("<Q", g.leader)
            if others:
                looter = g.looter if g.loot_method == 2 else 0
                data += struct.pack("<BQBB", g.loot_method, looter, g.threshold, 0)
            await m.send(Opcode.SMSG_GROUP_LIST, data)

    async def send_empty_list(self, s: "WorldSession"):
        await s.send(Opcode.SMSG_GROUP_LIST, bytes(24))

    # ------------------------------------------------------------------ inviter
    async def handle_invite(self, s: "WorldSession", p: PacketReader):
        from .chat import read_cstring
        name = read_cstring(p)
        target = self.server.world.find_by_name(name)
        if target is None or target is s or target.player is None:
            return await self.result(s, PARTY_OP_INVITE, name, ERR_BAD_PLAYER_NAME_S)
        if team(target.player.race) != team(s.player.race):
            return await self.result(s, PARTY_OP_INVITE, name, ERR_PLAYER_WRONG_FACTION)
        if target.player.guid in self.invited or target.player.guid in self.by_member:
            return await self.result(s, PARTY_OP_INVITE, name, ERR_ALREADY_IN_GROUP_S)
        g = self.group_of(s) or self.pending.get(s.player.guid)
        if g is not None:
            if g.leader != s.player.guid:
                return await self.result(s, PARTY_OP_INVITE, "", ERR_NOT_LEADER)
            if g.is_full():
                return await self.result(s, PARTY_OP_INVITE, "", ERR_GROUP_FULL)
        else:
            g = Group(s)                               # pas encore cree : il le sera a la premiere acceptation
            self.pending[s.player.guid] = g
        g.invites.add(target.player.guid)
        self.invited[target.player.guid] = g
        await target.send(Opcode.SMSG_GROUP_INVITE, s.player.name.encode() + b"\0")
        await self.result(s, PARTY_OP_INVITE, target.player.name, ERR_PARTY_RESULT_OK)
        log.info("%s invite %s dans son groupe", s.player.name, target.player.name)

    def drop_invite(self, guid: int):
        g = self.invited.pop(guid, None)
        if g is None:
            return None
        g.invites.discard(guid)
        if not g.created and not g.invites:
            self.pending.pop(g.leader, None)           # plus personne d'invite : le groupe en attente disparait
        return g

    async def handle_accept(self, s: "WorldSession", p: PacketReader):
        me = s.player.guid
        g = self.drop_invite(me)
        if g is None or me in self.by_member:
            return
        if len(g.members) >= g.max_size():
            return await self.result(s, PARTY_OP_INVITE, "", ERR_GROUP_FULL)
        if not g.created:
            if g.leader in self.by_member:             # le chef est entre dans un autre groupe entre-temps
                return
            g.created = True
            g.members.append((g.leader, g.leader_name))
            g.subgroup[g.leader] = 0
            self.by_member[g.leader] = g
            self.pending.pop(g.leader, None)
            log.info("Groupe cree par %s", g.leader_name)
        g.subgroup[me] = g.free_subgroup()               # en raid : le premier sous-groupe qui a de la place
        g.members.append((me, s.player.name))
        self.by_member[me] = g
        log.info("%s rejoint le groupe de %s (%d membres)", s.player.name, g.name_of(g.leader), len(g.members))
        await self.send_list(g)
        await self.exchange_stats(g, s)

    async def handle_decline(self, s: "WorldSession", p: PacketReader):
        g = self.drop_invite(s.player.guid)
        if g is None:
            return
        leader = self.session(g.leader)
        if leader is not None and leader.player is not None:
            await leader.send(Opcode.SMSG_GROUP_DECLINE, s.player.name.encode() + b"\0")
        log.info("%s refuse l'invitation de %s", s.player.name, g.leader_name)

    # ------------------------------------------------------------------ exclure, quitter
    async def handle_uninvite(self, s: "WorldSession", p: PacketReader):
        from .chat import read_cstring
        name = read_cstring(p)
        def invited(gid: int) -> bool:
            o = self.session(gid)
            return o is not None and o.player is not None and o.player.name.lower() == name.lower()
        await self.uninvite(s, lambda g: next((guid for guid, n in g.members if n.lower() == name.lower()), 0),
                            name, invited)

    async def handle_uninvite_guid(self, s: "WorldSession", p: PacketReader):
        guid = p.uint64()
        await self.uninvite(s, lambda g: guid if guid in g.guids() else 0, "", lambda gid: gid == guid)

    async def uninvite(self, s: "WorldSession", find_member, name: str, is_invited):
        g = self.group_of(s) or self.pending.get(s.player.guid)
        if g is None:
            return await self.result(s, PARTY_OP_LEAVE, "", ERR_NOT_IN_GROUP)
        if g.leader != s.player.guid:
            return await self.result(s, PARTY_OP_LEAVE, "", ERR_NOT_LEADER)
        guid = find_member(g)
        if guid == s.player.guid:
            return
        if guid:
            return await self.remove(g, guid, kicked=True)
        invited = next((gid for gid in list(g.invites) if is_invited(gid)), 0)
        if invited:
            self.drop_invite(invited)
            return
        await self.result(s, PARTY_OP_LEAVE, name, ERR_TARGET_NOT_IN_GROUP_S)

    async def handle_disband(self, s: "WorldSession", p: PacketReader):
        g = self.group_of(s)
        if g is not None:
            await self.result(s, PARTY_OP_LEAVE, s.player.name, ERR_PARTY_RESULT_OK)
            await self.remove(g, s.player.guid, kicked=False)
            return
        pending = self.pending.pop(s.player.guid, None)
        if pending is not None:                         # on annule un groupe en attente
            for gid in list(pending.invites):
                self.invited.pop(gid, None)
            await self.result(s, PARTY_OP_LEAVE, s.player.name, ERR_PARTY_RESULT_OK)

    async def remove(self, g: Group, guid: int, kicked: bool):
        """Group::RemoveMember : a 2, le groupe est dissous ; sinon on retire le membre (et on change de chef)."""
        if len(g.members) <= 2:
            return await self.disband(g)
        name = g.name_of(guid)
        g.members = [(x, n) for x, n in g.members if x != guid]
        g.subgroup.pop(guid, None)
        g.assistants.discard(guid)
        self.by_member.pop(guid, None)
        self.last_stats.pop(guid, None)
        gone = self.session(guid)
        if gone is not None and gone.player is not None:
            if kicked:
                await gone.send(Opcode.SMSG_GROUP_UNINVITE, b"")
            await self.send_empty_list(gone)
        log.info("%s %s le groupe", name, "est exclu(e) du" if kicked else "quitte")
        if g.leader == guid:
            await self.choose_leader(g)
        await self.send_list(g)

    async def disband(self, g: Group):
        for m in self.online_members(g):
            await m.send(Opcode.SMSG_GROUP_DESTROYED, b"")
            await self.send_empty_list(m)
        for guid in g.guids():
            self.by_member.pop(guid, None)
            self.last_stats.pop(guid, None)
        for gid in list(g.invites):
            self.invited.pop(gid, None)
        g.members, g.invites = [], set()
        log.info("Le groupe de %s est dissous", g.leader_name)

    # ------------------------------------------------------------------ chef, butin
    async def choose_leader(self, g: Group):
        """Le premier membre en ligne devient chef (Group::_chooseLeader)."""
        online = [m.player.guid for m in self.online_members(g)]
        new = online[0] if online else g.guids()[0]
        await self.set_leader(g, new)

    async def set_leader(self, g: Group, guid: int):
        g.leader, g.leader_name = guid, g.name_of(guid)
        await self.broadcast(g, Opcode.SMSG_GROUP_SET_LEADER, g.leader_name.encode() + b"\0")
        log.info("%s devient chef du groupe", g.leader_name)

    async def handle_set_leader(self, s: "WorldSession", p: PacketReader):
        guid = p.uint64()
        g = self.group_of(s)
        target = self.session(guid)
        if g is None or g.leader != s.player.guid or guid not in g.guids() or target is None:
            return
        await self.set_leader(g, guid)
        await self.send_list(g)

    async def handle_loot_method(self, s: "WorldSession", p: PacketReader):
        method, looter, threshold = p.uint32(), p.uint64(), p.uint32()
        g = self.group_of(s)
        if g is None or g.leader != s.player.guid or method > 4:
            return
        g.loot_method, g.looter, g.threshold = method, looter, threshold
        await self.send_list(g)
        log.info("Groupe de %s : methode de butin %d, seuil %d", g.leader_name, method, threshold)

    # ------------------------------------------------------------------ connexion / deconnexion
    async def on_login(self, s: "WorldSession"):
        g = self.group_of(s)
        if g is None:
            return
        g.members = [(x, s.player.name if x == s.player.guid else n) for x, n in g.members]
        await self.send_list(g)
        await self.exchange_stats(g, s)

    async def on_logout(self, s: "WorldSession"):
        """Appele APRES le retrait du monde : les autres nous voient hors ligne, on reste dans le groupe."""
        me = s.player.guid
        self.drop_invite(me)
        pending = self.pending.pop(me, None)
        if pending is not None:
            for gid in list(pending.invites):
                self.invited.pop(gid, None)
        g = self.by_member.get(me)
        self.last_stats.pop(me, None)
        if g is None:
            return
        others = [m for m in self.online_members(g) if m is not s]
        if not others:
            return
        data = pack_guid(me) + struct.pack("<IB", U_STATUS, MEMBER_STATUS_OFFLINE)
        for m in others:
            await m.send(Opcode.SMSG_PARTY_MEMBER_STATS, data)
        await self.send_list(g)                         # appele apres le retrait du monde : on y est « hors ligne »

    # ------------------------------------------------------------------ cadres de groupe
    def snapshot(self, s: "WorldSession") -> dict:
        v, pl = s.player.values, s.player
        ptype = (v.get(F.UNIT_FIELD_BYTES_0) >> 24) & 0xFF
        auras = [v.get(F.UNIT_FIELD_AURA + i) for i in range(48)]
        return {U_STATUS: MEMBER_STATUS_ONLINE | (MEMBER_STATUS_DEAD if s.dead else 0),
                U_CUR_HP: v.get(F.UNIT_FIELD_HEALTH), U_MAX_HP: v.get(F.UNIT_FIELD_MAXHEALTH),
                U_POWER_TYPE: ptype, U_CUR_POWER: v.get(POWER_FIELDS[ptype]),
                U_MAX_POWER: v.get(MAX_POWER_FIELDS[ptype]), U_LEVEL: pl.level, U_ZONE: pl.zone,
                U_POSITION: (int(pl.x), int(pl.y)), U_AURAS: tuple(auras[:32]), U_AURAS_NEGATIVE: tuple(auras[32:])}

    @staticmethod
    def stats_packet(guid: int, snap: dict, mask: int) -> bytes:
        data = pack_guid(guid) + struct.pack("<I", mask)
        for flag, fmt in ((U_STATUS, "<B"), (U_CUR_HP, "<H"), (U_MAX_HP, "<H"), (U_POWER_TYPE, "<B"),
                          (U_CUR_POWER, "<H"), (U_MAX_POWER, "<H"), (U_LEVEL, "<H"), (U_ZONE, "<H")):
            if mask & flag:
                data += struct.pack(fmt, min(snap[flag], 0xFFFF))
        if mask & U_POSITION:
            x, y = snap[U_POSITION]
            data += struct.pack("<hh", max(-32768, min(32767, x)), max(-32768, min(32767, y)))
        if mask & U_AURAS:
            bits = sum(1 << i for i, a in enumerate(snap[U_AURAS]) if a)
            data += struct.pack("<I", bits) + b"".join(struct.pack("<H", a & 0xFFFF) for a in snap[U_AURAS] if a)
        if mask & U_AURAS_NEGATIVE:
            bits = sum(1 << i for i, a in enumerate(snap[U_AURAS_NEGATIVE]) if a)
            data += struct.pack("<H", bits) + b"".join(struct.pack("<H", a & 0xFFFF)
                                                       for a in snap[U_AURAS_NEGATIVE] if a)
        return data

    async def exchange_stats(self, g: Group, s: "WorldSession"):
        """Un nouveau venu (ou qui revient) : il recoit l'etat complet des autres, et eux le sien."""
        for m in self.online_members(g):
            if m is s:
                continue
            await s.send(Opcode.SMSG_PARTY_MEMBER_STATS_FULL, self.stats_packet(m.player.guid, self.snapshot(m), U_FULL))
            await m.send(Opcode.SMSG_PARTY_MEMBER_STATS_FULL, self.stats_packet(s.player.guid, self.snapshot(s), U_FULL))

    async def handle_request_stats(self, s: "WorldSession", p: PacketReader):
        guid = p.uint64()
        o = self.session(guid)
        if o is None or o.player is None or o.player.values is None:
            data = pack_guid(guid) + struct.pack("<IB", U_STATUS, MEMBER_STATUS_OFFLINE)
        else:
            data = self.stats_packet(guid, self.snapshot(o), U_FULL)
        await s.send(Opcode.SMSG_PARTY_MEMBER_STATS_FULL, data)

    async def tick(self, now: float):
        """Une fois par seconde : ce qui a change chez chaque membre, pour ceux qui ne le voient pas."""
        if now < self.next_stats:
            return
        self.next_stats = now + STATS_INTERVAL
        for guid, g in list(self.by_member.items()):
            s = self.session(guid)
            if s is None or s.player is None or s.player.values is None:
                continue
            snap = self.snapshot(s)
            old = self.last_stats.get(guid, {})
            mask = sum(flag for flag, val in snap.items() if old.get(flag) != val)
            self.last_stats[guid] = snap
            if not mask:
                continue
            if mask & U_POWER_TYPE:
                mask |= U_CUR_POWER | U_MAX_POWER
            data = self.stats_packet(guid, snap, mask)
            for m in self.online_members(g):
                if m is not s and guid not in m.visible:
                    await m.send(Opcode.SMSG_PARTY_MEMBER_STATS, data)

    # ------------------------------------------------------------------ discussion de groupe
    async def party_chat(self, s: "WorldSession", lang: int, text: str):
        from .chat import CHAT_MSG_PARTY, chat_packet
        g = self.group_of(s)
        if g is None:
            return await self.result(s, PARTY_OP_INVITE, "", ERR_NOT_IN_GROUP)
        data = chat_packet(CHAT_MSG_PARTY, lang, s.player.guid, text)
        mine = g.subgroup.get(s.player.guid, 0)
        for m in self.online_members(g):                # en raid, /g ne parle qu'a son sous-groupe
            if not g.raid or g.subgroup.get(m.player.guid, 0) == mine:
                await m.send(Opcode.SMSG_MESSAGECHAT, data)

    # ------------------------------------------------------------------ recompenses
    def members_near(self, s: "WorldSession", c) -> list["WorldSession"]:
        """Le tueur et les membres de son groupe sur la meme carte, a moins de 74 metres de la creature."""
        g = self.group_of(s)
        if g is None:
            return [s]
        out = []
        for m in self.online_members(g):
            pl = m.player
            if (pl.map, pl.instance) == (s.player.map, s.player.instance) and (pl.x - c.x) ** 2 + (pl.y - c.y) ** 2 + (pl.z - c.z) ** 2 <= REWARD_DISTANCE ** 2:
                out.append(m)
        return out or [s]

    def loot_owners(self, s: "WorldSession", near: list["WorldSession"]) -> tuple[int, set[int]]:
        """(proprietaire du corps, ceux qui ont le droit de le piller)."""
        g = self.group_of(s)
        if g is None:
            return s.player.guid, {s.player.guid}
        return s.player.guid, {m.player.guid for m in near}     # qui voit quoi : group_loot.slot_type

    # ------------------------------------------------------------------ raids (etape 24)
    def in_raid(self, s: "WorldSession") -> bool:
        g = self.group_of(s)
        return g is not None and g.raid

    async def handle_raid_convert(self, s: "WorldSession", p: PacketReader):
        """CMSG_GROUP_RAID_CONVERT : « Convertir en raid » (chef seulement, au moins 2 membres)."""
        g = self.group_of(s)
        if g is None or g.leader != s.player.guid or g.raid or len(g.members) < 2:
            return
        await self.result(s, PARTY_OP_INVITE, "", ERR_PARTY_RESULT_OK)
        g.raid = True
        for guid in g.guids():                           # tout le monde dans le sous-groupe 1 pour commencer
            g.subgroup[guid] = 0
        await self.send_list(g)
        log.info("Le groupe de %s devient un raid", g.leader_name)

    async def move_to_subgroup(self, g: Group, guid: int, sg: int):
        g.subgroup[guid] = sg
        await self.send_list(g)

    async def handle_change_subgroup(self, s: "WorldSession", p: PacketReader):
        """CMSG_GROUP_CHANGE_SUB_GROUP (nom, sous-groupe) : glisser-deposer dans la fenetre de raid."""
        from .chat import read_cstring
        name, sg = read_cstring(p), p.uint8()
        g = self.group_of(s)
        if g is None or not g.raid or sg >= MAX_RAID_SUBGROUPS or not g.is_leader_or_assistant(s.player.guid):
            return
        guid = next((x for x, n in g.members if n.lower() == name.lower()), 0)
        if not guid or sum(1 for v in g.subgroup.values() if v == sg) >= MAX_GROUP_SIZE:
            return
        await self.move_to_subgroup(g, guid, sg)

    async def handle_swap_subgroup(self, s: "WorldSession", p: PacketReader):
        """CMSG_GROUP_SWAP_SUB_GROUP (nom1, nom2) : deux joueurs echangent leur sous-groupe."""
        from .chat import read_cstring
        n1, n2 = read_cstring(p), read_cstring(p)
        g = self.group_of(s)
        if g is None or not g.raid or not g.is_leader_or_assistant(s.player.guid):
            return
        g1 = next((x for x, n in g.members if n.lower() == n1.lower()), 0)
        g2 = next((x for x, n in g.members if n.lower() == n2.lower()), 0)
        if not g1 or not g2 or g.subgroup[g1] == g.subgroup[g2]:
            return
        g.subgroup[g1], g.subgroup[g2] = g.subgroup[g2], g.subgroup[g1]
        await self.send_list(g)

    async def handle_assistant(self, s: "WorldSession", p: PacketReader):
        """CMSG_GROUP_ASSISTANT_LEADER (guid, 0/1) : nommer ou retirer un assistant."""
        guid, flag = p.uint64(), p.uint8()
        g = self.group_of(s)
        if g is None or g.leader != s.player.guid or guid not in g.guids():
            return
        if flag:
            g.assistants.add(guid)
        else:
            g.assistants.discard(guid)
        await self.send_list(g)

    async def handle_ready_check(self, s: "WorldSession", p: PacketReader):
        """MSG_RAID_READY_CHECK : vide = l'appel du chef ; avec un octet = la reponse d'un membre (1 pret)."""
        g = self.group_of(s)
        if g is None:
            return
        if not p.remaining():
            if g.is_leader_or_assistant(s.player.guid):
                await self.broadcast(g, Opcode.MSG_RAID_READY_CHECK, b"")
                log.info("%s lance l'appel", s.player.name)
            return
        state = p.uint8()
        leader = self.session(g.leader)
        if leader is not None and leader.player is not None:
            await leader.send(Opcode.MSG_RAID_READY_CHECK, struct.pack("<QB", s.player.guid, state))

    async def handle_target_icon(self, s: "WorldSession", p: PacketReader):
        """MSG_RAID_TARGET_UPDATE : 0xFF = la liste ; sinon (icone, guid) pose un marqueur (chef et assistants)."""
        g = self.group_of(s)
        if g is None:
            return
        icon = p.uint8()
        if icon == 0xFF:
            data = struct.pack("<B", 1) + b"".join(struct.pack("<BQ", i, guid) for i, guid in enumerate(g.icons) if guid)
            await s.send(Opcode.MSG_RAID_TARGET_UPDATE, data)
            return
        if icon >= TARGET_ICON_COUNT or not g.is_leader_or_assistant(s.player.guid):
            return
        target = p.uint64()
        if target:                                       # un meme mob ne porte qu'un marqueur
            for i, guid in enumerate(g.icons):
                if guid == target and i != icon:
                    g.icons[i] = 0
                    await self.broadcast(g, Opcode.MSG_RAID_TARGET_UPDATE, struct.pack("<BBQ", 0, i, 0))
        g.icons[icon] = target
        await self.broadcast(g, Opcode.MSG_RAID_TARGET_UPDATE, struct.pack("<BBQ", 0, icon, target))

    async def raid_chat(self, s: "WorldSession", msg_type: int, lang: int, text: str):
        """/ra (raid) et /rw (avertissement de raid, au centre de l'ecran : chef et assistants)."""
        from .chat import chat_packet
        g = self.group_of(s)
        if g is None or not g.raid:
            return await s.send(Opcode.SMSG_RAID_GROUP_ONLY, struct.pack("<II", 0, 0))
        if msg_type == CHAT_MSG_RAID_WARNING and not g.is_leader_or_assistant(s.player.guid):
            return
        if msg_type == CHAT_MSG_RAID and s.player.guid == g.leader:
            msg_type = CHAT_MSG_RAID_LEADER              # le chef apparait en « Chef de raid »
        await self.broadcast(g, Opcode.SMSG_MESSAGECHAT, chat_packet(msg_type, lang, s.player.guid, text))

    async def handle_minimap_ping(self, s: "WorldSession", p: PacketReader):
        """MSG_MINIMAP_PING : un clic sur la mini-carte, montre aux autres membres."""
        x, y = p.float(), p.float()
        g = self.group_of(s)
        if g is not None:
            await self.broadcast(g, Opcode.MSG_MINIMAP_PING, struct.pack("<Qff", s.player.guid, x, y), skip=s.player.guid)

    async def handle_random_roll(self, s: "WorldSession", p: PacketReader):
        """MSG_RANDOM_ROLL : /roll (ou /des) — tout le groupe voit le resultat."""
        import random
        lo, hi = p.uint32(), p.uint32()
        if lo > hi or hi > 10000:
            return
        data = struct.pack("<IIIQ", lo, hi, random.randint(lo, hi), s.player.guid)
        g = self.group_of(s)
        if g is not None:
            await self.broadcast(g, Opcode.MSG_RANDOM_ROLL, data)
        else:
            await s.send(Opcode.MSG_RANDOM_ROLL, data)

    async def handle_raid_info(self, s: "WorldSession", p: PacketReader):
        """CMSG_REQUEST_RAID_INFO : les instances de raid sauvegardees (pas encore d'instances : liste vide)."""
        await s.send(Opcode.SMSG_RAID_INSTANCE_INFO, struct.pack("<I", 0))

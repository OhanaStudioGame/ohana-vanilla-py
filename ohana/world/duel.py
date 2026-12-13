"""
Les duels (etape 29).

LA DEMANDE
  /duel (ou clic droit sur le portrait > Duel) lance le sort 7266 « Duel » sur un joueur. Son effet 83
  (SPELL_EFFECT_DUEL) fait apparaitre un objet : le drapeau de duel (gameobject 21680, colonne divers de l'effet),
  a mi-chemin entre les deux joueurs. Puis :
    SMSG_DUEL_REQUESTED (guid du drapeau, guid du demandeur)    aux deux joueurs : la fenetre « X vous defie »
    PLAYER_DUEL_ARBITER = guid du drapeau                       chez les deux joueurs (champ public)
  Refus du sort : deja en duel (SPELL_FAILED_TARGET_DUELING) ; pas de duel ici (SPELL_FAILED_NO_DUELING) :
  dans un donjon, ou dans une zone sans le drapeau AREA_FLAG_DUEL (0x40) d'AreaTable.dbc, comme les capitales.

ACCEPTER, REFUSER, ABANDONNER
  CMSG_DUEL_ACCEPTED (drapeau)  -> SMSG_DUEL_COUNTDOWN (3000 ms) aux deux : 3, 2, 1...
  3 secondes plus tard, le duel commence : PLAYER_DUEL_TEAM = 1 (demandeur) et 2 (adversaire). C'est CE champ qui
  rend l'autre attaquable chez le client : meme drapeau, equipe differente = ennemi. Le serveur, lui, verifie
  `can_attack` avant chaque coup et chaque sort hostile sur un joueur.
  CMSG_DUEL_CANCELLED (drapeau) : avant le debut, la demande est annulee (SMSG_DUEL_COMPLETE 0, pas de gagnant) ;
  pendant le duel, c'est /abandon : on a perdu.

LA FIN
  - le coup qui devrait tuer laisse 1 point de vie : le perdant « supplie » (emote 20), l'autre a gagne ;
  - s'eloigner a plus de 50 m du drapeau : SMSG_DUEL_OUTOFBOUNDS, 10 secondes pour revenir a moins de 40 m
    (SMSG_DUEL_INBOUNDS), sinon c'est une fuite ;
  - se deconnecter, changer de carte : fuite ; mourir d'autre chose (un monstre) : duel interrompu.
  Paquets de fin (Player::DuelComplete de CMaNGOS) :
    SMSG_DUEL_COMPLETE (1 si termine, 0 si interrompu)                   aux deux joueurs
    SMSG_DUEL_WINNER (0 gagne / 1 fui, nom du gagnant, nom du perdant)  a tous ceux qui voient le perdant :
                                                                         « X a vaincu Y en duel »
  Puis : le drapeau disparait, les debuffs que chacun a poses sur l'autre sont retires, les points de combo sur
  l'adversaire sont perdus, PLAYER_DUEL_ARBITER et PLAYER_DUEL_TEAM reviennent a 0, on arrete de se taper.
"""
from __future__ import annotations

import logging
import math
import struct
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..shared.bytebuf import PacketReader
from . import update_fields as F
from .opcodes import Opcode

if TYPE_CHECKING:
    from .session import WorldSession

log = logging.getLogger("world")

PLAYER_DUEL_ARBITER = F.UNIT_END + 0x00          # 2 champs : guid du drapeau
PLAYER_DUEL_TEAM = F.UNIT_END + 0x08             # 1 = demandeur, 2 = adversaire, 0 = pas en duel
DUEL_FLAG_ENTRY = 21680
AREA_FLAG_DUEL = 0x40
DUEL_WON, DUEL_FLED, DUEL_INTERRUPTED = 0, 1, 2
COUNTDOWN = 3.0
OUT_OF_BOUNDS, BACK_IN_BOUNDS, FLEE_DELAY = 50.0, 40.0, 10.0
EMOTE_ONESHOT_BEG = 20
SPELL_FAILED_BAD_TARGETS, SPELL_FAILED_TARGETS_DEAD = 0x0A, 0x65
SPELL_FAILED_NO_DUELING, SPELL_FAILED_TARGET_DUELING = 0x47, 0x68


@dataclass
class Duel:
    initiator: "WorldSession"
    opponent: "WorldSession"
    flag: object                                   # le GameObject du drapeau
    start_at: float = 0.0                          # fin du compte a rebours (0 = pas encore accepte)
    started: float = 0.0                           # heure du debut du combat (0 = pas commence)
    out_of_bounds: dict = field(default_factory=dict)   # guid -> heure ou il est sorti de la zone

    def other(self, s: "WorldSession") -> "WorldSession":
        return self.opponent if s is self.initiator else self.initiator


class DuelManager:
    def __init__(self, server):
        self.server = server
        self.duels: list[Duel] = []

    # ------------------------------------------------------------------ qui peut frapper qui
    def can_attack(self, a: "WorldSession", b: "WorldSession") -> bool:
        """L'arbitre unique joueur contre joueur : en duel l'un contre l'autre (apres le compte a rebours),
        ou dans le meme champ de bataille, dans deux equipes differentes (etape 30)."""
        return self.dueling(a, b) or self.server.battlegrounds.can_attack(a, b)

    def dueling(self, a: "WorldSession", b: "WorldSession") -> bool:
        d = a.duel
        return d is not None and d is b.duel and bool(d.started) and a is not b

    def attacked_by_opponent(self, s: "WorldSession") -> bool:
        d = s.duel
        return d is not None and bool(d.started) and d.other(s).attacking == s.player.guid

    # ------------------------------------------------------------------ la demande
    def duel_allowed_here(self, s: "WorldSession") -> bool:
        pl, gd = s.player, self.server.gamedata
        if self.server.instances.is_instanced(pl.map) or gd.map_type(pl.map) == gd.MAP_BATTLEGROUND:
            return False
        flags = gd.area_flags(pl.zone)
        return flags is None or bool(flags & AREA_FLAG_DUEL)

    def check_request(self, s: "WorldSession", target_guid: int):
        """Verifications du sort « Duel » avant de le lancer. -> (cible, erreur)"""
        other = self.server.world.sessions.get(target_guid)
        if other is None or other is s or other.player is None or target_guid not in s.visible:
            return None, SPELL_FAILED_BAD_TARGETS
        if other.dead:
            return None, SPELL_FAILED_TARGETS_DEAD
        if s.duel is not None or other.duel is not None:
            return None, SPELL_FAILED_TARGET_DUELING
        if not self.duel_allowed_here(s) or not self.duel_allowed_here(other):
            return None, SPELL_FAILED_NO_DUELING
        return ("player", other), 0

    async def request(self, s: "WorldSession", other: "WorldSession", flag_entry: int):
        """Effet 83 : le drapeau, puis la demande aux deux joueurs."""
        if s.duel is not None or other.duel is not None:
            return
        gm = self.server.gameobjects
        entry = flag_entry or DUEL_FLAG_ENTRY
        if entry not in gm.templates:
            log.warning("Drapeau de duel %d absent de gameobject_template", entry)
            return
        from .gameobjects import GameObject
        a, b = s.player, other.player
        x, y, o = (a.x + b.x) / 2, (a.y + b.y) / 2, a.o
        flag = GameObject(self.server.instances._go_low(), entry, a.map, x, y, a.z, o,
                          (0.0, 0.0, math.sin(o / 2), math.cos(o / 2)), instance=a.instance)
        flag.values = gm.build_values(flag)
        flag.values.set_uint32(F.GAMEOBJECT_FACTION, a.values.get(F.UNIT_FIELD_FACTIONTEMPLATE))
        flag.values.set_uint32(F.GAMEOBJECT_LEVEL, a.level + 1)
        gm.add(flag)
        d = Duel(s, other, flag)
        self.duels.append(d)
        s.duel = other.duel = d
        for x_s in self.around(s, other):
            await gm.update_visibility(x_s)
        data = struct.pack("<QQ", flag.guid, a.guid)
        for p in (s, other):
            await p.send(Opcode.SMSG_DUEL_REQUESTED, data)
            p.player.values.set_uint64(PLAYER_DUEL_ARBITER, flag.guid)
            await self.server.combat.update_player(p, [PLAYER_DUEL_ARBITER, PLAYER_DUEL_ARBITER + 1],
                                                   [PLAYER_DUEL_ARBITER, PLAYER_DUEL_ARBITER + 1])
        log.info("%s defie %s en duel", a.name, b.name)

    def around(self, *sessions) -> list["WorldSession"]:
        out = {id(x): x for x in sessions}
        for x in sessions:
            for guid in x.visible:
                o = self.server.world.sessions.get(guid)
                if o is not None:
                    out[id(o)] = o
        return list(out.values())

    # ------------------------------------------------------------------ les paquets du client
    async def handle_accepted(self, s: "WorldSession", p: PacketReader):
        p.uint64()
        d = s.duel
        if d is None or s is d.initiator or d.start_at or d.started:
            return
        d.start_at = time.monotonic() + COUNTDOWN
        for x in (d.initiator, d.opponent):
            await x.send(Opcode.SMSG_DUEL_COUNTDOWN, struct.pack("<I", int(COUNTDOWN * 1000)))
        log.info("%s accepte le duel de %s", s.player.name, d.initiator.player.name)

    async def handle_cancelled(self, s: "WorldSession", p: PacketReader):
        p.uint64()
        d = s.duel
        if d is None:
            return
        if d.started:                                   # /abandon pendant le duel : perdu
            await self.defeated(s)
        else:                                           # refus, ou annulation pendant le compte a rebours
            await self.complete(d, DUEL_INTERRUPTED, s)

    # ------------------------------------------------------------------ fin du duel
    async def defeated(self, loser: "WorldSession"):
        """Le perdant est a 1 point de vie (ou abandonne) : il supplie, l'autre a gagne."""
        d = loser.duel
        if d is None:
            return
        await self.server.world.send_to_viewers(loser, Opcode.SMSG_EMOTE,
                                                struct.pack("<IQ", EMOTE_ONESHOT_BEG, loser.player.guid),
                                                include_self=True)
        await self.complete(d, DUEL_WON, loser)

    async def interrupt(self, s: "WorldSession"):
        """Mort d'autre chose que de son adversaire : duel annule, sans gagnant."""
        if s.duel is not None:
            await self.complete(s.duel, DUEL_INTERRUPTED, s)

    async def on_leave(self, s: "WorldSession"):
        """Deconnexion ou teleportation lointaine : une fuite si le duel avait commence."""
        d = s.duel
        if d is not None:
            await self.complete(d, DUEL_FLED if d.started else DUEL_INTERRUPTED, s)

    async def complete(self, d: Duel, kind: int, loser: "WorldSession"):
        if d not in self.duels:
            return
        self.duels.remove(d)
        winner = d.other(loser)
        world, combat, auras, gm = self.server.world, self.server.combat, self.server.auras, self.server.gameobjects
        for x in (d.initiator, d.opponent):
            if x.player is not None:
                await x.send(Opcode.SMSG_DUEL_COMPLETE, bytes([0 if kind == DUEL_INTERRUPTED else 1]))
        if kind != DUEL_INTERRUPTED:
            data = bytes([0 if kind == DUEL_WON else 1]) + winner.player.name.encode() + b"\0" \
                + loser.player.name.encode() + b"\0"
            await world.send_to_viewers(loser, Opcode.SMSG_DUEL_WINNER, data, include_self=True)
            if winner.player.guid not in loser.visible:
                await winner.send(Opcode.SMSG_DUEL_WINNER, data)
        # Le drapeau disparait
        viewers = gm.viewers(d.flag)
        gm.remove(d.flag)
        for x in viewers:
            await gm.update_visibility(x)
        for x in (d.initiator, d.opponent):
            x.duel = None
        for x in (d.initiator, d.opponent):
            other = d.other(x)
            if x.player is None:
                continue
            # Les debuffs poses par l'adversaire s'en vont ; on arrete de le frapper ; plus de points de combo
            debuffs = [a for a in auras.auras(x.player.guid) if a.caster == other.player.guid and not a.positive]
            for a in debuffs:
                await auras.remove(x.player.guid, a)
            if debuffs:
                log.info("   %d debuff(s) de %s retire(s) de %s", len(debuffs), other.player.name, x.player.name)
            if x.attacking == other.player.guid:
                await combat.stop_attack(x, dead=False)
            if x.combo_target == other.player.guid and x.combo_points:
                from .casting import add_combo_points
                await add_combo_points(x, 0, 0)
            if x.next_swing:
                x.next_swing = 0
            v = x.player.values
            v.set_uint64(PLAYER_DUEL_ARBITER, 0)
            v.set_uint32(PLAYER_DUEL_TEAM, 0)
            fields = [PLAYER_DUEL_ARBITER, PLAYER_DUEL_ARBITER + 1, PLAYER_DUEL_TEAM]
            await combat.update_player(x, fields, fields)
        what = {DUEL_WON: "gagne le duel contre", DUEL_FLED: "gagne (fuite) le duel contre",
                DUEL_INTERRUPTED: "- duel annule avec"}[kind]
        log.info("%s %s %s", winner.player.name, what, loser.player.name)

    # ------------------------------------------------------------------ chaque tour
    async def tick(self, now: float):
        for d in list(self.duels):
            if d.start_at and now >= d.start_at:        # fin du compte a rebours : on peut se battre
                d.start_at, d.started = 0.0, now
                for x, team in ((d.initiator, 1), (d.opponent, 2)):
                    x.player.values.set_uint32(PLAYER_DUEL_TEAM, team)
                    await self.server.combat.update_player(x, [PLAYER_DUEL_TEAM], [PLAYER_DUEL_TEAM])
                log.info("Le duel %s contre %s commence", d.initiator.player.name, d.opponent.player.name)
            for x in (d.initiator, d.opponent):
                if d not in self.duels:
                    break
                await self.check_distance(d, x, now)

    async def check_distance(self, d: Duel, s: "WorldSession", now: float):
        pl, flag = s.player, d.flag
        if pl is None:
            return
        if (pl.map, pl.instance) != (flag.map, flag.instance):
            await self.complete(d, DUEL_FLED if d.started else DUEL_INTERRUPTED, s)
            return
        dist = math.dist((pl.x, pl.y, pl.z), (flag.x, flag.y, flag.z))
        since = d.out_of_bounds.get(pl.guid)
        if since is None:
            if dist > OUT_OF_BOUNDS:
                d.out_of_bounds[pl.guid] = now
                await s.send(Opcode.SMSG_DUEL_OUTOFBOUNDS, b"")
                log.info("%s s'eloigne du drapeau de duel", pl.name)
        elif dist <= BACK_IN_BOUNDS:
            del d.out_of_bounds[pl.guid]
            await s.send(Opcode.SMSG_DUEL_INBOUNDS, b"")
        elif now >= since + FLEE_DELAY:
            await self.complete(d, DUEL_FLED if d.started else DUEL_INTERRUPTED, s)

"""
Les champs de bataille (etape 30) : la file d'attente, les instances de champ de bataille, et le Goulet des Warsong.

LA FILE D'ATTENTE
  Un maitre de guerre (PNJ avec UNIT_NPC_FLAG_BATTLEMASTER 0x800, table battlemaster_entry -> type de champ de
  bataille) : le choix 12 de son dialogue, ou CMSG_BATTLEMASTER_HELLO, ouvre la fenetre :
    SMSG_BATTLEFIELD_LIST (pnj, carte, 0, nombre, numeros des parties en cours)
  « Rejoindre » : CMSG_BATTLEMASTER_JOIN (pnj, carte, numero de partie ou 0, en groupe ?) ->
    SMSG_BATTLEFIELD_STATUS (case 0, carte, 0, numero, statut 1 = en file, temps moyen, temps passe)
  Le meme paquet suit le joueur a chaque etape : 1 en file, 2 invite (« Entrer dans la bataille », 80 s pour
  repondre), 3 dans la bataille ; un statut vide = plus rien. Les joueurs sont repartis par tranche de niveau
  (10-19, 20-29...) et par camp. Quand chaque camp a assez de monde (battleground_template.MinPlayersPerTeam,
  ou `battleground_min_players` de config.toml pour tester seul), une partie est creee et ils sont invites.
  CMSG_BATTLEFIELD_PORT (carte, 1 = entrer / 0 = quitter la file).

LA PARTIE
  Une copie de la carte (instances.py) avec ses creatures et objets ; les objets lies a un « evenement »
  (gameobject_battleground : 0 drapeau de l'Alliance, 1 drapeau de la Horde, 254 portes) sont geres ici.
  On arrive au point de depart de son camp (WorldSafeLocs.dbc). 2 minutes de preparation (messages a 1 min,
  30 s), puis les portes s'ouvrent et les drapeaux apparaissent. Dans la partie, chacun est marque JcJ
  (UNIT_FLAG_PVP) : les deux camps peuvent se battre, c'est `can_attack` (le meme arbitre que les duels).
  SMSG_INIT_WORLD_STATES / SMSG_UPDATE_WORLD_STATE : le tableau des scores en haut de l'ecran.
  MSG_PVP_LOG_DATA : le tableau des scores (touche H) : coups fatals, victoires honorables, morts...

  Mort : « Liberer l'esprit » emmene au cimetiere de son camp ; le gardien des esprits ressuscite tout le monde
  toutes les 30 secondes (SMSG_AREA_SPIRIT_HEALER_TIME affiche le compte a rebours). Simplification : pas de
  fantome, le joueur attend mort au cimetiere.

LE GOULET DES WARSONG (carte 489)
  Prendre le drapeau ennemi dans sa base (objet de type 24 FLAGSTAND) : le porteur recoit l'aura du drapeau
  (23333 drapeau des Warsong, 23335 drapeau d'Aile-argent). ll le ramene dans sa propre base (declencheur de zone
  3646 Alliance, 3647 Horde) alors que SON drapeau y est : capture. 3 captures = victoire.
  Le porteur meurt : le drapeau tombe (objet de type 26 FLAGDROP). Un ennemi le reprend ; un allie le rend a sa
  base ; personne en 10 s : il revient tout seul. Apres une capture, les drapeaux reviennent 23 s plus tard.
  Etats du monde : 1581/1582 captures, 1601 maximum (3), 1545/1546 etat de chaque drapeau (0 base, 1 porte,
  -1 au sol), 2338/2339 icone « drapeau porte » a cote du score.

LA FIN
  SMSG_BATTLEFIELD_STATUS (en cours, 120000 ms avant la sortie), MSG_PVP_LOG_DATA avec le vainqueur, marques
  d'honneur (3 au gagnant, 1 au perdant ; par la poste si les sacs sont pleins). 2 minutes plus tard, tout le
  monde est renvoye la ou il etait en rejoignant la file. CMSG_LEAVE_BATTLEFIELD, ou les portails de sortie
  (declencheurs 3669 Horde, 3671 Alliance), font partir plus tot.
  Simplification : pas de points d'honneur ni de rang, pas de reputation ; Alterac et Arathi ne sont pas geres.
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
from .groups import team as team_of
from .opcodes import Opcode

if TYPE_CHECKING:
    from .session import WorldSession

log = logging.getLogger("world")

ALLIANCE, HORDE = 469, 67
OTHER = {ALLIANCE: HORDE, HORDE: ALLIANCE}
TEAM_NAME = {ALLIANCE: "l'Alliance", HORDE: "la Horde"}
BG_AV, BG_WS, BG_AB = 1, 2, 3
BG_MAPS = {BG_AV: 30, BG_WS: 489, BG_AB: 529}
SUPPORTED = {BG_WS}
STATUS_NONE, STATUS_WAIT_QUEUE, STATUS_WAIT_JOIN, STATUS_IN_PROGRESS, STATUS_WAIT_LEAVE = 0, 1, 2, 3, 4
WINNER_HORDE, WINNER_ALLIANCE, WINNER_NONE = 0, 1, 2
INVITE_ACCEPT_WAIT = 80.0
TIME_TO_AUTOREMOVE = 120.0
RESURRECTION_INTERVAL = 30.0
EMPTY_CLOSE_DELAY = 60.0
CHAT_MSG_BG_SYSTEM_NEUTRAL, CHAT_MSG_BG_SYSTEM_ALLIANCE, CHAT_MSG_BG_SYSTEM_HORDE = 0x52, 0x53, 0x54
TEAM_CHAT = {ALLIANCE: CHAT_MSG_BG_SYSTEM_ALLIANCE, HORDE: CHAT_MSG_BG_SYSTEM_HORDE}
UNIT_FLAG_PVP = 0x1000
BG_EVENT_DOOR = 254
GO_STATE_ACTIVE = 0
SOUND_ALLIANCE_WINS, SOUND_HORDE_WINS = 8455, 8454
HONOR_KILL_DISTANCE = 40.0

# Goulet des Warsong (BattleGroundWS de CMaNGOS)
WS_MAX_SCORE = 3
WS_FLAG_RESPAWN_TIME, WS_FLAG_DROP_TIME = 23.0, 10.0
WS_STATE_FLAG = {ALLIANCE: 1545, HORDE: 1546}          # etat du drapeau DE ce camp : 0 base, 1 porte, -1 au sol
WS_STATE_CAPTURES = {ALLIANCE: 1581, HORDE: 1582}
WS_STATE_MAX = 1601
WS_STATE_HUD = {ALLIANCE: 2339, HORDE: 2338}           # ce camp porte le drapeau ennemi : 2 visible, 1 cache
WS_FLAG_STAND = {ALLIANCE: 179830, HORDE: 179831}      # drapeau d'Aile-argent (Alliance), des Warsong (Horde)
WS_FLAG_DROP = {ALLIANCE: 179785, HORDE: 179786}
WS_FLAG_AURA = {ALLIANCE: 23335, HORDE: 23333}         # aura du porteur du drapeau de ce camp
WS_CAPTURE_TRIGGER = {3646: ALLIANCE, 3647: HORDE}     # la salle du drapeau de ce camp
WS_EXIT_TRIGGER = {3669: HORDE, 3671: ALLIANCE}
WS_GRAVEYARDS_PREP = {ALLIANCE: 769, HORDE: 770}       # salles des drapeaux, pendant la preparation
WS_GRAVEYARDS = {ALLIANCE: 771, HORDE: 772}
WS_SPIRIT_GUIDE = {ALLIANCE: 13116, HORDE: 13117}
WS_ZONE = 3277
WS_MARK = 20558                                        # Marque d'honneur du Goulet des Warsong
SOUND_FLAG_PICKED = {ALLIANCE: 8174, HORDE: 8212}      # le drapeau de ce camp est pris
SOUND_FLAG_CAPTURED = {ALLIANCE: 8173, HORDE: 8213}    # ce camp a capture
SOUND_FLAG_RETURNED, SOUND_FLAGS_RESPAWNED = 8192, 8232
FLAG_NAME = {ALLIANCE: "Le drapeau de l'Alliance", HORDE: "Le drapeau de la Horde"}
FLAG_OBJ = {ALLIANCE: "le drapeau de l'Alliance", HORDE: "le drapeau de la Horde"}
WIN_TEXT = {ALLIANCE: "L'Alliance l'emporte !", HORDE: "La Horde l'emporte !"}


@dataclass
class Score:
    team: int
    killing_blows: int = 0
    honorable_kills: int = 0
    deaths: int = 0
    bonus_honor: int = 0
    captures: int = 0
    returns: int = 0


@dataclass
class Ticket:
    """Ou en est un joueur : en file, invite, ou dans la bataille."""
    type_id: int
    team: int
    bracket: int
    status: int = STATUS_WAIT_QUEUE
    joined: float = field(default_factory=time.monotonic)
    bg: "BattleGround | None" = None
    invite_until: float = 0.0
    entry: tuple | None = None                  # (carte, x, y, z, o) : ou revenir a la fin
    group: int = 0                              # numero de l'inscription (un groupe entre ensemble)


class BattleGround:
    def __init__(self, mgr: "BattleGroundManager", type_id: int, bracket: int, client_id: int, template: dict):
        self.mgr, self.type_id, self.bracket, self.client_id = mgr, type_id, bracket, client_id
        self.map = BG_MAPS[type_id]
        self.template = template
        self.instances: dict[int, int] = {}     # pour instances.py (proprietaire d'une instance)
        self.inst = mgr.server.instances.create(self.map, self)
        self.id = self.inst.id
        self.status = STATUS_WAIT_JOIN
        self.created = time.monotonic()
        self.start_at = self.created + mgr.start_delay
        self.started = 0.0
        self.announced: set[int] = set()
        self.ended_at = 0.0
        self.winner = WINNER_NONE
        self.players: dict[int, int] = {}       # guid -> camp
        self.invited: dict[int, int] = {}
        self.scores: dict[int, Score] = {}
        self.revive: set[int] = set()
        self.next_wave = self.created + RESURRECTION_INTERVAL
        self.empty_since = 0.0
        # Goulet des Warsong
        self.flag_state = {ALLIANCE: 0, HORDE: 0}
        self.carrier = {ALLIANCE: 0, HORDE: 0}  # qui porte le drapeau DE ce camp
        self.captures = {ALLIANCE: 0, HORDE: 0}
        self.flag_respawn_at = {ALLIANCE: 0.0, HORDE: 0.0}
        self.dropped: dict[int, object] = {}
        self.drop_until = {ALLIANCE: 0.0, HORDE: 0.0}
        self.stands: dict[int, object] = {}
        self.doors = []
        events = mgr.go_events
        for go in self.inst.gameobjects:
            ev = events.get(go.db_guid)
            if ev == BG_EVENT_DOOR:
                self.doors.append(go)
            elif go.entry in WS_FLAG_STAND.values():
                team = ALLIANCE if go.entry == WS_FLAG_STAND[ALLIANCE] else HORDE
                self.stands[team] = go
                go.spawned = False                          # les drapeaux apparaissent a l'ouverture des portes
        name = mgr.server.gamedata.map_name(self.map)
        log.info("Champ de bataille %s n.%d cree (instance %d, tranche %d-%d)", name, client_id, self.id,
                 bracket * 10, bracket * 10 + 9)

    # ------------------------------------------------------------------ outils
    @property
    def server(self):
        return self.mgr.server

    def sessions(self, team: int = 0) -> list["WorldSession"]:
        out = []
        for guid, t in self.players.items():
            s = self.server.world.sessions.get(guid)
            if s is not None and s.player is not None and (not team or t == team):
                out.append(s)
        return out

    def count(self, team: int) -> int:
        return sum(1 for t in list(self.players.values()) + list(self.invited.values()) if t == team)

    def free_slots(self, team: int) -> int:
        return self.template["MaxPlayersPerTeam"] - self.count(team)

    def elapsed_ms(self) -> int:
        return int((time.monotonic() - self.started) * 1000) if self.started else 0

    async def message(self, text: str, chat_type: int = CHAT_MSG_BG_SYSTEM_NEUTRAL):
        from .chat import chat_packet
        data = chat_packet(chat_type, 0, 0, text)
        for s in self.sessions():
            await s.send(Opcode.SMSG_MESSAGECHAT, data)

    async def sound(self, sound_id: int):
        for s in self.sessions():
            await s.send(Opcode.SMSG_PLAY_SOUND, struct.pack("<I", sound_id))

    def world_states(self) -> list[tuple[int, int]]:
        if self.type_id != BG_WS:
            return []
        out = [(WS_STATE_MAX, WS_MAX_SCORE)]
        for t in (ALLIANCE, HORDE):
            out += [(WS_STATE_CAPTURES[t], self.captures[t]), (WS_STATE_FLAG[t], self.flag_state[t] & 0xFFFFFFFF),
                    (WS_STATE_HUD[t], 2 if self.carrier[OTHER[t]] else 1)]
        return out

    async def set_state(self, field_id: int, value: int):
        data = struct.pack("<II", field_id, value & 0xFFFFFFFF)
        for s in self.sessions():
            await s.send(Opcode.SMSG_UPDATE_WORLD_STATE, data)

    async def refresh_states(self):
        for f, v in self.world_states():
            await self.set_state(f, v)

    async def show(self, go, visible: bool):
        """Fait apparaitre / disparaitre un objet pour ceux qui sont dans la partie."""
        go.spawned = visible
        for s in self.sessions():
            await self.server.gameobjects.update_visibility(s)

    def graveyard(self, team: int):
        ids = WS_GRAVEYARDS if self.started else WS_GRAVEYARDS_PREP
        return self.server.gamedata.safe_loc(ids[team])

    def start_location(self, team: int):
        loc = self.template["AllianceStartLoc" if team == ALLIANCE else "HordeStartLoc"]
        return self.server.gamedata.safe_loc(loc)

    def spirit_guide(self, team: int):
        return next((c for c in self.inst.creatures if c.entry == WS_SPIRIT_GUIDE[team]), None)

    # ------------------------------------------------------------------ arrivee / depart
    async def on_arrive(self, s: "WorldSession", team: int):
        pl = s.player
        self.players[pl.guid] = team
        self.invited.pop(pl.guid, None)
        self.scores.setdefault(pl.guid, Score(team))
        v = pl.values
        v.set_uint32(F.UNIT_FIELD_FLAGS, v.get(F.UNIT_FIELD_FLAGS) | UNIT_FLAG_PVP)
        await self.server.combat.update_player(s, [F.UNIT_FIELD_FLAGS], [F.UNIT_FIELD_FLAGS])
        for other in self.sessions():
            if other is not s:
                await other.send(Opcode.SMSG_BATTLEGROUND_PLAYER_JOINED, struct.pack("<Q", pl.guid))
        await self.mgr.send_status(s)
        if not self.started:
            left = max(0, int(self.start_at - time.monotonic()))
            await self.server_chat(s, "La bataille commence dans %d seconde(s)." % left)
        log.info("%s entre dans %s (%s)", pl.name, self.server.gamedata.map_name(self.map), TEAM_NAME[team])

    async def server_chat(self, s: "WorldSession", text: str):
        from .chat import chat_packet
        await s.send(Opcode.SMSG_MESSAGECHAT, chat_packet(CHAT_MSG_BG_SYSTEM_NEUTRAL, 0, 0, text))

    async def remove_player(self, s: "WorldSession"):
        """Le joueur quitte la partie : drapeau lache, plus JcJ, retour a son point d'entree."""
        pl = s.player
        guid = pl.guid
        if guid not in self.players:
            return
        await self.drop_flag(s)
        team = self.players.pop(guid)
        self.scores.pop(guid, None)
        self.revive.discard(guid)
        v = pl.values
        v.set_uint32(F.UNIT_FIELD_FLAGS, v.get(F.UNIT_FIELD_FLAGS) & ~UNIT_FLAG_PVP)
        if s.dead:                                           # on ne quitte pas le champ de bataille mort
            s.dead = False
            v.set_uint32(F.UNIT_FIELD_HEALTH, v.get(F.UNIT_FIELD_MAXHEALTH))
        await self.server.combat.update_player(s, [F.UNIT_FIELD_FLAGS, F.UNIT_FIELD_HEALTH],
                                               [F.UNIT_FIELD_FLAGS, F.UNIT_FIELD_HEALTH])
        for other in self.sessions():
            await other.send(Opcode.SMSG_BATTLEGROUND_PLAYER_LEFT, struct.pack("<Q", guid))
        log.info("%s quitte %s (%s)", pl.name, self.server.gamedata.map_name(self.map), TEAM_NAME[team])

    # ------------------------------------------------------------------ deroulement
    async def tick(self, now: float):
        if self.status == STATUS_WAIT_LEAVE:
            if now >= self.ended_at + TIME_TO_AUTOREMOVE:
                for s in self.sessions():
                    await self.mgr.leave(s)
                await self.mgr.close(self)
            return
        if not self.started:
            left = self.start_at - now
            for mark, text in ((60, "La bataille du Goulet des Warsong commence dans 1 minute."),
                               (30, "La bataille du Goulet des Warsong commence dans 30 secondes. Préparez-vous !")):
                if left <= mark and mark not in self.announced and self.mgr.start_delay > mark:
                    self.announced.add(mark)
                    await self.message(text)
            if left <= 0:
                await self.start()
        else:
            await self.ws_tick(now)
        if now >= self.next_wave:                            # le gardien des esprits
            self.next_wave = now + RESURRECTION_INTERVAL
            await self.resurrection_wave()
        if not self.players and not self.invited:
            self.empty_since = self.empty_since or now
            if now - self.empty_since >= EMPTY_CLOSE_DELAY:
                await self.mgr.close(self)
        else:
            self.empty_since = 0.0

    async def start(self):
        self.started = time.monotonic()
        self.status = STATUS_IN_PROGRESS
        gm = self.server.gameobjects
        for door in self.doors:                              # les portes s'ouvrent
            door.start_state = GO_STATE_ACTIVE
            if door.values is not None:
                await gm.set_state(door, GO_STATE_ACTIVE, in_use=False)
        for stand in self.stands.values():
            await self.show(stand, True)
        await self.message("Que la bataille pour le Goulet des Warsong commence !")
        await self.sound(SOUND_FLAGS_RESPAWNED)
        for s in self.sessions():
            await self.mgr.send_status(s)
        log.info("La bataille du Goulet des Warsong n.%d commence", self.client_id)

    async def resurrection_wave(self):
        for guid in list(self.revive):
            s = self.server.world.sessions.get(guid)
            self.revive.discard(guid)
            if s is None or not s.dead or guid not in self.players:
                continue
            await self.mgr.resurrect(s)
            loc = self.graveyard(self.players[guid])
            if loc:
                await s.teleport_near(loc[1], loc[2], loc[3], s.player.o)
            log.info("%s est ressuscite(e) par le gardien des esprits", s.player.name)

    async def on_death(self, victim: "WorldSession", killer):
        """Mort dans la partie : morts, coups fatals, victoires honorables, drapeau lache."""
        vg = victim.player.guid
        if vg not in self.players or self.status != STATUS_IN_PROGRESS:
            return
        self.scores[vg].deaths += 1
        await self.drop_flag(victim)
        if killer is None or not hasattr(killer, "player") or killer.player.guid not in self.players:
            return
        kteam = self.players[killer.player.guid]
        self.scores[killer.player.guid].killing_blows += 1
        vp = victim.player
        for s in self.sessions(kteam):                       # victoire honorable : le tueur et les allies proches
            pl = s.player
            if s is killer or math.dist((pl.x, pl.y, pl.z), (vp.x, vp.y, vp.z)) <= HONOR_KILL_DISTANCE:
                self.scores[pl.guid].honorable_kills += 1

    async def end(self, winner: int):
        self.status = STATUS_WAIT_LEAVE
        self.ended_at = time.monotonic()
        self.winner = WINNER_ALLIANCE if winner == ALLIANCE else WINNER_HORDE if winner == HORDE else WINNER_NONE
        if winner:
            await self.message(WIN_TEXT[winner])
            await self.sound(SOUND_ALLIANCE_WINS if winner == ALLIANCE else SOUND_HORDE_WINS)
        for s in self.sessions():
            team = self.players[s.player.guid]
            if s.dead:
                await self.mgr.resurrect(s)
            await self.server.combat.stop_attack(s, dead=False)
            await self.mgr.reward_marks(s, 3 if team == winner else 1)
            await s.send(Opcode.MSG_PVP_LOG_DATA, self.pvp_log())
            await self.mgr.send_status(s)
        log.info("Fin du Goulet des Warsong n.%d : %s gagne (%d - %d)", self.client_id,
                 TEAM_NAME.get(winner, "personne"), self.captures[ALLIANCE], self.captures[HORDE])

    def pvp_log(self) -> bytes:
        data = struct.pack("<BB", 1, self.winner) if self.status == STATUS_WAIT_LEAVE else b"\x00"
        data += struct.pack("<I", len(self.scores))
        for guid, sc in self.scores.items():
            data += struct.pack("<QIIIII", guid, 0, sc.killing_blows, sc.honorable_kills, sc.deaths, sc.bonus_honor)
            if self.type_id == BG_WS:
                data += struct.pack("<III", 2, sc.captures, sc.returns)
            else:
                data += struct.pack("<I", 0)
        return data

    # ------------------------------------------------------------------ Goulet des Warsong : les drapeaux
    async def ws_tick(self, now: float):
        for team in (ALLIANCE, HORDE):
            if self.flag_respawn_at[team] and now >= self.flag_respawn_at[team]:
                self.flag_respawn_at[team] = 0.0
                await self.respawn_flag(team, captured=True)
            elif self.flag_state[team] == -1 and self.drop_until[team] and now >= self.drop_until[team]:
                await self.remove_dropped(team)
                await self.respawn_flag(team, captured=False)
                await self.message("%s est revenu à sa base." % FLAG_NAME[team])
                await self.sound(SOUND_FLAGS_RESPAWNED)

    async def respawn_flag(self, team: int, captured: bool):
        self.flag_state[team] = 0
        self.drop_until[team] = 0.0
        await self.set_state(WS_STATE_FLAG[team], 0)
        if team in self.stands:
            await self.show(self.stands[team], True)
        if captured and not any(self.flag_respawn_at.values()):
            await self.message("Les drapeaux sont de nouveau à leur place.")
            await self.sound(SOUND_FLAGS_RESPAWNED)

    async def give_flag(self, s: "WorldSession", flag_team: int):
        """`s` porte maintenant le drapeau de `flag_team` : aura, etats du monde, message."""
        pl = s.player
        self.carrier[flag_team] = pl.guid
        self.flag_state[flag_team] = 1
        await self.set_state(WS_STATE_FLAG[flag_team], 1)
        await self.set_state(WS_STATE_HUD[OTHER[flag_team]], 2)
        await self.mgr.apply_aura(s, WS_FLAG_AURA[flag_team])
        await self.sound(SOUND_FLAG_PICKED[flag_team])
        await self.message("%s a été pris par %s !" % (FLAG_NAME[flag_team], pl.name), TEAM_CHAT[OTHER[flag_team]])
        log.info("%s prend %s", pl.name, FLAG_OBJ[flag_team])

    async def use_flag(self, s: "WorldSession", go):
        if self.status != STATUS_IN_PROGRESS or not self.started or s.dead:
            return
        team = self.players.get(s.player.guid)
        if team is None:
            return
        enemy = OTHER[team]
        if go.entry == WS_FLAG_STAND[enemy]:                 # le drapeau ennemi, dans sa base
            if self.flag_state[enemy] != 0 or self.flag_respawn_at[enemy]:
                return
            await self.show(go, False)
            await self.give_flag(s, enemy)
        elif go.entry == WS_FLAG_DROP[enemy] and self.flag_state[enemy] == -1:     # repris au sol
            await self.remove_dropped(enemy)
            await self.give_flag(s, enemy)
        elif go.entry == WS_FLAG_DROP[team] and self.flag_state[team] == -1:       # le notre : rendu a la base
            await self.remove_dropped(team)
            self.scores[s.player.guid].returns += 1
            await self.respawn_flag(team, captured=False)
            await self.set_state(WS_STATE_HUD[enemy], 1)
            await self.sound(SOUND_FLAG_RETURNED)
            await self.message("%s a été rendu à sa base par %s !" % (FLAG_NAME[team], s.player.name), TEAM_CHAT[team])
            log.info("%s rend %s", s.player.name, FLAG_OBJ[team])

    async def remove_dropped(self, team: int):
        go = self.dropped.pop(team, None)
        if go is not None:
            gm = self.server.gameobjects
            go.spawned = False
            for s in self.sessions():
                await gm.update_visibility(s)
            gm.remove(go)

    async def drop_flag(self, s: "WorldSession"):
        """Le porteur meurt ou part : le drapeau tombe a ses pieds (10 s avant de revenir tout seul)."""
        pl = s.player
        for flag_team in (ALLIANCE, HORDE):
            if self.carrier[flag_team] != pl.guid:
                continue
            self.carrier[flag_team] = 0
            await self.mgr.remove_aura(s, WS_FLAG_AURA[flag_team])
            await self.set_state(WS_STATE_HUD[OTHER[flag_team]], 1)
            if self.status != STATUS_IN_PROGRESS:
                continue
            self.flag_state[flag_team] = -1
            await self.set_state(WS_STATE_FLAG[flag_team], -1)
            self.dropped[flag_team] = await self.mgr.spawn_object(self, WS_FLAG_DROP[flag_team], pl.x, pl.y, pl.z, pl.o)
            self.drop_until[flag_team] = time.monotonic() + WS_FLAG_DROP_TIME
            await self.message("%s a été lâché par %s !" % (FLAG_NAME[flag_team], pl.name), TEAM_CHAT[flag_team])
            log.info("%s lache %s", pl.name, FLAG_OBJ[flag_team])

    async def on_area_trigger(self, s: "WorldSession", trigger_id: int) -> bool:
        team = self.players.get(s.player.guid)
        if team is None:
            return False
        if trigger_id in WS_EXIT_TRIGGER:                    # portail de sortie de son camp
            if WS_EXIT_TRIGGER[trigger_id] == team:
                await self.mgr.leave(s)
            return True
        base = WS_CAPTURE_TRIGGER.get(trigger_id)
        if base is None:
            return False
        enemy = OTHER[team]
        if base == team and self.status == STATUS_IN_PROGRESS and self.carrier[enemy] == s.player.guid \
                and self.flag_state[team] == 0:
            await self.capture(s, team)
        return True

    async def capture(self, s: "WorldSession", team: int):
        enemy = OTHER[team]
        self.carrier[enemy] = 0
        await self.mgr.remove_aura(s, WS_FLAG_AURA[enemy])
        self.captures[team] += 1
        self.scores[s.player.guid].captures += 1
        self.flag_state = {ALLIANCE: 0, HORDE: 0}
        for st in (ALLIANCE, HORDE):                          # les deux drapeaux disparaissent 23 secondes
            if st in self.stands:
                await self.show(self.stands[st], False)
        await self.refresh_states()
        await self.set_state(WS_STATE_HUD[team], 1)
        await self.sound(SOUND_FLAG_CAPTURED[team])
        await self.message("%s a capturé %s !" % (s.player.name, FLAG_OBJ[enemy]), TEAM_CHAT[team])
        log.info("%s capture %s (%d - %d)", s.player.name, FLAG_OBJ[enemy],
                 self.captures[ALLIANCE], self.captures[HORDE])
        if self.captures[team] >= WS_MAX_SCORE:
            await self.end(team)
        else:
            self.flag_respawn_at[ALLIANCE] = self.flag_respawn_at[HORDE] = time.monotonic() + WS_FLAG_RESPAWN_TIME


class BattleGroundManager:
    def __init__(self, server):
        self.server = server
        self.templates: dict[int, dict] = {}
        self.battlemasters: dict[int, int] = {}          # entree du PNJ -> type de champ de bataille
        self.go_events: dict[int, int] = {}              # guid de la table gameobject -> evenement
        self.tickets: dict[int, Ticket] = {}             # joueur -> sa place
        self.battlegrounds: list[BattleGround] = []
        self.next_group = 1
        self.start_delay = float(server.wcfg.get("battleground_start_delay", 120))
        self.min_players = int(server.wcfg.get("battleground_min_players", 0))

    async def load(self):
        db = self.server.world_db
        try:
            self.templates = {r["id"]: r for r in await db.query("SELECT * FROM battleground_template")}
            self.battlemasters = {r["entry"]: r["bg_template"] for r in await db.query("SELECT * FROM battlemaster_entry")}
            self.go_events = {r["guid"]: r["event1"] for r in await db.query("SELECT * FROM gameobject_battleground")}
        except Exception as e:                            # base sans ces tables
            log.warning("Champs de bataille indisponibles : %s", e)
        log.info("%d champs de bataille, %d maitres de guerre", len(self.templates), len(self.battlemasters))

    # ------------------------------------------------------------------ outils
    def ticket(self, s: "WorldSession") -> Ticket | None:
        return self.tickets.get(s.player.guid) if s.player else None

    def bg_of(self, s: "WorldSession") -> BattleGround | None:
        t = self.ticket(s)
        return t.bg if t is not None and t.status == STATUS_IN_PROGRESS else None

    def can_attack(self, a: "WorldSession", b: "WorldSession") -> bool:
        bg = self.bg_of(a)
        if bg is None or bg is not self.bg_of(b) or bg.status != STATUS_IN_PROGRESS:
            return False
        ta, tb = bg.players.get(a.player.guid), bg.players.get(b.player.guid)
        return ta is not None and tb is not None and ta != tb

    @staticmethod
    def bracket(level: int) -> int:
        return min(level, 60) // 10

    async def send_status(self, s: "WorldSession"):
        t = self.ticket(s)
        if t is None:
            await s.send(Opcode.SMSG_BATTLEFIELD_STATUS, struct.pack("<II", 0, 0))
            return
        bg = t.bg
        client_id = bg.client_id if bg else 0
        data = struct.pack("<IIBII", 0, BG_MAPS[t.type_id], 0, client_id, t.status)
        now = time.monotonic()
        if t.status == STATUS_WAIT_QUEUE:
            data += struct.pack("<II", 0, int((now - t.joined) * 1000))
        elif t.status == STATUS_WAIT_JOIN:
            data += struct.pack("<I", int(max(0, t.invite_until - now) * 1000))
        elif t.status == STATUS_IN_PROGRESS:
            leave = int(max(0, bg.ended_at + TIME_TO_AUTOREMOVE - now) * 1000) if bg.status == STATUS_WAIT_LEAVE else 0
            data += struct.pack("<II", leave, bg.elapsed_ms())
        await s.send(Opcode.SMSG_BATTLEFIELD_STATUS, data)

    # ------------------------------------------------------------------ le maitre de guerre
    async def hello(self, s: "WorldSession", guid: int):
        c = self.server.world.creatures.by_guid.get(guid)
        if c is None or guid not in s.visible_creatures:
            return
        type_id = self.battlemasters.get(c.entry)
        if type_id is None:
            return
        tpl = self.templates.get(type_id)
        if tpl and s.player.level < tpl["MinLvl"]:
            from .chat import system_message
            await system_message(s, "Vous devez être au moins de niveau %d pour ce champ de bataille." % tpl["MinLvl"])
            return
        await self.send_list(s, guid, type_id)

    async def send_list(self, s: "WorldSession", guid: int, type_id: int):
        br = self.bracket(s.player.level)
        ids = sorted(bg.client_id for bg in self.battlegrounds if bg.type_id == type_id and bg.bracket == br)
        data = struct.pack("<QIBI", guid, BG_MAPS[type_id], 0, len(ids)) + b"".join(struct.pack("<I", i) for i in ids)
        await s.send(Opcode.SMSG_BATTLEFIELD_LIST, data)

    async def handle_hello(self, s: "WorldSession", p: PacketReader):
        await self.hello(s, p.uint64())

    async def handle_list(self, s: "WorldSession", p: PacketReader):
        map_id = p.uint32()
        type_id = next((t for t, m in BG_MAPS.items() if m == map_id), None)
        if type_id is not None:
            await self.send_list(s, s.player.guid, type_id)

    # ------------------------------------------------------------------ la file d'attente
    async def handle_join(self, s: "WorldSession", p: PacketReader):
        from .chat import system_message
        guid, map_id = p.uint64(), p.uint32()
        p.uint32()                                          # numero de partie choisi (0 = la premiere libre)
        as_group = p.uint8()
        type_id = next((t for t, m in BG_MAPS.items() if m == map_id), None)
        c = self.server.world.creatures.by_guid.get(guid)
        if type_id is None or c is None or self.battlemasters.get(c.entry) != type_id:
            return
        if type_id not in SUPPORTED or type_id not in self.templates:
            await system_message(s, "Ce champ de bataille n'est pas encore géré par Ohana Python.")
            return
        tpl = self.templates[type_id]
        members = [s]
        if as_group:
            g = self.server.groups.group_of(s)
            if g is None or g.leader != s.player.guid:
                return
            members = self.server.groups.online_members(g)
        team = team_of(s.player.race)
        ok = [m for m in members if self.ticket(m) is None and team_of(m.player.race) == team
              and m.player.level >= tpl["MinLvl"]
              and self.bracket(m.player.level) == self.bracket(s.player.level)]
        if s not in ok:
            return
        group_id, self.next_group = self.next_group, self.next_group + 1
        for m in ok:
            pl = m.player
            self.tickets[pl.guid] = Ticket(type_id, team, self.bracket(pl.level), group=group_id,
                                           entry=(pl.map, pl.x, pl.y, pl.z, pl.o))
            await self.send_status(m)
            if as_group:
                await m.send(Opcode.SMSG_GROUP_JOINED_BATTLEGROUND, struct.pack("<i", map_id))
            log.info("%s rejoint la file du Goulet des Warsong (%s)", pl.name, TEAM_NAME[team])
        await self.update_queue(type_id, self.bracket(s.player.level))

    async def update_queue(self, type_id: int, bracket: int):
        """Invite les joueurs en file dans une partie qui a de la place, ou en cree une s'il y a assez de monde."""
        tpl = self.templates[type_id]
        waiting = {ALLIANCE: [], HORDE: []}
        for guid, t in self.tickets.items():
            if t.status == STATUS_WAIT_QUEUE and t.type_id == type_id and t.bracket == bracket:
                waiting[t.team].append(guid)
        if not waiting[ALLIANCE] and not waiting[HORDE]:
            return
        for bg in self.battlegrounds:                       # d'abord les parties en cours
            if bg.type_id == type_id and bg.bracket == bracket and bg.status != STATUS_WAIT_LEAVE:
                for team in (ALLIANCE, HORDE):
                    while waiting[team] and bg.free_slots(team) > 0:
                        await self.invite(bg, waiting[team].pop(0))
        need = self.min_players or tpl["MinPlayersPerTeam"]
        if len(waiting[ALLIANCE]) >= need and len(waiting[HORDE]) >= need:
            client_id = 1
            used = {b.client_id for b in self.battlegrounds if b.type_id == type_id}
            while client_id in used:
                client_id += 1
            bg = BattleGround(self, type_id, bracket, client_id, tpl)
            self.battlegrounds.append(bg)
            for team in (ALLIANCE, HORDE):
                for guid in waiting[team][:tpl["MaxPlayersPerTeam"]]:
                    await self.invite(bg, guid)

    async def invite(self, bg: BattleGround, guid: int):
        t = self.tickets[guid]
        t.status, t.bg = STATUS_WAIT_JOIN, bg
        t.invite_until = time.monotonic() + INVITE_ACCEPT_WAIT
        bg.invited[guid] = t.team
        s = self.server.world.sessions.get(guid)
        if s is not None:
            await self.send_status(s)
            log.info("%s est invite(e) dans le Goulet des Warsong n.%d", s.player.name, bg.client_id)

    async def handle_port(self, s: "WorldSession", p: PacketReader):
        p.uint32()
        action = p.uint8()
        t = self.ticket(s)
        if t is None:
            return
        if action == 1 and t.status == STATUS_WAIT_JOIN and t.bg is not None:
            await self.enter(s, t)
        elif action == 0 and t.status in (STATUS_WAIT_QUEUE, STATUS_WAIT_JOIN):
            await self.drop_ticket(s.player.guid)
            await self.send_status(s)
            log.info("%s quitte la file d'attente", s.player.name)

    async def drop_ticket(self, guid: int):
        t = self.tickets.pop(guid, None)
        if t is not None and t.bg is not None:
            t.bg.invited.pop(guid, None)

    async def enter(self, s: "WorldSession", t: Ticket):
        bg = t.bg
        pl = s.player
        loc = bg.start_location(t.team)
        if loc is None:
            return
        t.status = STATUS_IN_PROGRESS
        s.bg_arriving = t.team
        await s.teleport_far(loc[0], loc[1], loc[2], loc[3], pl.o, bg.id)

    async def on_arrive(self, s: "WorldSession"):
        """Apres MSG_MOVE_WORLDPORT_ACK : arrive dans la partie."""
        team = getattr(s, "bg_arriving", 0)
        s.bg_arriving = 0
        bg = self.bg_of(s)
        if team and bg is not None and s.player.instance == bg.id:
            await bg.on_arrive(s, team)

    def init_world_states(self, s: "WorldSession") -> list[tuple[int, int]]:
        bg = self.bg_of(s)
        return bg.world_states() if bg is not None and s.player.instance == bg.id else []

    async def handle_leave(self, s: "WorldSession", p: PacketReader):
        bg = self.bg_of(s)
        if bg is None:
            return
        if s.player.values.get(F.UNIT_FIELD_FLAGS) & F.UNIT_FLAG_IN_COMBAT and bg.status != STATUS_WAIT_LEAVE:
            return                                          # pas pendant un combat
        await self.leave(s)

    async def leave(self, s: "WorldSession"):
        """Quitter la partie : retour au point d'entree (ou au foyer)."""
        t = self.ticket(s)
        if t is None or t.bg is None:
            return
        await t.bg.remove_player(s)
        self.tickets.pop(s.player.guid, None)
        await self.send_status(s)
        entry = t.entry
        if entry is None:
            bm, _z, bx, by, bz = s.bind
            entry = (bm, bx, by, bz, s.player.o)
        await self.server.instances.teleport(s, *entry)

    async def on_logout(self, s: "WorldSession"):
        """Deconnexion : on sort de la file ; dans une partie, le personnage est sauvegarde a son point d'entree."""
        t = self.ticket(s)
        if t is None:
            return
        if t.status == STATUS_IN_PROGRESS and t.bg is not None:
            await t.bg.remove_player(s)
            pl = s.player
            entry = t.entry
            if entry is None:
                bm, _z, bx, by, bz = s.bind
                entry = (bm, bx, by, bz, pl.o)
            pl.map, pl.x, pl.y, pl.z, pl.o = entry
            pl.instance = 0
        await self.drop_ticket(s.player.guid)

    # ------------------------------------------------------------------ morts et resurrection
    async def on_death(self, s: "WorldSession", killer):
        bg = self.bg_of(s)
        if bg is not None:
            await bg.on_death(s, killer)

    async def on_repop(self, s: "WorldSession") -> bool:
        """« Liberer l'esprit » dans un champ de bataille : au cimetiere, en attendant le gardien des esprits."""
        bg = self.bg_of(s)
        if bg is None:
            return False
        team = bg.players.get(s.player.guid)
        if team is None:
            return False
        bg.revive.add(s.player.guid)
        loc = bg.graveyard(team)
        if loc:
            await s.teleport_near(loc[1], loc[2], loc[3], s.player.o)
        await self.send_healer_time(s, bg, team)
        log.info("%s attend le gardien des esprits", s.player.name)
        return True

    async def send_healer_time(self, s: "WorldSession", bg: BattleGround, team: int):
        guide = bg.spirit_guide(team)
        left = int(max(0, bg.next_wave - time.monotonic()) * 1000)
        await s.send(Opcode.SMSG_AREA_SPIRIT_HEALER_TIME, struct.pack("<QI", guide.guid if guide else 0, left))

    async def handle_spirit_healer(self, s: "WorldSession", p: PacketReader):
        p.uint64()
        bg = self.bg_of(s)
        if bg is not None and s.player.guid in bg.players:
            await self.send_healer_time(s, bg, bg.players[s.player.guid])

    async def resurrect(self, s: "WorldSession"):
        """Le gardien des esprits ressuscite avec toute la vie et le mana."""
        s.dead = False
        v = s.player.values
        v.set_uint32(F.UNIT_FIELD_HEALTH, v.get(F.UNIT_FIELD_MAXHEALTH))
        v.set_uint32(F.UNIT_FIELD_POWER1, v.get(F.UNIT_FIELD_MAXPOWER1))
        await self.server.combat.update_player(s, [F.UNIT_FIELD_HEALTH, F.UNIT_FIELD_POWER1], [F.UNIT_FIELD_HEALTH])

    # ------------------------------------------------------------------ paquets divers
    async def handle_status(self, s: "WorldSession", p: PacketReader):
        await self.send_status(s)

    async def handle_pvp_log(self, s: "WorldSession", p: PacketReader):
        bg = self.bg_of(s)
        if bg is not None:
            await s.send(Opcode.MSG_PVP_LOG_DATA, bg.pvp_log())

    async def handle_positions(self, s: "WorldSession", p: PacketReader):
        """La carte du champ de bataille : ses allies, et le porteur du drapeau ennemi (celui qui a le notre)."""
        bg = self.bg_of(s)
        if bg is None:
            return
        team = bg.players.get(s.player.guid)
        mates = [o for o in bg.sessions(team) if o is not s]
        data = struct.pack("<I", len(mates)) + b"".join(struct.pack("<Qff", o.player.guid, o.player.x, o.player.y)
                                                        for o in mates)
        carrier = self.server.world.sessions.get(bg.carrier.get(team, 0) or -1)
        if carrier is not None and carrier.player is not None:
            data += struct.pack("<BQff", 1, carrier.player.guid, carrier.player.x, carrier.player.y)
        else:
            data += b"\x00"
        await s.send(Opcode.MSG_BATTLEGROUND_PLAYER_POSITIONS, data)

    async def use_flag(self, s: "WorldSession", go):
        bg = self.bg_of(s)
        if bg is not None and go.instance == bg.id:
            await bg.use_flag(s, go)

    async def on_area_trigger(self, s: "WorldSession", trigger_id: int) -> bool:
        bg = self.bg_of(s)
        return bg is not None and await bg.on_area_trigger(s, trigger_id)

    # ------------------------------------------------------------------ objets, auras, recompenses
    async def spawn_object(self, bg: BattleGround, entry: int, x: float, y: float, z: float, o: float):
        from .gameobjects import GameObject
        gm = self.server.gameobjects
        if entry not in gm.templates:
            log.warning("Objet %d absent de gameobject_template", entry)
            return None
        go = GameObject(self.server.instances._go_low(), entry, bg.map, x, y, z, o,
                        (0.0, 0.0, math.sin(o / 2), math.cos(o / 2)), instance=bg.id)
        gm.add(go)
        for s in bg.sessions():
            await gm.update_visibility(s)
        return go

    async def apply_aura(self, s: "WorldSession", spell_id: int):
        row = self.server.gamedata.spells.get(spell_id)
        if row is None:
            return
        from .casting import E_APPLY_AURA, S_EFFECT
        idx = [i for i in range(3) if row[S_EFFECT + i] == E_APPLY_AURA]
        await self.server.auras.apply(s, spell_id, row, ("player", s), idx)

    async def remove_aura(self, s: "WorldSession", spell_id: int):
        for a in [a for a in self.server.auras.auras(s.player.guid) if a.spell == spell_id]:
            await self.server.auras.remove(s.player.guid, a)

    async def reward_marks(self, s: "WorldSession", count: int):
        items, inv = self.server.items, s.inventory
        await items.load_templates([WS_MARK])
        if WS_MARK not in items.templates:
            return
        if inv.can_store(WS_MARK, count):
            it = await inv.add(WS_MARK, count)
            if it:
                await inv.push_result(it, count, from_npc=False)
        else:
            await self.server.mail.send(0, s.player.guid, "Marques d'honneur du Goulet des Warsong",
                                        "Vos sacs étaient pleins : voici vos marques d'honneur.", item=(WS_MARK, count))
        log.info("%s recoit %d marque(s) d'honneur", s.player.name, count)

    async def close(self, bg: BattleGround):
        if bg not in self.battlegrounds:
            return
        self.battlegrounds.remove(bg)
        for guid in list(bg.invited):
            await self.drop_ticket(guid)
            s = self.server.world.sessions.get(guid)
            if s is not None:
                await self.send_status(s)
        for go in list(bg.dropped.values()):
            if go is not None:
                self.server.gameobjects.remove(go)
        if bg.inst.id in self.server.instances.instances:
            self.server.instances.destroy(bg.inst)
        log.info("Goulet des Warsong n.%d ferme", bg.client_id)

    # ------------------------------------------------------------------ chaque tour
    async def tick(self, now: float):
        if now - getattr(self, "_last", 0.0) < 0.5:
            return
        self._last = now
        for guid, t in list(self.tickets.items()):          # invitations sans reponse
            if t.status == STATUS_WAIT_JOIN and now >= t.invite_until:
                await self.drop_ticket(guid)
                s = self.server.world.sessions.get(guid)
                if s is not None:
                    await self.send_status(s)
                    log.info("%s n'a pas repondu a l'invitation : retire(e) de la file", s.player.name)
        for bg in list(self.battlegrounds):
            await bg.tick(now)
        for type_id, bracket in {(t.type_id, t.bracket) for t in self.tickets.values() if t.status == STATUS_WAIT_QUEUE}:
            await self.update_queue(type_id, bracket)

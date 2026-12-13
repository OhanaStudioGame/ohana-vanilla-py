"""
Le combat au corps a corps (etape 10) : attaque automatique, degats, mort, experience, niveaux.

LE COMBAT EST UNE HORLOGE
  Le serveur fait tourner une boucle toutes les 100 ms (CMaNGOS : la mise a jour du monde, ~50 ms).
  A chaque tour, il decompte le minuteur d'attaque de chaque combattant ; quand il arrive a zero
  et que la cible est a portee, un coup part, puis le minuteur repart a la vitesse de l'arme
  (UNIT_FIELD_BASEATTACKTIME, 2000 ms pour une arme de vitesse 2,00).

LES PAQUETS
  CMSG_ATTACKSWING (guid)        le joueur lance l'attaque automatique (clic droit sur un monstre)
  CMSG_ATTACKSTOP                il l'arrete
  SMSG_ATTACKSTART (2 guids)     « A attaque B » : le client lance l'animation de combat
  SMSG_ATTACKSTOP                fin de l'attaque (dernier champ = 1 si la cible est morte)
  SMSG_ATTACKERSTATEUPDATE       UN COUP : qui, qui, degats, touche/rate/critique... (chiffres qui sautent)
  SMSG_ATTACKSWING_NOTINRANGE    « Vous etes trop loin »
  SMSG_MONSTER_MOVE              le monstre court vers sa cible (ou rentre chez lui)
  SMSG_LOG_XPGAIN                « X meurt, vous gagnez 45 points d'experience »
  SMSG_LEVELUP_INFO              « Vous avez atteint le niveau 2 » + gains de vie et de caracteristiques
  CMSG_REPOP_REQUEST             le bouton « Liberer l'esprit » apres la mort

LA VIE N'EST QU'UN CHAMP : UNIT_FIELD_HEALTH. Le client dessine la barre de vie et, a 0, l'animation de mort.

Simplifications (pour l'instant) : pas d'esquive/parade/blocage, pas d'armure, les monstres
courent en ligne droite (pas de carte du terrain),
et a la mort on ressuscite sur place au lieu de courir en fantome jusqu'a son corps.
"""
from __future__ import annotations

import asyncio
import logging
import math
import random
import struct
import time
from typing import TYPE_CHECKING

from ..shared.bytebuf import PacketReader
from . import update_fields as F
from .opcodes import Opcode
from .update import pack_guid, values_update_packet

if TYPE_CHECKING:
    from .creatures import Creature
    from .session import WorldSession

log = logging.getLogger("world")

TICK = 0.1                         # secondes entre deux tours de la boucle
REGEN_INTERVAL = 2.0               # regeneration toutes les 2 secondes (comme le vrai jeu)
COMBAT_TIMEOUT = 5.0               # on sort du combat 5 s apres le dernier coup
ATTACK_DISTANCE = 5.0              # portee minimale de melee
BASE_MELEERANGE_OFFSET = 1.33      # portee = allonge de l'un + allonge de l'autre + 1,33
LEASH_DISTANCE = 40.0              # au-dela, le monstre abandonne et rentre chez lui
MAX_LEVEL = 60
BASE_RUN_SPEED = 7.0               # metres par seconde

HITINFO_NORMALSWING2, HITINFO_MISS, HITINFO_CRITICALHIT = 0x02, 0x10, 0x80
VICTIMSTATE_UNAFFECTED, VICTIMSTATE_NORMAL, VICTIMSTATE_EVADES = 0, 1, 6
CREATURE_TYPE_CRITTER = 8
MISS_CHANCE, CRIT_CHANCE = 0.05, 0.05
AGGRO_CHECK_INTERVAL = 0.5         # on cherche les monstres agressifs autour de chaque joueur 2 fois par seconde
MAX_CREATURE_ATTACK_RADIUS = 45.0
NO_AGGRO_UNIT_FLAGS = 0x00000002 | 0x00000100 | 0x02000000    # SPAWNING, IMMUNE_TO_PLAYER, UNINTERACTIBLE
CREATURE_EXTRA_FLAG_NO_AGGRO_ON_SIGHT = 0x02
NPC_FLAG_SPIRIT = 0x20 | 0x40                  # gardien / guide des esprits

_spline_id = 0


def distance(ax, ay, az, bx, by, bz) -> float:
    return math.sqrt((ax - bx) ** 2 + (ay - by) ** 2 + (az - bz) ** 2)


def melee_reach(a_values, b_values) -> float:
    return max(ATTACK_DISTANCE, a_values.get_float(F.UNIT_FIELD_COMBATREACH)
               + b_values.get_float(F.UNIT_FIELD_COMBATREACH) + BASE_MELEERANGE_OFFSET)


def attack_power(values, cls: int, level: int) -> int:
    """Puissance d'attaque de melee (formules du jeu 1.12 selon la classe)."""
    st, agi = values.get(F.UNIT_FIELD_STAT0), values.get(F.UNIT_FIELD_STAT0 + 1)
    if cls in (1, 2):                      # guerrier, paladin
        ap = st * 2 + level * 3 - 20
    elif cls in (3, 4):                    # chasseur, voleur
        ap = st + agi + level * 2 - 20
    elif cls == 7:                         # chaman
        ap = st * 2 + level * 2 - 20
    elif cls == 11:                        # druide
        ap = st * 2 - 20
    else:                                  # pretre, mage, demoniste
        ap = st - 10
    return max(0, ap)


def xp_gain(player_level: int, mob_level: int, template: dict) -> int:
    """MaNGOS::XP::Gain : base (niveau x 5 + 45), modifiee par l'ecart de niveau."""
    if template["CreatureType"] == CREATURE_TYPE_CRITTER:
        return 0
    base = player_level * 5 + 45
    if mob_level >= player_level:
        gain = base * (1 + 0.05 * min(4, mob_level - player_level))
    else:
        diff = player_level - mob_level
        if diff > gray_difference(player_level):
            return 0
        gain = base * (1 - diff / zero_difference(player_level))
    if template["Rank"] not in (0, 4):     # elite (4 = rare, pas elite)
        gain *= 2.5
    gain *= template.get("ExperienceMultiplier") or 1
    return int(round(gain))


def gray_difference(level: int) -> int:
    return {0: 4, 1: 4, 2: 5, 3: 5, 4: 6, 5: 6, 6: 7, 7: 7, 8: 8, 9: 9, 10: 10, 11: 11}.get(level // 5, 12)


def zero_difference(level: int) -> int:
    for limit, zd in ((8, 5), (10, 6), (12, 7), (16, 8), (20, 9), (30, 11), (40, 12), (45, 13), (50, 14),
                      (55, 15), (60, 16)):
        if level < limit:
            return zd
    return 17


def attacker_state_update(attacker: int, target: int, damage: int, hit_info: int, state: int) -> bytes:
    data = struct.pack("<I", hit_info) + pack_guid(attacker) + pack_guid(target)
    data += struct.pack("<IB", damage, 1)                                   # total, 1 ligne de degats
    data += struct.pack("<IfIIi", 0, float(damage), damage, 0, 0)           # physique, degats, absorbe, resiste
    data += struct.pack("<IIII", state, 0, 0, 0)                            # etat, ?, sort, bloque
    return data


def attack_stop(attacker: int, target: int, target_dead: bool) -> bytes:
    return pack_guid(attacker) + pack_guid(target) + struct.pack("<I", 1 if target_dead else 0)


def roll_hit(damage: int) -> tuple[int, int, int]:
    """(degats, hit_info, etat) : 5 % de rate, 5 % de critique (x2)."""
    r = random.random()
    if r < MISS_CHANCE:
        return 0, HITINFO_NORMALSWING2 | HITINFO_MISS, VICTIMSTATE_UNAFFECTED
    if r < MISS_CHANCE + CRIT_CHANCE:
        return damage * 2, HITINFO_NORMALSWING2 | HITINFO_CRITICALHIT, VICTIMSTATE_NORMAL
    return damage, HITINFO_NORMALSWING2, VICTIMSTATE_NORMAL


class CombatManager:
    def __init__(self, server):
        self.server = server
        self.active: set[int] = set()            # creatures en combat ou en mouvement
        self.dead: dict[int, float] = {}          # creature morte -> heure de reapparition
        self._task = None

    @property
    def world(self):
        return self.server.world

    @property
    def creatures(self):
        return self.server.world.creatures

    def start(self):
        self._task = asyncio.create_task(self.loop())

    async def loop(self):
        last = time.monotonic()
        while True:
            await asyncio.sleep(TICK)
            now = time.monotonic()
            dt, last = now - last, now
            try:
                await self.tick(now, dt)
            except Exception:
                log.exception("Erreur dans la boucle de combat")

    async def tick(self, now: float, dt: float):
        await self.server.auras.tick(now)                  # degats et soins periodiques, fin des buffs
        await self.server.groups.tick(now)                 # cadres de groupe des membres eloignes
        await self.server.gameobjects.tick(now)
        await self.server.group_loot.tick(now)
        await self.server.mail.tick(now)                   # lettres retardees qui arrivent
        await self.server.auctions.tick(now)
        await self.server.instances.tick(now)
        await self.server.duels.tick(now)
        await self.server.battlegrounds.tick(now)          # files d'attente, parties en cours                  # compte a rebours, joueurs qui s'eloignent du drapeau              # instances vides detruites, joueurs a renvoyer               # ventes terminees             # jets de des termines au bout d'une minute            # portes qui se referment, coffres qui reapparaissent
        for s in self.world.online():
            await self.player_tick(s, now, dt)
        for guid in list(self.active):
            c = self.creatures.by_guid.get(guid)
            if c is not None:
                await self.creature_tick(c, now, dt)
        for guid, when in list(self.dead.items()):
            if now >= when:
                del self.dead[guid]
                await self.respawn(self.creatures.by_guid[guid])

    # ------------------------------------------------------------------ outils
    def viewers(self, c: "Creature") -> list["WorldSession"]:
        return [s for s in self.world.online() if c.guid in s.visible_creatures]

    async def to_creature_viewers(self, c: "Creature", opcode: int, data: bytes):
        for s in self.viewers(c):
            await s.send(opcode, data)

    async def update_creature(self, c: "Creature", fields: list[int]):
        await self.to_creature_viewers(c, Opcode.SMSG_UPDATE_OBJECT, values_update_packet(c.guid, c.values, fields))

    async def update_player(self, s: "WorldSession", fields: list[int], public: list[int] = ()):
        pl = s.player
        await s.send(Opcode.SMSG_UPDATE_OBJECT, values_update_packet(pl.guid, pl.values, fields))
        if public:
            await self.world.send_to_viewers(s, Opcode.SMSG_UPDATE_OBJECT,
                                             values_update_packet(pl.guid, pl.values, list(public)))

    async def set_unit_flag(self, values, flag: int, on: bool) -> bool:
        old = values.get(F.UNIT_FIELD_FLAGS)
        new = (old | flag) if on else (old & ~flag)
        values.set_uint32(F.UNIT_FIELD_FLAGS, new)
        return new != old

    def creature_position(self, c: "Creature", now: float):
        """Position actuelle d'une creature qui se deplace (interpolation lineaire)."""
        if not c.move:
            return
        t0, x0, y0, z0, x1, y1, z1, dur = c.move
        frac = 1.0 if dur <= 0 else min(1.0, (now - t0) / dur)
        self.creatures.relocate(c, x0 + (x1 - x0) * frac, y0 + (y1 - y0) * frac, z0 + (z1 - z0) * frac)
        if frac >= 1.0:
            c.move = None

    async def move_creature(self, c: "Creature", dest: tuple, now: float, facing: int = 0):
        """SMSG_MONSTER_MOVE : depart, numero, type (0 normal / 3 regarder une cible), drapeaux, duree, points."""
        global _spline_id
        _spline_id += 1
        t = self.creatures.templates[c.entry]
        speed = BASE_RUN_SPEED * (t.get("SpeedRun") or 1.0)
        dist = distance(c.x, c.y, c.z, *dest)
        duration = dist / speed
        data = pack_guid(c.guid) + struct.pack("<fffI", c.x, c.y, c.z, _spline_id)
        flags = 0x100                                            # Runmode : il court
        if facing:
            data += struct.pack("<BQ", 3, facing)
            flags |= 0x20000                                     # Final_Target : finit tourne vers la cible
        else:
            data += struct.pack("<B", 0)
        data += struct.pack("<III", flags, int(duration * 1000), 1) + struct.pack("<fff", *dest)
        c.move = (now, c.x, c.y, c.z, dest[0], dest[1], dest[2], duration)
        await self.to_creature_viewers(c, Opcode.SMSG_MONSTER_MOVE, data)

    async def stop_creature(self, c: "Creature"):
        global _spline_id
        _spline_id += 1
        c.move = None
        await self.to_creature_viewers(c, Opcode.SMSG_MONSTER_MOVE,
                                       pack_guid(c.guid) + struct.pack("<fffIB", c.x, c.y, c.z, _spline_id, 1))

    # ------------------------------------------------------------------ paquets du joueur
    async def handle_attack_swing(self, s: "WorldSession", p: PacketReader):
        guid = p.uint64()
        target = self.attack_target(s, guid)
        if target is None or s.dead:
            await s.send(Opcode.SMSG_ATTACKSWING_CANT_ATTACK, b"")
            return
        from .mounts import dismount, is_mounted
        if is_mounted(s):                                   # on ne se bat pas a cheval
            await dismount(s)
        s.attacking, s.swing, s.notinrange = guid, 0.0, False
        await self.world.send_to_viewers(s, Opcode.SMSG_ATTACKSTART, struct.pack("<QQ", s.player.guid, guid),
                                         include_self=True)
        await self.enter_combat(s)
        log.info("%s attaque %s", s.player.name, self.unit_name(target, s))

    async def handle_attack_stop(self, s: "WorldSession", p: PacketReader):
        await self.stop_attack(s, dead=False)

    async def stop_attack(self, s: "WorldSession", dead: bool):
        if not s.attacking:
            return
        target, s.attacking = s.attacking, 0
        await self.world.send_to_viewers(s, Opcode.SMSG_ATTACKSTOP, attack_stop(s.player.guid, target, dead),
                                         include_self=True)

    async def enter_combat(self, s: "WorldSession"):
        s.combat_until = time.monotonic() + COMBAT_TIMEOUT
        if await self.set_unit_flag(s.player.values, F.UNIT_FLAG_IN_COMBAT, True):
            await self.update_player(s, [F.UNIT_FIELD_FLAGS], [F.UNIT_FIELD_FLAGS])

    def attack_target(self, s: "WorldSession", guid: int):
        """La cible d'une attaque : ("creature", c) ou ("player", autre session) si on a le droit de la frapper
        (etape 29 : un joueur seulement en duel avec nous), sinon None."""
        c = self.creatures.by_guid.get(guid)
        if c is not None:
            if c.dead or c.values is None or guid not in s.visible_creatures:
                return None
            return "creature", c
        other = self.world.sessions.get(guid)
        if other is None or other is s or other.dead or other.player is None or guid not in s.visible:
            return None
        if not self.server.duels.can_attack(s, other):
            return None
        return "player", other

    def unit_name(self, target: tuple, s: "WorldSession") -> str:
        return target[1].player.name if target[0] == "player" else self.creature_name(target[1], s)

    def creature_name(self, c: "Creature", s: "WorldSession") -> str:
        names = self.creatures.localized_names(c.entry, s.locale)
        return names[0] if names else str(c.entry)

    # ------------------------------------------------------------------ tour d'un joueur
    async def player_tick(self, s: "WorldSession", now: float, dt: float):
        if s.player is None or s.player.values is None:
            return
        if s.casting:
            from .casting import casting_tick
            await casting_tick(s, now)
        if s.trade is not None:
            from .trade import check_distance
            await check_distance(s)
        if not s.dead and s.attacking and not s.casting:      # on ne frappe pas pendant une incantation
            target = self.attack_target(s, s.attacking)
            if target is None:
                c = self.creatures.by_guid.get(s.attacking)
                await self.stop_attack(s, dead=bool(c and c.dead))
            else:
                s.swing -= dt * 1000
                if s.swing <= 0:
                    pl = s.player
                    o = target[1].player if target[0] == "player" else target[1]
                    if distance(pl.x, pl.y, pl.z, o.x, o.y, o.z) <= melee_reach(pl.values, o.values):
                        s.notinrange = False
                        s.swing = await self.player_hit(s, target)
                    elif not s.notinrange:
                        s.notinrange = True
                        await s.send(Opcode.SMSG_ATTACKSWING_NOTINRANGE, b"")
        # Sortie de combat
        in_combat = s.attacking or any(self.creatures.by_guid[g].target == s.player.guid for g in self.active
                                       if g in self.creatures.by_guid) \
            or self.server.duels.attacked_by_opponent(s)
        if in_combat:
            s.combat_until = now + COMBAT_TIMEOUT
        elif now > s.combat_until and s.player.values.get(F.UNIT_FIELD_FLAGS) & F.UNIT_FLAG_IN_COMBAT:
            await self.set_unit_flag(s.player.values, F.UNIT_FLAG_IN_COMBAT, False)
            await self.update_player(s, [F.UNIT_FIELD_FLAGS], [F.UNIT_FIELD_FLAGS])
        # Monstres agressifs a proximite
        if not s.dead and now >= s.aggro_at:
            s.aggro_at = now + AGGRO_CHECK_INTERVAL
            await self.check_aggro(s)
        # Regeneration toutes les 2 secondes
        if now >= s.regen_at:
            s.regen_at = now + REGEN_INTERVAL
            if not s.dead:
                await self.regenerate(s, now <= s.combat_until)

    def aggro_radius(self, c: "Creature", t: dict, player_level: int) -> float:
        """Unit::GetAttackDistance : portee de detection (~20 m) moins 1 m par niveau d'avance du joueur,
        plus 1 m par niveau de retard (25 au plus), jamais moins de 5 m."""
        detection = t.get("Detection") or 20
        diff = max(-25, player_level - c.values.get(F.UNIT_FIELD_LEVEL))
        return min(MAX_CREATURE_ATTACK_RADIUS, max(5.0, detection - diff))

    def can_aggro(self, c: "Creature", t: dict, s: "WorldSession") -> bool:
        if c.dead or c.evading or c.target or c.values is None:
            return False
        if t.get("Civilian") or (t["ExtraFlags"] or 0) & CREATURE_EXTRA_FLAG_NO_AGGRO_ON_SIGHT:
            return False
        if (t.get("NpcFlags") or 0) & NPC_FLAG_SPIRIT:          # gardiens des esprits des champs de bataille
            return False
        if c.values.get(F.UNIT_FIELD_FLAGS) & NO_AGGRO_UNIT_FLAGS:
            return False
        return self.server.gamedata.is_hostile(c.values.get(F.UNIT_FIELD_FACTIONTEMPLATE),
                                               s.player.values.get(F.UNIT_FIELD_FACTIONTEMPLATE))

    async def check_aggro(self, s: "WorldSession"):
        """Un monstre HOSTILE (FactionTemplate.dbc) attaque le joueur qui entre dans son rayon d'aggro."""
        pl = s.player
        for guid in list(s.visible_creatures):
            c = self.creatures.by_guid.get(guid)
            if c is None or c.values is None:
                continue
            dist = distance(c.x, c.y, c.z, pl.x, pl.y, pl.z)
            if dist > MAX_CREATURE_ATTACK_RADIUS or abs(c.z - pl.z) > 10:
                continue
            t = self.creatures.templates.get(c.entry)
            if t and self.can_aggro(c, t, s) and dist <= self.aggro_radius(c, t, pl.level):
                log.info("%s attaque %s (a %.1f m)", self.creature_name(c, s), pl.name, dist)
                await self.aggro(c, s)
                await self.enter_combat(s)

    async def regenerate(self, s: "WorldSession", in_combat: bool):
        v, fields, public = s.player.values, [], []
        spirit = v.get(F.UNIT_FIELD_STAT0 + 4)
        hp, max_hp = v.get(F.UNIT_FIELD_HEALTH), v.get(F.UNIT_FIELD_MAXHEALTH)
        if not in_combat and hp < max_hp:
            v.set_uint32(F.UNIT_FIELD_HEALTH, min(max_hp, hp + max(1, int(spirit * 0.5 + 2))))
            fields.append(F.UNIT_FIELD_HEALTH)
            public.append(F.UNIT_FIELD_HEALTH)
        mana, max_mana = v.get(F.UNIT_FIELD_POWER1), v.get(F.UNIT_FIELD_MAXPOWER1)
        if mana < max_mana:
            v.set_uint32(F.UNIT_FIELD_POWER1, min(max_mana, mana + int(spirit / 5 + 15)))
            fields.append(F.UNIT_FIELD_POWER1)
        energy, max_energy = v.get(F.UNIT_FIELD_POWER4), v.get(F.UNIT_FIELD_MAXPOWER4)
        if energy < max_energy:
            v.set_uint32(F.UNIT_FIELD_POWER4, min(max_energy, energy + 20))
            fields.append(F.UNIT_FIELD_POWER4)
        rage = v.get(F.UNIT_FIELD_POWER2)
        if rage and not in_combat:                              # la rage retombe hors combat
            v.set_uint32(F.UNIT_FIELD_POWER2, max(0, rage - 20))
            fields.append(F.UNIT_FIELD_POWER2)
        if fields:
            await self.update_player(s, fields, public)

    async def add_rage(self, s: "WorldSession", damage: int, dealt: bool):
        """Rage du guerrier : formule de 1.12 (stockee x10)."""
        v = s.player.values
        if not v.get(F.UNIT_FIELD_MAXPOWER2) or damage <= 0:
            return
        level = s.player.level
        c = 0.0091107836 * level * level + 3.225598133 * level + 4.2652911
        gain = damage / c * (7.5 if dealt else 2.5) * 10
        v.set_uint32(F.UNIT_FIELD_POWER2, min(v.get(F.UNIT_FIELD_MAXPOWER2), v.get(F.UNIT_FIELD_POWER2) + int(gain)))
        await self.update_player(s, [F.UNIT_FIELD_POWER2])

    # ------------------------------------------------------------------ le joueur frappe
    def weapon(self, s: "WorldSession") -> tuple[int, int, int]:
        """(degats min, max, vitesse en ms) de l'arme en main droite, ou des poings."""
        it = s.inventory.items.get(15)
        if it is not None:
            t = self.server.items.templates.get(it.entry)
            if t and t["class"] == 2 and t["dmg_max1"]:
                return int(t["dmg_min1"]), int(t["dmg_max1"]), t["delay"] or 2000
        return 1, 2, 2000

    async def player_hit(self, s: "WorldSession", target: tuple) -> float:
        """Un coup d'arme de l'attaque automatique, sur une creature ou un joueur (duel)."""
        pl = s.player
        kind, c = target
        evading = kind == "creature" and c.evading
        mn, mx, speed = self.weapon(s)
        if pl.values.get(F.UNIT_FIELD_BASEATTACKTIME) != speed:
            pl.values.set_uint32(F.UNIT_FIELD_BASEATTACKTIME, speed)
            await self.update_player(s, [F.UNIT_FIELD_BASEATTACKTIME])
        if s.next_swing:                       # Frappe heroique, Attaque du raptor... remplacent ce coup
            from .casting import cast_on_next_swing
            if await cast_on_next_swing(s, target):
                return speed
        bonus = attack_power(pl.values, pl.cls, pl.level) / 14 * speed / 1000
        damage, hit_info, state = roll_hit(max(1, int(random.uniform(mn, mx) + bonus)))
        if evading:
            damage, hit_info, state = 0, HITINFO_NORMALSWING2, VICTIMSTATE_EVADES
        victim_guid = c.player.guid if kind == "player" else c.guid
        data = attacker_state_update(pl.guid, victim_guid, damage, hit_info, state)
        if kind == "player":
            await self.world.send_to_viewers(c, Opcode.SMSG_ATTACKERSTATEUPDATE, data, include_self=True)
        else:
            await self.to_creature_viewers(c, Opcode.SMSG_ATTACKERSTATEUPDATE, data)
        await self.enter_combat(s)
        if evading:
            return speed
        await self.damage_unit(s, target, damage)
        if damage:
            await self.add_rage(s, damage, dealt=True)
        return speed

    async def damage_unit(self, s: "WorldSession", target: tuple, damage: int):
        """Degats d'un joueur (coup ou sort) sur une creature ou sur un autre joueur."""
        if target[0] == "player":
            await self.damage_player(target[1], damage, attacker=s)
        elif target[0] == "creature":
            await self.damage_creature(s, target[1], damage)

    async def damage_player(self, victim: "WorldSession", damage: int, attacker: "WorldSession | None" = None,
                            killer: "Creature | None" = None):
        """Degats subis par un joueur. En duel, le coup qui devrait tuer laisse 1 point de vie : duel perdu."""
        if victim.dead or victim.player is None:
            return
        if attacker is not None and not self.server.duels.can_attack(attacker, victim):
            return                                          # plus en duel (coup ou tic arrive trop tard)
        v = victim.player.values
        if attacker is not None:
            await self.enter_combat(victim)
        if damage <= 0:
            return
        health = max(0, v.get(F.UNIT_FIELD_HEALTH) - damage)
        duels = self.server.duels
        lost_duel = health == 0 and attacker is not None and duels.dueling(attacker, victim)
        v.set_uint32(F.UNIT_FIELD_HEALTH, 1 if lost_duel else health)
        await self.update_player(victim, [F.UNIT_FIELD_HEALTH], [F.UNIT_FIELD_HEALTH])
        await self.add_rage(victim, damage, dealt=False)
        if lost_duel:
            await duels.defeated(victim)
        elif health == 0:
            await self.player_die(victim, killer if killer is not None else attacker)

    async def damage_creature(self, s: "WorldSession", c: "Creature", damage: int):
        """Degats d'un joueur sur une creature (coup ou sort) : aggro, vie, mort."""
        if c.dead or c.evading:
            return
        await self.aggro(c, s)
        if damage <= 0:
            return
        c.tapper = c.tapper or s.player.guid
        health = max(0, c.values.get(F.UNIT_FIELD_HEALTH) - damage)
        c.values.set_uint32(F.UNIT_FIELD_HEALTH, health)
        await self.update_creature(c, [F.UNIT_FIELD_HEALTH])
        if health == 0:
            await self.creature_die(c, s)

    async def heal_player(self, target: "WorldSession", amount: int) -> int:
        v = target.player.values
        hp, max_hp = v.get(F.UNIT_FIELD_HEALTH), v.get(F.UNIT_FIELD_MAXHEALTH)
        if target.dead or hp >= max_hp:
            return 0
        v.set_uint32(F.UNIT_FIELD_HEALTH, min(max_hp, hp + amount))
        await self.update_player(target, [F.UNIT_FIELD_HEALTH], [F.UNIT_FIELD_HEALTH])
        return min(max_hp, hp + amount) - hp

    # ------------------------------------------------------------------ la creature
    async def aggro(self, c: "Creature", s: "WorldSession"):
        """La creature prend le joueur pour cible (si elle n'en a pas deja une)."""
        if c.dead or c.evading or c.target:
            return
        c.home = c.home or (c.x, c.y, c.z, c.o)
        c.target, c.swing = s.player.guid, 500.0
        c.values.set_uint64(F.UNIT_FIELD_TARGET, s.player.guid)
        await self.set_unit_flag(c.values, F.UNIT_FLAG_IN_COMBAT, True)
        await self.update_creature(c, [F.UNIT_FIELD_TARGET, F.UNIT_FIELD_TARGET + 1, F.UNIT_FIELD_FLAGS])
        await self.to_creature_viewers(c, Opcode.SMSG_ATTACKSTART, struct.pack("<QQ", c.guid, s.player.guid))
        self.active.add(c.guid)

    async def creature_tick(self, c: "Creature", now: float, dt: float):
        self.creature_position(c, now)
        if c.dead:
            return
        if c.evading:
            if c.move is None:                                     # arrive chez lui
                c.evading = False
                self.active.discard(c.guid)
            return
        s = self.world.sessions.get(c.target)
        if s is None or s.dead or (s.player.map, s.player.instance) != (c.map, c.instance):
            await self.evade(c, now)
            return
        pl = s.player
        home = c.home or (c.x, c.y, c.z)
        if distance(c.x, c.y, c.z, *home[:3]) > LEASH_DISTANCE:
            await self.evade(c, now)
            return
        reach = melee_reach(c.values, pl.values)
        dist = distance(c.x, c.y, c.z, pl.x, pl.y, pl.z)
        if dist <= reach:
            if c.move:
                await self.stop_creature(c)
            c.swing -= dt * 1000
            if c.swing <= 0:
                c.swing = await self.creature_hit(c, s)
        else:
            # Poursuite : on court jusqu'a un peu moins que la portee, en ligne droite
            if c.move is None or c.last_dest is None or distance(*c.last_dest, pl.x, pl.y, pl.z) > 1.0:
                stop = max(0.5, reach * 0.6)
                k = max(0.0, (dist - stop) / dist)
                dest = (c.x + (pl.x - c.x) * k, c.y + (pl.y - c.y) * k, pl.z)
                c.last_dest = (pl.x, pl.y, pl.z)
                await self.move_creature(c, dest, now, facing=pl.guid)

    async def creature_hit(self, c: "Creature", s: "WorldSession") -> float:
        t = self.creatures.templates[c.entry]
        speed = t["MeleeBaseAttackTime"] or 2000
        base = random.uniform(t["MinMeleeDmg"], t["MaxMeleeDmg"]) * (t["DamageMultiplier"] or 1)
        base += (t["MeleeAttackPower"] or 0) / 14 * speed / 1000
        damage, hit_info, state = roll_hit(max(1, int(base)))
        await self.to_creature_viewers(c, Opcode.SMSG_ATTACKERSTATEUPDATE,
                                       attacker_state_update(c.guid, s.player.guid, damage, hit_info, state))
        if damage:
            await self.damage_player(s, damage, killer=c)
        return speed

    async def evade(self, c: "Creature", now: float):
        """Le monstre abandonne : il rentre chez lui et recupere toute sa vie."""
        target, c.target = c.target, 0
        c.evading, c.tapper = True, 0
        c.values.set_uint32(F.UNIT_FIELD_HEALTH, c.values.get(F.UNIT_FIELD_MAXHEALTH))
        c.values.set_uint64(F.UNIT_FIELD_TARGET, 0)
        await self.set_unit_flag(c.values, F.UNIT_FLAG_IN_COMBAT, False)
        await self.update_creature(c, [F.UNIT_FIELD_HEALTH, F.UNIT_FIELD_TARGET, F.UNIT_FIELD_TARGET + 1,
                                       F.UNIT_FIELD_FLAGS])
        await self.to_creature_viewers(c, Opcode.SMSG_ATTACKSTOP, attack_stop(c.guid, target, False))
        home = c.home or (c.x, c.y, c.z, c.o)
        if distance(c.x, c.y, c.z, *home[:3]) > 0.5:
            await self.move_creature(c, home[:3], now)
        else:
            c.move = None

    async def creature_die(self, c: "Creature", killer: "WorldSession"):
        c.dead, c.target, c.evading, c.move = True, 0, False, None
        c.values.set_uint32(F.UNIT_FIELD_HEALTH, 0)
        c.values.set_uint64(F.UNIT_FIELD_TARGET, 0)
        c.values.set_uint32(F.UNIT_NPC_FLAGS, 0)
        await self.set_unit_flag(c.values, F.UNIT_FLAG_IN_COMBAT, False)
        await self.update_creature(c, [F.UNIT_FIELD_TARGET, F.UNIT_FIELD_TARGET + 1, F.UNIT_FIELD_FLAGS,
                                       F.UNIT_NPC_FLAGS])
        await self.server.auras.clear(c.guid)              # les debuffs disparaissent avec la vie
        from .casting import add_combo_points
        for s in self.world.online():
            if s.combo_target == c.guid:
                await add_combo_points(s, 0, 0)
        for s in self.world.online():                      # tous ceux qui l'attaquaient s'arretent
            if s.attacking == c.guid:
                await self.stop_attack(s, dead=True)
        self.active.discard(c.guid)
        self.dead[c.guid] = time.monotonic() + c.spawntime
        log.info("%s tue %s (reapparition dans %d s)", killer.player.name, self.creature_name(c, killer), c.spawntime)
        tapper = self.world.sessions.get(c.tapper) or killer
        t = self.creatures.templates[c.entry]
        near = self.server.groups.members_near(tapper, c)   # seul : [tapper] ; en groupe : les membres proches
        for m in near:
            await m.quests.on_kill(c.entry, c.guid)        # « Kobold vermine tue : 3/10 »
        from .loot import on_creature_death
        await on_creature_death(tapper, c, near)
        await self.reward_xp(near, c, t)

    async def reward_xp(self, near: list, c: "Creature", t: dict):
        """Group::RewardGroupAtKill : l'experience du membre non gris le plus haut, partagee selon les niveaux."""
        from .groups import xp_group_rate
        mob_level = c.values.get(F.UNIT_FIELD_LEVEL)
        alive = [m for m in near if not m.dead]
        if not alive:
            return
        if len(alive) == 1:
            m = alive[0]
            await self.give_xp(m, xp_gain(m.player.level, mob_level, t), c.guid)
            return
        sum_level = sum(m.player.level for m in alive)
        top = max(m.player.level for m in alive)
        not_gray = [m for m in alive if xp_gain(m.player.level, mob_level, t) > 0]
        if not not_gray:
            return
        best = max(not_gray, key=lambda m: m.player.level)
        xp, rate = xp_gain(best.player.level, mob_level, t), xp_group_rate(len(alive))
        for m in alive:
            if m.player.level > best.player.level:
                continue
            share = xp * rate * m.player.level / sum_level
            if best.player.level != top:                 # le plus haut niveau est gris : moitie
                share = share * 0.5 + 1
            await self.give_xp(m, int(round(share)), c.guid, rate)

    async def respawn(self, c: "Creature"):
        """Le corps disparait et une creature neuve reapparait a sa place (avec un niveau retire au hasard)."""
        home = c.home or (c.x, c.y, c.z, c.o)
        c.dead, c.tapper, c.move, c.last_dest, c.loot = False, 0, None, None, None
        self.creatures.relocate(c, *home[:3])
        c.o = home[3]
        c.values = self.creatures.build_values(c, self.server.gamedata)
        for s in self.viewers(c):
            s.visible_creatures.discard(c.guid)
            await s.send(Opcode.SMSG_DESTROY_OBJECT, struct.pack("<Q", c.guid))
            await self.world.update_creature_visibility(s)

    # ------------------------------------------------------------------ mort du joueur
    async def player_die(self, s: "WorldSession", killer):
        """Mort d'un joueur. `killer` : la creature, ou la session du joueur qui l'a tue."""
        await self.server.duels.interrupt(s)                # tue par autre chose que son adversaire
        s.dead = True
        await self.server.battlegrounds.on_death(s, killer)  # scores, drapeau lache
        from .trade import cancel
        await cancel(s)                                     # un mort n'echange pas
        await self.stop_attack(s, dead=False)
        from .casting import interrupt
        await interrupt(s)
        await self.server.auras.clear(s.player.guid)
        s.next_swing = 0
        who = killer.player.name if hasattr(killer, "player") else self.creature_name(killer, s) if killer else "?"
        log.info("%s est tue(e) par %s", s.player.name, who)
        now = time.monotonic()
        for guid in list(self.active):
            c = self.creatures.by_guid.get(guid)
            if c and c.target == s.player.guid:
                await self.evade(c, now)

    async def handle_repop_request(self, s: "WorldSession", p: PacketReader):
        """« Liberer l'esprit » : version simplifiee, on ressuscite sur place avec la moitie de sa vie."""
        if not s.dead:
            return
        if await self.server.battlegrounds.on_repop(s):    # champ de bataille : le gardien des esprits
            return
        s.dead = False
        v = s.player.values
        v.set_uint32(F.UNIT_FIELD_HEALTH, max(1, v.get(F.UNIT_FIELD_MAXHEALTH) // 2))
        v.set_uint32(F.UNIT_FIELD_POWER1, v.get(F.UNIT_FIELD_MAXPOWER1) // 2)
        await self.update_player(s, [F.UNIT_FIELD_HEALTH, F.UNIT_FIELD_POWER1], [F.UNIT_FIELD_HEALTH])
        log.info("%s ressuscite", s.player.name)

    # ------------------------------------------------------------------ experience et niveaux
    async def give_xp(self, s: "WorldSession", xp: int, victim: int = 0, group_rate: float = 1.0):
        pl = s.player
        if xp <= 0 or pl.level >= MAX_LEVEL:
            return
        data = struct.pack("<QIB", victim, xp, 0 if victim else 1)
        if victim:
            data += struct.pack("<If", xp, group_rate)
        await s.send(Opcode.SMSG_LOG_XPGAIN, data)
        total = pl.values.get(F.PLAYER_XP) + xp
        while pl.level < MAX_LEVEL and total >= pl.values.get(F.PLAYER_NEXT_LEVEL_XP):
            total -= pl.values.get(F.PLAYER_NEXT_LEVEL_XP)
            await self.set_level(s, pl.level + 1)
        if pl.level >= MAX_LEVEL:
            total = 0
        pl.values.set_uint32(F.PLAYER_XP, total)
        await self.update_player(s, [F.PLAYER_XP])
        await self.server.chars.set_level_xp(pl.guid, pl.level, total)

    async def set_level(self, s: "WorldSession", level: int):
        """Nouveau niveau : statistiques, vie et mana recalculees (et remplies), competences d'armes relevees."""
        from .player import build_player_values
        pl = s.player
        old_level, old = pl.level, pl.values
        pl.level = level
        new = await build_player_values(pl, self.server.gamedata, self.server.world_db)
        stats = [F.UNIT_FIELD_STAT0 + i for i in range(5)]
        fields = [F.UNIT_FIELD_LEVEL, F.UNIT_FIELD_HEALTH, F.UNIT_FIELD_MAXHEALTH, F.UNIT_FIELD_POWER1,
                  F.UNIT_FIELD_MAXPOWER1, F.UNIT_FIELD_BASE_HEALTH, F.UNIT_FIELD_BASE_MANA,
                  F.PLAYER_NEXT_LEVEL_XP] + stats
        data = struct.pack("<II", level, new.get(F.UNIT_FIELD_MAXHEALTH) - old.get(F.UNIT_FIELD_MAXHEALTH))
        data += struct.pack("<5I", (new.get(F.UNIT_FIELD_MAXPOWER1) - old.get(F.UNIT_FIELD_MAXPOWER1)) & 0xFFFFFFFF,
                            0, 0, 0, 0)
        data += struct.pack("<5I", *[(new.get(f) - old.get(f)) & 0xFFFFFFFF for f in stats])
        if level > old_level:
            await s.send(Opcode.SMSG_LEVELUP_INFO, data)
        for f in fields:
            old.set_uint32(f, new.get(f))
        from .talents import free_points
        old.set_uint32(F.PLAYER_CHARACTER_POINTS1, free_points(s))         # points de talent libres
        fields.append(F.PLAYER_CHARACTER_POINTS1)
        # Les competences qui suivent le niveau (armes, defense) : maximum = niveau x 5
        for i, (skill_id, step, value, maximum) in enumerate(s.skills):
            if maximum == old_level * 5 and maximum > 1:
                maximum = level * 5
                value = min(value, maximum)
                s.skills[i] = (skill_id, step, value, maximum)
                old.set_uint32(F.PLAYER_SKILL_INFO_1_1 + 3 * i + 1, value | (maximum << 16))
                fields.append(F.PLAYER_SKILL_INFO_1_1 + 3 * i + 1)
        await self.update_player(s, fields, [F.UNIT_FIELD_LEVEL, F.UNIT_FIELD_HEALTH, F.UNIT_FIELD_MAXHEALTH])
        await self.server.chars.set_level_xp(pl.guid, level, pl.values.get(F.PLAYER_XP))
        log.info("\x1b[93m%s passe niveau %d\x1b[0m", pl.name, level)
        await s.quests.refresh_givers()                  # de nouvelles quetes deviennent accessibles


async def command_level(s: "WorldSession", args: list[str]):
    """.niveau <n> : change le niveau du personnage (pour tester)."""
    from . import chat
    try:
        level = max(1, min(MAX_LEVEL, int(args[0])))
    except (IndexError, ValueError):
        await chat.system_message(s, "Utilisation : .niveau <1-60>")
        return
    s.player.values.set_uint32(F.PLAYER_XP, 0)
    await s.server.combat.set_level(s, level)
    await s.server.combat.update_player(s, [F.PLAYER_XP])
    await chat.system_message(s, "Niveau %d." % level)

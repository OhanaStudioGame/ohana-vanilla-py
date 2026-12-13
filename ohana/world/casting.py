"""
Lancer des sorts (etape 15).

TOUT EST DANS Spell.dbc (22 357 sorts). Les colonnes utiles ici :
   1 ecole (0 physique, 1 sacre, 2 feu, 3 nature, 4 givre, 5 ombre, 6 arcanes)
   6/7 attributs (ex. 0x4 = « au prochain coup » comme Frappe heroique)
  18 temps d'incantation (SpellCastTimes.dbc)      19/20 recharge du sort / de sa categorie
  30 duree (SpellDuration.dbc)                      31/32 type de puissance (0 mana, 1 rage, 3 energie) et cout
  36 portee (SpellRange.dbc)                        61-63 les 3 EFFETS du sort
  64-66 des (de 1 a N)   76-78 points de base    -> valeur = base + 1d(N), ex. Boule de feu 13 + 1d9 = 14 a 22
  82-84 cible de chaque effet (1 soi, 6 ennemi, 21 ami)      91-93 type d'aura (effet 6)
  94-96 intervalle des degats periodiques           112-114 bonus par point de combo
  157/158 temps de recharge global (1,5 s)

LE PARCOURS D'UN SORT
  CMSG_CAST_SPELL (sort, cibles)
    -> SMSG_CAST_RESULT est TOUJOURS envoye : statut 2 + raison si echec, statut 0 si le sort part
    -> verifications : connu, pas en recharge, assez de mana/rage/energie, cible valide et a portee
    -> refus : SMSG_CAST_RESULT avec la raison (le client affiche « Pas assez de mana », « Hors de portee »...)
    -> temps d'incantation : SMSG_SPELL_START (la barre d'incantation) ; bouger = interrompu (SMSG_SPELL_FAILURE)
    -> SMSG_SPELL_GO (l'animation part), puis les EFFETS :
         2  degats d'ecole       -> SMSG_SPELLNONMELEEDAMAGELOG (« Votre Boule de feu inflige 18 a ... »)
         10 soins                -> SMSG_SPELLHEALLOG
         6  aura (buff/debuff)   -> champs UNIT_FIELD_AURA* (l'icone) + degats/soins periodiques (SMSG_PERIODICAURALOG)
         17/58/121/31 degats d'arme (Attaque pernicieuse, Frappe heroique...)   80 points de combo

Simplifications : pas de bonus de degats des sorts, pas de resistances, les auras de caracteristiques
(Robustesse, Armure de givre...) s'affichent mais ne changent pas encore les chiffres ; pas de formes
(ours, chat), pas de camouflage reel, pas d'invocations, pas de sorts lances par les monstres.
"""
from __future__ import annotations

import logging
import random
import struct
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..shared.bytebuf import PacketReader
from . import update_fields as F
from .combat import distance, melee_reach, roll_hit
from .creatures import LOCALE_INDEX
from .opcodes import Opcode
from .update import pack_guid, values_update_packet

if TYPE_CHECKING:
    from .session import WorldSession

log = logging.getLogger("world")

# Colonnes de Spell.dbc
S_SCHOOL, S_CATEGORY, S_ATTR, S_ATTR_EX = 1, 2, 6, 7
S_CAST_TIME, S_RECOVERY, S_CAT_RECOVERY = 18, 19, 20
S_MAX_LEVEL, S_BASE_LEVEL, S_DURATION = 27, 28, 30
S_POWER_TYPE, S_POWER_COST, S_RANGE = 31, 32, 36
S_EFFECT, S_DIE, S_REAL_PER_LEVEL, S_BASE_POINTS = 61, 64, 73, 76
S_TARGET_A, S_AURA, S_AMPLITUDE, S_PER_COMBO = 82, 91, 94, 112
S_GCD_CATEGORY, S_GCD = 157, 158
S_MISC = 106

SPELL_ATTR_ON_NEXT_SWING = 0x04 | 0x400
SPELL_ATTR_PASSIVE = 0x40
SPELL_ATTR_EX_REQ_COMBO_POINTS = 0x00100000 | 0x00400000
SPELL_ATTR_NO_AURA_CANCEL = 0x80000000
SPELL_ATTR_CANT_USED_IN_COMBAT = 0x10000000

# Effets
E_SCHOOL_DAMAGE, E_DUMMY, E_TELEPORT, E_APPLY_AURA, E_HEAL = 2, 3, 5, 6, 10
E_WEAPON_DAMAGE_NOSCHOOL, E_WEAPON_PERCENT, E_WEAPON_DAMAGE = 17, 31, 58
E_SCRIPT, E_ATTACK, E_ADD_COMBO, E_NORMALIZED_WEAPON = 77, 78, 80, 121
E_OPEN_LOCK = 33
E_DUEL = 83                                  # « Duel » (sort 7266) : plante le drapeau, envoie la demande
WEAPON_EFFECTS = (E_WEAPON_DAMAGE_NOSCHOOL, E_WEAPON_PERCENT, E_WEAPON_DAMAGE, E_NORMALIZED_WEAPON)
# Auras periodiques
A_PERIODIC_DAMAGE, A_PERIODIC_HEAL = 3, 8
A_MOD_REGEN, A_MOD_POWER_REGEN = 84, 85     # manger / boire : vie ou mana toutes les 5 secondes
AURA_INTERRUPT_NOT_SEATED = 0x40000         # s'arrete si on se leve (manger, boire)
S_AURA_INTERRUPT = 22
# Cibles
T_SELF = (0, 1)
T_ENEMY = (6, 25, 53)
T_FRIEND = (21, 57)

POWER_FIELD = {0: F.UNIT_FIELD_POWER1, 1: F.UNIT_FIELD_POWER2, 3: F.UNIT_FIELD_POWER4}
POWER_MAX_FIELD = {0: F.UNIT_FIELD_MAXPOWER1, 1: F.UNIT_FIELD_MAXPOWER2, 3: F.UNIT_FIELD_MAXPOWER4}

# SpellCastResult (le client a les messages en francais)
SPELL_FAILED_BAD_TARGETS, SPELL_FAILED_CASTER_DEAD, SPELL_FAILED_ERROR = 0x0A, 0x13, 0x1C
SPELL_FAILED_INTERRUPTED, SPELL_FAILED_NOT_KNOWN, SPELL_FAILED_NOT_READY = 0x23, 0x38, 0x3C
SPELL_FAILED_NO_COMBO_POINTS, SPELL_FAILED_NO_POWER, SPELL_FAILED_OUT_OF_RANGE = 0x46, 0x4D, 0x59
SPELL_FAILED_SPELL_IN_PROGRESS, SPELL_FAILED_TARGETS_DEAD, SPELL_FAILED_TARGET_FRIENDLY = 0x61, 0x65, 0x6B
SPELL_FAILED_BAD_IMPLICIT_TARGETS = 0x09
SPELL_FAILED_AFFECTING_COMBAT = 0x00
SPELL_FAILED_NO_DUELING, SPELL_FAILED_TARGET_DUELING = 0x47, 0x68

TARGET_FLAG_UNIT = 0x0002
TARGET_FLAG_OBJECT, TARGET_FLAG_LOCKED = 0x0800, 0x4000
SPELL_CRIT_CHANCE = 0.05
MAX_COMBO_POINTS = 5
NORMALIZED_SPEED = {15: 1.7}               # dagues ; armes a 2 mains 3,3 ; autres 2,4
TWO_HANDED_SUBCLASSES = (1, 5, 6, 8, 10)

_cast_counter = 0


@dataclass
class Cast:
    spell: int
    target: tuple                           # ("creature", c) / ("player", session)
    end: float
    pos: tuple
    item: object = None                     # objet utilise (Pierre de foyer, nourriture...) ou None


# ---------------------------------------------------------------------- petits outils
def spell_row(s: "WorldSession", sid: int):
    return s.server.gamedata.spells.get(sid)


def name(s: "WorldSession", sid: int) -> str:
    from .spells import spell_name
    return spell_name(s.server.gamedata, sid, LOCALE_INDEX.get(s.locale, 0))


def signed(v: int) -> int:
    return v - (1 << 32) if v & 0x80000000 else v


def as_float(v: int) -> float:
    return struct.unpack("<f", struct.pack("<I", v))[0]


def effect_value(row, i: int, level: int) -> int:
    """Valeur d'un effet : points de base + 1d(des), + points par niveau (comme Unit::CalculateSpellEffectValue)."""
    base = signed(row[S_BASE_POINTS + i])
    die = signed(row[S_DIE + i])
    value = base + (random.randint(1, die) if die > 1 else die)
    per_level = as_float(row[S_REAL_PER_LEVEL + i])
    if per_level:
        lvl = min(level, row[S_MAX_LEVEL] or level) - row[S_BASE_LEVEL]
        value += int(max(0, lvl) * per_level)
    return value


def cast_time(s: "WorldSession", row) -> int:
    ct = s.server.gamedata.spell_cast_times
    return max(0, ct.int(row[S_CAST_TIME], 1)) if row[S_CAST_TIME] in ct else 0


def max_range(s: "WorldSession", row) -> float:
    r = s.server.gamedata.spell_ranges
    return r.float(row[S_RANGE], 2) if row[S_RANGE] in r else 0.0


def duration_ms(s: "WorldSession", row) -> int:
    d = s.server.gamedata.spell_durations
    return d.int(row[S_DURATION], 1) if row[S_DURATION] in d else 0


def power_cost(row) -> tuple[int, int]:
    return row[S_POWER_TYPE], row[S_POWER_COST]


def is_hostile_spell(row) -> bool:
    return any(row[S_EFFECT + i] and row[S_TARGET_A + i] in T_ENEMY for i in range(3))


def targets_block(target_guid: int) -> bytes:
    if target_guid and (target_guid >> 48) == 0xF110:              # un gameobject (coffre, plante...)
        return struct.pack("<H", TARGET_FLAG_OBJECT) + pack_guid(target_guid)
    if target_guid:
        return struct.pack("<H", TARGET_FLAG_UNIT) + pack_guid(target_guid)
    return struct.pack("<H", 0)


async def cast_result(s: "WorldSession", sid: int, error: int):
    await s.send(Opcode.SMSG_CAST_RESULT, struct.pack("<IBB", sid, 2, error))


# ---------------------------------------------------------------------- unites (joueur ou creature)
def unit_guid(target: tuple) -> int:
    kind, obj = target
    return obj.player.guid if kind == "player" else obj.guid


def unit_values(target: tuple):
    kind, obj = target
    return obj.player.values if kind == "player" else obj.values


def unit_alive(target: tuple) -> bool:
    kind, obj = target
    if kind == "gameobject":
        return obj.spawned
    return (not obj.dead) if kind == "creature" else (not obj.dead and obj.player is not None)


def unit_pos(target: tuple) -> tuple:
    kind, obj = target
    o = obj.player if kind == "player" else obj
    return o.x, o.y, o.z


async def send_around(s: "WorldSession", target: tuple, opcode: int, data: bytes):
    kind, obj = target
    if kind == "player":
        await s.server.world.send_to_viewers(obj, opcode, data, include_self=True)
    else:
        await s.server.combat.to_creature_viewers(obj, opcode, data)


async def update_unit(s: "WorldSession", target: tuple, fields: list[int]):
    kind, obj = target
    if kind == "player":
        await s.server.combat.update_player(obj, fields, fields)
    else:
        await s.server.combat.update_creature(obj, fields)


# ---------------------------------------------------------------------- CMSG_CAST_SPELL
async def handle_cast_spell(s: "WorldSession", p: PacketReader):
    sid = p.uint32()
    mask = p.uint16() if p.remaining() >= 2 else 0
    target_guid = go_guid = 0
    if mask & (TARGET_FLAG_UNIT | 0x80 | 0x10000):
        target_guid = p.packed_guid()
    if mask & (TARGET_FLAG_OBJECT | TARGET_FLAG_LOCKED):          # « Ouverture », « Cueillette » sur un objet
        go_guid = p.packed_guid()
    error = await start_cast(s, sid, target_guid, go_guid=go_guid)
    if error:
        await cast_result(s, sid, error)
        log.info("%s : %s refuse (raison 0x%02X)", s.player.name, name(s, sid), error)


def resolve_target(s: "WorldSession", row, target_guid: int):
    """La cible du sort selon ses effets : un ennemi, un allie (joueur), ou soi-meme. -> (cible, erreur)."""
    me = ("player", s)
    if is_hostile_spell(row):
        other = s.server.world.sessions.get(target_guid)
        if other is not None and other.player is not None:          # un joueur : seulement en duel (etape 29)
            if other is s or target_guid not in s.visible:
                return None, SPELL_FAILED_BAD_TARGETS
            if other.dead:
                return None, SPELL_FAILED_TARGETS_DEAD
            if not s.server.duels.can_attack(s, other):
                return None, SPELL_FAILED_TARGET_FRIENDLY
            return ("player", other), 0
        c = s.server.world.creatures.by_guid.get(target_guid)
        if c is None or target_guid not in s.visible_creatures or c.values is None:
            return None, SPELL_FAILED_BAD_IMPLICIT_TARGETS
        if c.dead:
            return None, SPELL_FAILED_TARGETS_DEAD
        gd = s.server.gamedata
        if gd.is_friendly(s.player.values.get(F.UNIT_FIELD_FACTIONTEMPLATE), c.values.get(F.UNIT_FIELD_FACTIONTEMPLATE)):
            return None, SPELL_FAILED_TARGET_FRIENDLY
        return ("creature", c), 0
    if any(row[S_TARGET_A + i] in T_FRIEND for i in range(3) if row[S_EFFECT + i]):
        other = s.server.world.sessions.get(target_guid)
        if other is not None and other.player is not None and other is not s \
                and not s.server.duels.can_attack(s, other):       # pas de soin sur son adversaire : sur soi
            return ("player", other), 0
    return me, 0


def in_range(s: "WorldSession", row, target: tuple) -> bool:
    if target == ("player", s):
        return True
    pl = s.player
    if target[0] == "gameobject":
        return distance(pl.x, pl.y, pl.z, *unit_pos(target)) <= max(max_range(s, row), 5.0) + 2.0
    dist = distance(pl.x, pl.y, pl.z, *unit_pos(target))
    rng = max_range(s, row)
    if rng <= 5.0:                                          # sorts de melee : portee de melee
        return dist <= melee_reach(pl.values, unit_values(target)) + 0.5
    return dist <= rng + 2.0


async def start_cast(s: "WorldSession", sid: int, target_guid: int, item=None, go_guid: int = 0) -> int:
    row = spell_row(s, sid)
    if row is None or (item is None and sid not in s.known_spells):     # un objet lance son propre sort
        return SPELL_FAILED_NOT_KNOWN
    if s.dead:
        return SPELL_FAILED_CASTER_DEAD
    if row[S_ATTR] & SPELL_ATTR_PASSIVE:
        return SPELL_FAILED_ERROR
    if s.casting:
        return SPELL_FAILED_SPELL_IN_PROGRESS
    combat = s.server.combat
    # Monture : reutiliser une monture fait descendre ; tout autre sort aussi (on descend, puis on lance)
    from . import mounts
    if mounts.is_mounted(s):
        if mounts.is_mount_spell(row):
            await mounts.dismount(s)
            await s.send(Opcode.SMSG_CAST_RESULT, struct.pack("<IB", sid, 0))
            return 0
        await mounts.dismount(s)
    if row[S_ATTR] & SPELL_ATTR_CANT_USED_IN_COMBAT and s.player.values.get(F.UNIT_FIELD_FLAGS) & F.UNIT_FLAG_IN_COMBAT:
        await cast_result(s, sid, SPELL_FAILED_AFFECTING_COMBAT)     # « Impossible en combat » (code 0 :
        return 0                                                      # on l'envoie nous-memes)
    # « Attaque » : c'est l'attaque automatique
    if row[S_EFFECT] == E_ATTACK:
        await combat.handle_attack_swing(s, PacketReader(struct.pack("<Q", target_guid)))
        return 0
    now = time.monotonic()
    if s.cooldowns.get(sid, 0) > now or (row[S_CATEGORY] and s.category_cooldowns.get(row[S_CATEGORY], 0) > now):
        return SPELL_FAILED_NOT_READY
    if row[S_GCD] and s.gcd_until > now:
        return SPELL_FAILED_NOT_READY
    if go_guid:                                             # sort lance sur un gameobject (serrure)
        go = s.server.gameobjects.usable(s, go_guid)
        if go is None:
            return SPELL_FAILED_BAD_TARGETS
        target, error = ("gameobject", go), 0
        for i in range(3):
            if row[S_EFFECT + i] == E_OPEN_LOCK:
                if go.loot is not None and go.looter not in (0, s.player.guid):
                    return 0x15                             # SPELL_FAILED_CHEST_IN_USE
                error = s.server.gameobjects.check_lock(s, go, row[S_MISC + i])
    elif any(row[S_EFFECT + i] == E_DUEL for i in range(3)):
        target, error = s.server.duels.check_request(s, target_guid)
    else:
        target, error = resolve_target(s, row, target_guid)
    if error:
        return error
    if not unit_alive(target):
        return SPELL_FAILED_TARGETS_DEAD
    if not in_range(s, row, target):
        return SPELL_FAILED_OUT_OF_RANGE
    ptype, cost = power_cost(row)
    if cost and s.player.values.get(POWER_FIELD.get(ptype, F.UNIT_FIELD_POWER1)) < cost:
        return SPELL_FAILED_NO_POWER
    if row[S_ATTR_EX] & SPELL_ATTR_EX_REQ_COMBO_POINTS and (not s.combo_points or s.combo_target != unit_guid(target)):
        return SPELL_FAILED_NO_COMBO_POINTS

    # Frappe heroique, Attaque du raptor : le sort remplace le prochain coup de l'attaque automatique
    if row[S_ATTR] & SPELL_ATTR_ON_NEXT_SWING:
        s.next_swing = sid
        if target[0] in ("creature", "player") and target[1] is not s and s.attacking != unit_guid(target):
            await combat.handle_attack_swing(s, PacketReader(struct.pack("<Q", unit_guid(target))))
        log.info("%s prepare %s pour le prochain coup", s.player.name, name(s, sid))
        return 0

    if row[S_GCD]:
        s.gcd_until = now + row[S_GCD] / 1000
    ct = cast_time(s, row)
    if ct > 0:
        # La barre d'incantation : SMSG_SPELL_START a tous ceux qui nous voient
        pl = s.player
        data = pack_guid(item.guid if item else pl.guid) + pack_guid(pl.guid) + struct.pack("<IHI", sid, 0x02, ct)
        data += targets_block(unit_guid(target) if target[0] != "player" or target[1] is not s else 0)
        await s.server.world.send_to_viewers(s, Opcode.SMSG_SPELL_START, data, include_self=True)
        s.casting = Cast(sid, target, now + ct / 1000, (pl.x, pl.y, pl.z), item)
        log.info("%s incante %s (%.1f s)", pl.name, name(s, sid), ct / 1000)
        return 0
    await finish_cast(s, sid, target, item)
    return 0


# ---------------------------------------------------------------------- utiliser un objet
async def handle_use_item(s: "WorldSession", p: PacketReader):
    """CMSG_USE_ITEM : sac, case, numero du sort de l'objet (0-4), puis les cibles comme CMSG_CAST_SPELL.
    L'objet lance le sort de sa colonne spellid_N si spelltrigger_N = 0 (« Utiliser : »)."""
    from .items import position
    bag, slot, index = p.uint8(), p.uint8(), p.uint8()
    mask = p.uint16() if p.remaining() >= 2 else 0
    target_guid = p.packed_guid() if mask & (TARGET_FLAG_UNIT | 0x80 | 0x10000) else 0
    it = s.inventory.items.get(position(bag, slot)) if bag == 255 or 19 <= bag <= 22 else None
    t = s.server.items.templates.get(it.entry) if it else None
    if t is None or index > 4:
        return
    sid = t["spellid_%d" % (index + 1)]
    if not sid or t["spelltrigger_%d" % (index + 1)] != 0:
        return
    from .equipment import EQUIP_ERR_CANT_EQUIP_LEVEL_I, EQUIP_ERR_CANT_EQUIP_SKILL, send_error
    if t["RequiredLevel"] > s.player.level:
        await send_error(s, EQUIP_ERR_CANT_EQUIP_LEVEL_I, it, None, t["RequiredLevel"])
        return
    if t["RequiredSkill"] and not any(sk[0] == t["RequiredSkill"] and sk[2] >= t["RequiredSkillRank"]
                                      for sk in s.skills):           # brides : Monte 75
        await send_error(s, EQUIP_ERR_CANT_EQUIP_SKILL, it, None)
        return
    error = await start_cast(s, sid, target_guid, item=it)
    if error:
        await cast_result(s, sid, error)
        log.info("%s : %s (objet %d) refuse (raison 0x%02X)", s.player.name, name(s, sid), it.entry, error)


async def consume_charge(s: "WorldSession", item, sid: int):
    """Nourriture, potions... : charges negatives = l'objet est consomme a l'utilisation."""
    if item is None or s.inventory.items.get(item.slot) is not item:
        return
    t = s.server.items.templates[item.entry]
    for i in range(1, 6):
        if t["spellid_%d" % i] == sid and t["spellcharges_%d" % i] < 0:
            await s.inventory.remove(item, 1 if item.count > 1 else None)
            await s.quests.on_items_changed()
            return


async def teleport_home(s: "WorldSession"):
    """Pierre de foyer : retour au point de foyer (ici le point de depart de la race), meme depuis un donjon
    ou un autre continent (teleportation lointaine, etape 28)."""
    map_id, _zone, x, y, z = s.bind
    await s.server.instances.teleport(s, map_id, x, y, z, s.player.o)


# ---------------------------------------------------------------------- fin d'incantation
async def casting_tick(s: "WorldSession", now: float):
    """Appele par la boucle du combat : fin d'incantation, ou interruption si on a bouge."""
    cast = s.casting
    if cast is None:
        return
    pl = s.player
    if distance(pl.x, pl.y, pl.z, *cast.pos) > 0.3 or s.dead:
        await interrupt(s)
        return
    if now >= cast.end:
        s.casting = None
        row = spell_row(s, cast.spell)
        if not unit_alive(cast.target):
            await cast_result(s, cast.spell, SPELL_FAILED_TARGETS_DEAD)
            return
        if cast.target[0] == "player" and cast.target[1] is not s and is_hostile_spell(row) \
                and not s.server.duels.can_attack(s, cast.target[1]):      # le duel s'est termine entre-temps
            await cast_result(s, cast.spell, SPELL_FAILED_TARGET_FRIENDLY)
            return
        if not in_range(s, row, cast.target):
            await cast_result(s, cast.spell, SPELL_FAILED_OUT_OF_RANGE)
            return
        ptype, cost = power_cost(row)
        if cost and pl.values.get(POWER_FIELD.get(ptype, F.UNIT_FIELD_POWER1)) < cost:
            await cast_result(s, cast.spell, SPELL_FAILED_NO_POWER)
            return
        await finish_cast(s, cast.spell, cast.target, cast.item)


async def interrupt(s: "WorldSession", reason: int = SPELL_FAILED_INTERRUPTED):
    cast, s.casting = s.casting, None
    if cast is None:
        return
    pl = s.player
    await s.server.world.send_to_viewers(s, Opcode.SMSG_SPELL_FAILURE,
                                         pack_guid(pl.guid) + struct.pack("<IB", cast.spell, reason), include_self=True)
    await s.server.world.send_to_viewers(s, Opcode.SMSG_SPELL_FAILED_OTHER, struct.pack("<QI", pl.guid, cast.spell))
    await cast_result(s, cast.spell, reason)
    log.info("%s : incantation de %s interrompue", pl.name, name(s, cast.spell))


async def handle_cancel_cast(s: "WorldSession", p: PacketReader):
    sid = p.uint32()
    if s.casting and s.casting.spell == sid:
        await interrupt(s)


async def pay_and_cooldown(s: "WorldSession", sid: int, row):
    pl = s.player
    ptype, cost = power_cost(row)
    if cost:
        f = POWER_FIELD.get(ptype, F.UNIT_FIELD_POWER1)
        pl.values.set_uint32(f, max(0, pl.values.get(f) - cost))
        await s.server.combat.update_player(s, [f])
    now = time.monotonic()
    if row[S_RECOVERY]:
        s.cooldowns[sid] = now + row[S_RECOVERY] / 1000
    if row[S_CATEGORY] and row[S_CAT_RECOVERY]:
        s.category_cooldowns[row[S_CATEGORY]] = now + row[S_CAT_RECOVERY] / 1000


async def send_spell_go(s: "WorldSession", sid: int, target: tuple, item=None):
    pl = s.player
    # D'abord la confirmation au lanceur : SMSG_CAST_RESULT avec le statut 0 (« reussi »).
    # Le client 1.12 l'attend pour sortir de l'etat « en train d'incanter » (sinon la barre reste bloquee).
    await s.send(Opcode.SMSG_CAST_RESULT, struct.pack("<IB", sid, 0))
    tg = unit_guid(target)
    data = pack_guid(item.guid if item else pl.guid) + pack_guid(pl.guid) + struct.pack("<IH", sid, 0x100)
    data += struct.pack("<BQB", 1, tg, 0)                              # 1 cible touchee, 0 ratee
    data += targets_block(tg if target[1] is not s else 0)
    await s.server.world.send_to_viewers(s, Opcode.SMSG_SPELL_GO, data, include_self=True)


async def finish_cast(s: "WorldSession", sid: int, target: tuple, item=None):
    row = spell_row(s, sid)
    await pay_and_cooldown(s, sid, row)
    await send_spell_go(s, sid, target, item)
    log.info("%s lance %s", s.player.name, name(s, sid))
    await apply_effects(s, sid, row, target)
    await consume_charge(s, item, sid)


# ---------------------------------------------------------------------- les effets
async def apply_effects(s: "WorldSession", sid: int, row, target: tuple, weapon_swing: bool = False):
    pl = s.player
    combat = s.server.combat
    me = ("player", s)
    combo = s.combo_points if row[S_ATTR_EX] & SPELL_ATTR_EX_REQ_COMBO_POINTS else 0
    aura_effects: dict[str, list[int]] = {}
    weapon_bonus, weapon_pct, has_weapon, combo_gain = 0, 100, False, 0
    for i in range(3):
        effect = row[S_EFFECT + i]
        if not effect:
            continue
        tgt = me if row[S_TARGET_A + i] in T_SELF else target
        value = effect_value(row, i, pl.level) + int(as_float(row[S_PER_COMBO + i]) * combo)
        hostile = tgt[0] == "creature" or (tgt[0] == "player" and tgt[1] is not s)
        if effect == E_SCHOOL_DAMAGE and (tgt[0] == "creature" or (hostile and is_hostile_spell(row))):
            await spell_damage(s, sid, row, tgt, value)
        elif effect == E_HEAL or (effect == E_SCRIPT and row[S_TARGET_A + i] in T_FRIEND):
            await spell_heal(s, sid, tgt, value)
        elif effect == E_APPLY_AURA:
            aura_effects.setdefault("self" if tgt == me else "target", []).append(i)
        elif effect in WEAPON_EFFECTS:
            has_weapon = True
            if effect == E_WEAPON_PERCENT:
                weapon_pct = value
            else:
                weapon_bonus += value
        elif effect == E_TELEPORT:
            await teleport_home(s)
        elif effect == E_OPEN_LOCK and tgt[0] == "gameobject":
            await s.server.gameobjects.open(s, tgt[1], row[S_MISC + i])
        elif effect == E_DUEL and tgt[0] == "player":
            await s.server.duels.request(s, tgt[1], row[S_MISC + i])
        elif effect == E_ADD_COMBO and hostile:
            combo_gain = max(1, value)                      # donne apres le coup, s'il touche
        elif effect not in (E_DUMMY, E_SCRIPT):
            log.info("   effet %d de %s : pas encore gere", effect, name(s, sid))
    hit = True
    enemy = target[0] == "creature" or (target[0] == "player" and target[1] is not s and is_hostile_spell(row)
                                        and not any(row[S_EFFECT + i] == E_DUEL for i in range(3)))
    if has_weapon and enemy:
        hit = await weapon_damage(s, sid, target, weapon_bonus, weapon_pct)
    if combo_gain and hit and unit_alive(target):
        await add_combo_points(s, unit_guid(target), combo_gain)
    if combo:
        await add_combo_points(s, 0, 0)                     # coup de grace : les points de combo sont depenses
    for who, idx in aura_effects.items():
        tgt = me if who == "self" else target
        if unit_alive(tgt):
            await s.server.auras.apply(s, sid, row, tgt, idx)
    if enemy and unit_alive(target):
        await combat.enter_combat(s)


async def spell_damage(s: "WorldSession", sid: int, row, target: tuple, amount: int):
    crit = random.random() < SPELL_CRIT_CHANCE
    if crit:
        amount = int(amount * 1.5)
    if target[0] == "creature" and target[1].evading:
        amount = 0
    await send_damage_log(s, sid, row[S_SCHOOL], unit_guid(target), amount, crit)
    await s.server.combat.damage_unit(s, target, amount)


async def send_damage_log(s: "WorldSession", sid: int, school: int, target_guid: int, amount: int, crit: bool,
                          attacker: int = 0):
    data = pack_guid(target_guid) + pack_guid(attacker or s.player.guid)
    data += struct.pack("<IIBIiBBII", sid, amount, school, 0, 0, 0, 0, 0, 0x2 if crit else 0) + b"\x00"
    c = s.server.world.creatures.by_guid.get(target_guid)
    victim = s.server.world.sessions.get(target_guid)
    if c is not None:
        await s.server.combat.to_creature_viewers(c, Opcode.SMSG_SPELLNONMELEEDAMAGELOG, data)
    elif victim is not None and victim is not s:                    # un joueur (duel) : ceux qui le voient
        await s.server.world.send_to_viewers(victim, Opcode.SMSG_SPELLNONMELEEDAMAGELOG, data, include_self=True)
    else:
        await s.send(Opcode.SMSG_SPELLNONMELEEDAMAGELOG, data)


async def spell_heal(s: "WorldSession", sid: int, target: tuple, amount: int):
    if target[0] != "player":
        return
    crit = random.random() < SPELL_CRIT_CHANCE
    if crit:
        amount = int(amount * 1.5)
    other = target[1]
    await s.server.combat.heal_player(other, amount)
    data = pack_guid(other.player.guid) + pack_guid(s.player.guid) + struct.pack("<IIB", sid, amount, 1 if crit else 0)
    await s.server.world.send_to_viewers(other, Opcode.SMSG_SPELLHEALLOG, data, include_self=True)


def weapon_speed_and_damage(s: "WorldSession", normalized: bool) -> tuple[int, int, float]:
    combat = s.server.combat
    mn, mx, speed = combat.weapon(s)
    if normalized:
        it = s.inventory.items.get(15)
        t = s.server.items.templates.get(it.entry) if it else None
        if t and t["class"] == 2:
            speed = NORMALIZED_SPEED.get(t["subclass"], 3.3 if t["subclass"] in TWO_HANDED_SUBCLASSES else 2.4) * 1000
        else:
            speed = 2400
    return mn, mx, speed


async def weapon_damage(s: "WorldSession", sid: int, target: tuple, bonus: int, pct: int) -> bool:
    """Attaque pernicieuse & co : degats de l'arme + puissance d'attaque + bonus du sort."""
    from .combat import attack_power
    pl = s.player
    row = spell_row(s, sid)
    normalized = any(row[S_EFFECT + i] == E_NORMALIZED_WEAPON for i in range(3))
    mn, mx, speed = weapon_speed_and_damage(s, normalized)
    base = random.uniform(mn, mx) + attack_power(pl.values, pl.cls, pl.level) / 14 * speed / 1000
    amount = max(1, int(base * pct / 100 + bonus))
    amount, hit_info, _state = roll_hit(amount)
    crit = bool(hit_info & 0x80)
    if target[0] == "creature" and target[1].evading:
        amount = 0
    await send_damage_log(s, sid, 0, unit_guid(target), amount, crit)
    await s.server.combat.damage_unit(s, target, amount)
    return amount > 0


async def cast_on_next_swing(s: "WorldSession", target: tuple) -> bool:
    """Appele par le combat au moment du coup : si on a assez de rage, le sort remplace le coup."""
    sid, s.next_swing = s.next_swing, 0
    row = spell_row(s, sid)
    ptype, cost = power_cost(row)
    if cost and s.player.values.get(POWER_FIELD.get(ptype, F.UNIT_FIELD_POWER1)) < cost:
        return False
    await pay_and_cooldown(s, sid, row)
    await send_spell_go(s, sid, target)
    log.info("%s : %s au lieu du coup normal", s.player.name, name(s, sid))
    await apply_effects(s, sid, row, target, weapon_swing=True)
    return True


# ---------------------------------------------------------------------- points de combo
async def add_combo_points(s: "WorldSession", target_guid: int, count: int):
    """Les points de combo sont sur le JOUEUR : PLAYER_FIELD_COMBO_TARGET + octet 1 de PLAYER_FIELD_BYTES."""
    pl = s.player
    if count == 0 or target_guid != s.combo_target:
        s.combo_points = 0
    s.combo_target = target_guid
    s.combo_points = min(MAX_COMBO_POINTS, s.combo_points + count)
    if not target_guid:
        s.combo_points = 0
    v = pl.values
    v.set_uint64(F.PLAYER_FIELD_COMBO_TARGET, s.combo_target)
    v.set_uint32(F.PLAYER_FIELD_BYTES, (v.get(F.PLAYER_FIELD_BYTES) & ~0xFF00) | (s.combo_points << 8))
    await s.send(Opcode.SMSG_UPDATE_OBJECT, values_update_packet(
        pl.guid, v, [F.PLAYER_FIELD_COMBO_TARGET, F.PLAYER_FIELD_COMBO_TARGET + 1, F.PLAYER_FIELD_BYTES]))


# ---------------------------------------------------------------------- les auras
@dataclass
class Aura:
    spell: int
    caster: int                           # guid du lanceur
    slot: int
    expires: float | None                 # None = permanente
    periodic: list = field(default_factory=list)    # [type d'aura, valeur, intervalle en s, prochain tic]
    positive: bool = True
    interrupt: int = 0                    # AuraInterruptFlags : quand l'aura s'arrete d'elle-meme
    statics: list = field(default_factory=list)     # [(type d'aura, valeur, valeur divers)] : monture, vitesse...


class AuraManager:
    """Les buffs et debuffs de tous les joueurs et creatures. Une aura = une icone + des effets dans le temps."""

    def __init__(self, server):
        self.server = server
        self.by_unit: dict[int, tuple[tuple, list[Aura]]] = {}

    def auras(self, guid: int) -> list[Aura]:
        return self.by_unit.get(guid, (None, []))[1]

    async def apply(self, s: "WorldSession", sid: int, row, target: tuple, idx: list[int]):
        guid = unit_guid(target)
        # positive : un buff (icone en haut) ; negative : un debuff (sur une creature, ou un adversaire en duel)
        positive = target[0] == "player" and (target[1] is s or not is_hostile_spell(row))
        entry = self.by_unit.setdefault(guid, (target, []))
        auras = entry[1]
        dur = duration_ms(s, row)
        now = time.monotonic()
        old = next((a for a in auras if a.spell == sid and a.caster == s.player.guid), None)
        if old is None:
            used = {a.slot for a in auras}
            slots = range(0, 32) if positive else range(32, 48)
            slot = next((x for x in slots if x not in used), None)
            if slot is None:
                return
            old = Aura(sid, s.player.guid, slot, None, positive=positive, interrupt=row[S_AURA_INTERRUPT])
            auras.append(old)
        old.expires = now + dur / 1000 if dur > 0 else None
        old.periodic = []
        from .mounts import STATIC_AURAS, on_aura_change
        old.statics = [(row[S_AURA + i], effect_value(row, i, s.player.level), row[S_MISC + i])
                       for i in idx if row[S_AURA + i] in STATIC_AURAS]
        for i in idx:
            aura_type, amp = row[S_AURA + i], row[S_AMPLITUDE + i]
            if aura_type in (A_MOD_REGEN, A_MOD_POWER_REGEN) and not amp:
                amp = 5000                                    # manger / boire : un tic toutes les 5 secondes
            if aura_type in (A_PERIODIC_DAMAGE, A_PERIODIC_HEAL, A_MOD_REGEN, A_MOD_POWER_REGEN) and amp:
                old.periodic.append([aura_type, effect_value(row, i, s.player.level), amp / 1000, now + amp / 1000, i])
        await self.write(target, old, True, s.player.level, row)
        if target[0] == "player" and old.statics:
            await on_aura_change(target[1], old, True)
        if target[0] == "player" and dur > 0:
            await target[1].send(Opcode.SMSG_UPDATE_AURA_DURATION, struct.pack("<BI", old.slot, dur))
        log.info("   aura %s sur %s (%s)", name(s, sid), guid & 0xFFFFFF, "%d s" % (dur // 1000) if dur > 0 else "permanente")

    async def write(self, target: tuple, aura: Aura, on: bool, level: int = 0, row=None):
        """Les 4 champs d'une aura : numero du sort, drapeaux (4 bits), niveau, charges."""
        v = unit_values(target)
        slot = aura.slot
        v.set_uint32(F.UNIT_FIELD_AURA + slot, aura.spell if on else 0)
        fi, shift = F.UNIT_FIELD_AURAFLAGS + slot // 8, (slot % 8) * 4
        flags = 0
        if on:
            flags = (0x01 if aura.positive and not (row[S_ATTR] & SPELL_ATTR_NO_AURA_CANCEL) else 0) | \
                    (0x04 if aura.positive else 0x08)
        v.set_uint32(fi, (v.get(fi) & ~(0xF << shift)) | (flags << shift))
        li, lshift = F.UNIT_FIELD_AURALEVELS + slot // 4, (slot % 4) * 8
        v.set_uint32(li, (v.get(li) & ~(0xFF << lshift)) | ((min(level, 255) if on else 0) << lshift))
        ai = F.UNIT_FIELD_AURAAPPLICATIONS + slot // 4
        v.set_uint32(ai, v.get(ai) & ~(0xFF << lshift))
        s = target[1] if target[0] == "player" else None
        server = self.server
        fields = [F.UNIT_FIELD_AURA + slot, fi, li, ai]
        if s is not None:
            await server.combat.update_player(s, fields, fields)
        else:
            await server.combat.update_creature(target[1], fields)

    async def remove(self, guid: int, aura: Aura):
        entry = self.by_unit.get(guid)
        if entry is None or aura not in entry[1]:
            return
        entry[1].remove(aura)
        await self.write(entry[0], aura, False)
        if entry[0][0] == "player" and aura.statics and entry[0][1].player is not None:
            from .mounts import on_aura_change
            await on_aura_change(entry[0][1], aura, False)

    async def clear(self, guid: int):
        entry = self.by_unit.pop(guid, None)
        if entry:
            for a in entry[1]:
                await self.write(entry[0], a, False)
            if entry[0][0] == "player" and entry[0][1].player is not None and any(a.statics for a in entry[1]):
                from .mounts import on_aura_change
                for a in entry[1]:
                    if a.statics:
                        await on_aura_change(entry[0][1], a, False)

    async def tick(self, now: float):
        for guid, (target, auras) in list(self.by_unit.items()):
            if not unit_alive(target):
                continue
            for a in list(auras):
                for pe in a.periodic:
                    if now >= pe[3]:
                        pe[3] += pe[2]
                        await self.periodic(target, a, pe)
                        if not unit_alive(target):
                            break
                if a.expires is not None and now >= a.expires and a in auras:
                    await self.remove(guid, a)

    async def periodic(self, target: tuple, aura: Aura, pe: list):
        """Un tic de degats (Boule de feu, Corruption...) ou de soins dans le temps."""
        server = self.server
        caster = server.world.sessions.get(aura.caster)
        aura_type, amount = pe[0], pe[1]
        tg = unit_guid(target)
        data = pack_guid(tg) + pack_guid(aura.caster) + struct.pack("<III", aura.spell, 1, aura_type)
        if aura_type == A_PERIODIC_DAMAGE:
            row = server.gamedata.spells.get(aura.spell)
            data += struct.pack("<IIIi", amount, row[S_SCHOOL], 0, 0)
        else:
            data += struct.pack("<I", amount)
        if aura_type in (A_MOD_REGEN, A_MOD_POWER_REGEN):          # manger / boire : pas de message
            if target[0] == "player":
                await self.regen(target[1], aura_type, amount)
            return
        if target[0] == "creature":
            await server.combat.to_creature_viewers(target[1], Opcode.SMSG_PERIODICAURALOG, data)
            if aura_type == A_PERIODIC_DAMAGE and caster is not None:
                await server.combat.damage_creature(caster, target[1], amount)
        else:
            await server.world.send_to_viewers(target[1], Opcode.SMSG_PERIODICAURALOG, data, include_self=True)
            if aura_type == A_PERIODIC_HEAL:
                await server.combat.heal_player(target[1], amount)
            elif aura_type == A_PERIODIC_DAMAGE:                    # un poison, une Corruption en duel
                await server.combat.damage_player(target[1], amount, attacker=caster)


    async def regen(self, s: "WorldSession", aura_type: int, amount: int):
        v = s.player.values
        if aura_type == A_MOD_REGEN:
            await self.server.combat.heal_player(s, amount)
        elif v.get(F.UNIT_FIELD_MAXPOWER1):
            v.set_uint32(F.UNIT_FIELD_POWER1, min(v.get(F.UNIT_FIELD_MAXPOWER1), v.get(F.UNIT_FIELD_POWER1) + amount))
            await self.server.combat.update_player(s, [F.UNIT_FIELD_POWER1])

    async def interrupt(self, guid: int, flag: int):
        """Retire les auras qui s'arretent sur cet evenement (ex. se lever arrete de manger)."""
        for a in [a for a in self.auras(guid) if a.interrupt & flag]:
            await self.remove(guid, a)


async def handle_cancel_aura(s: "WorldSession", p: PacketReader):
    """Clic droit sur un buff : on l'enleve (seulement les auras positives)."""
    sid = p.uint32()
    aura = next((a for a in s.server.auras.auras(s.player.guid) if a.spell == sid and a.positive), None)
    if aura:
        await s.server.auras.remove(s.player.guid, aura)

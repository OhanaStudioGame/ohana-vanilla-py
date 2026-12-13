"""
Les montures et la vitesse de deplacement (etape 18).

UNE MONTURE, C'EST UNE AURA
  « Cheval bai » (458) : effet 1 = aura 78 SPELL_AURA_MOUNTED, valeur divers = une creature (284, « Riding Horse
  (Brown) ») dont on prend le modele ; effet 2 = aura 32 MOD_INCREASE_MOUNTED_SPEED, +60 % (+100 % en epique).
  Etre monte = deux champs : UNIT_FIELD_MOUNTDISPLAYID (le modele du cheval) et le drapeau UNIT_FLAG_MOUNT.
  Le client dessine le cheval sous le personnage et joue l'animation de monte tout seul.

LA VITESSE, C'EST LE SERVEUR QUI LA DECIDE
  Le client ne change pas sa vitesse de lui-meme : le serveur lui envoie SMSG_FORCE_RUN_SPEED_CHANGE (guid,
  compteur, vitesse) et le client repond CMSG_FORCE_RUN_SPEED_CHANGE_ACK. Les autres joueurs recoivent
  MSG_MOVE_SET_RUN_SPEED pour nous voir courir a la bonne allure. Vitesse de course de base : 7 m/s.
  Unit::UpdateSpeed : monte = le plus gros bonus de monture ; a pied = le plus gros bonus de vitesse (Sprint...) ;
  puis le plus fort ralentissement.

LES REGLES
  - pas de monture en combat (attribut 0x10000000 du sort : « Impossible en combat ») ;
  - les brides demandent la competence Monte (762) a 75 et le niveau 40 : la competence s'apprend chez le
    maitre des montures de sa race (sort 33388, effet 118 SKILL) ;
  - on descend de monture : clic droit sur le buff, en lancant un autre sort, en attaquant, en entrant dans
    l'eau (interruption 0x80 de l'aura), en mourant, ou en reutilisant la bride.
"""
from __future__ import annotations

import logging
import struct
from typing import TYPE_CHECKING

from .update import pack_guid
from . import update_fields as F
from .opcodes import Opcode

if TYPE_CHECKING:
    from .session import WorldSession

log = logging.getLogger("world")

A_MOD_INCREASE_SPEED, A_MOD_MOUNTED_SPEED, A_MOD_DECREASE_SPEED, A_MOUNTED = 31, 32, 33, 78
STATIC_AURAS = (A_MOD_INCREASE_SPEED, A_MOD_MOUNTED_SPEED, A_MOD_DECREASE_SPEED, A_MOUNTED)
BASE_RUN_SPEED = 7.0
UNIT_FLAG_MOUNT = 0x2000
AURA_INTERRUPT_NOT_ABOVEWATER = 0x80          # entrer dans l'eau fait descendre de monture
MOVEFLAG_SWIMMING = 0x00200000
E_SKILL = 118
SKILL_STEP = 75                               # Monte : 75 par palier (apprenti 75, compagnon 150)


def is_mounted(s: "WorldSession") -> bool:
    return bool(s.player.values.get(F.UNIT_FIELD_MOUNTDISPLAYID))


def is_mount_spell(row) -> bool:
    from .casting import S_AURA, S_EFFECT, E_APPLY_AURA
    return any(row[S_EFFECT + i] == E_APPLY_AURA and row[S_AURA + i] == A_MOUNTED for i in range(3))


async def dismount(s: "WorldSession"):
    """Retire les auras de monture (le reste suit : modele, drapeau, vitesse)."""
    auras = s.server.auras
    for a in [a for a in auras.auras(s.player.guid) if any(st[0] == A_MOUNTED for st in a.statics)]:
        await auras.remove(s.player.guid, a)


async def on_aura_change(s: "WorldSession", aura, on: bool):
    """Appele par l'AuraManager quand une aura « fixe » (monture, vitesse) arrive ou s'en va."""
    for aura_type, _value, misc in aura.statics:
        if aura_type == A_MOUNTED:
            await set_mount(s, misc if on else 0)
    await update_speed(s)


async def set_mount(s: "WorldSession", creature_entry: int):
    pl = s.player
    display = 0
    if creature_entry:
        creatures = s.server.world.creatures
        await creatures.load_templates({creature_entry})
        t = creatures.templates.get(creature_entry)
        display = next((t["DisplayId%d" % i] for i in range(1, 5) if t and t["DisplayId%d" % i]), 0)
        if not display:
            log.info("%s : modele introuvable pour la monture %d", pl.name, creature_entry)
            return
    v = pl.values
    v.set_uint32(F.UNIT_FIELD_MOUNTDISPLAYID, display)
    flags = v.get(F.UNIT_FIELD_FLAGS)
    v.set_uint32(F.UNIT_FIELD_FLAGS, (flags | UNIT_FLAG_MOUNT) if display else (flags & ~UNIT_FLAG_MOUNT))
    fields = [F.UNIT_FIELD_MOUNTDISPLAYID, F.UNIT_FIELD_FLAGS]
    await s.server.combat.update_player(s, fields, fields)
    log.info("%s %s", pl.name, "monte (modele %d)" % display if display else "descend de monture")


def wanted_speed(s: "WorldSession") -> float:
    statics = [st for a in s.server.auras.auras(s.player.guid) for st in a.statics]
    mounted = any(st[0] == A_MOUNTED for st in statics)
    bonus_type = A_MOD_MOUNTED_SPEED if mounted else A_MOD_INCREASE_SPEED
    bonus = max([st[1] for st in statics if st[0] == bonus_type] + [0])
    slow = min([st[1] for st in statics if st[0] == A_MOD_DECREASE_SPEED] + [0])
    return max(0.0, BASE_RUN_SPEED * (1 + bonus / 100) * (1 + max(slow, -100) / 100))


async def update_speed(s: "WorldSession"):
    pl = s.player
    speed = wanted_speed(s)
    if abs(speed - pl.run_speed) < 0.001:
        return
    pl.run_speed = speed
    s.speed_counter = getattr(s, "speed_counter", 0) + 1
    await s.send(Opcode.SMSG_FORCE_RUN_SPEED_CHANGE, pack_guid(pl.guid) + struct.pack("<If", s.speed_counter, speed))
    move = struct.pack("<IIffffI", 0, s.server.uptime_ms(), pl.x, pl.y, pl.z, pl.o, 0)
    await s.server.world.send_to_viewers(s, Opcode.MSG_MOVE_SET_RUN_SPEED,
                                         pack_guid(pl.guid) + move + struct.pack("<f", speed))
    log.info("%s court maintenant a %.1f m/s", pl.name, speed)


async def handle_speed_ack(s: "WorldSession", p):
    """CMSG_FORCE_RUN_SPEED_CHANGE_ACK : le client confirme. On pourrait verifier la vitesse (anti-triche)."""


async def on_movement(s: "WorldSession"):
    if s.player.move_flags & MOVEFLAG_SWIMMING:
        await s.server.auras.interrupt(s.player.guid, AURA_INTERRUPT_NOT_ABOVEWATER)


# ---------------------------------------------------------------------- la competence Monte
def skills_from_effects(s: "WorldSession", spell_ids) -> list[tuple[int, int, int, int]]:
    """Les sorts a effet 118 SKILL (« Monte » 33388 / 33391) : competence au maximum du palier."""
    from .casting import S_EFFECT, S_MISC, effect_value
    best: dict[int, int] = {}
    for sid in spell_ids:
        row = s.server.gamedata.spells.get(sid)
        if row is None:
            continue
        for i in range(3):
            if row[S_EFFECT + i] == E_SKILL:
                step = max(1, effect_value(row, i, 1))
                skill = row[S_MISC + i]
                best[skill] = max(best.get(skill, 0), step)
    return [(skill, step, step * SKILL_STEP, step * SKILL_STEP) for skill, step in best.items()]


async def apply_skill_effects(s: "WorldSession", spell_ids) -> bool:
    """Ajoute ou monte les competences donnees par ces sorts. Renvoie True si quelque chose a change."""
    from . import spells as sp
    changed = []
    for skill, step, value, maximum in skills_from_effects(s, spell_ids):
        i = next((k for k, sk in enumerate(s.skills) if sk[0] == skill), None)
        if i is not None and s.skills[i][3] >= maximum:
            continue
        if i is None:
            if len(s.skills) >= F.PLAYER_MAX_SKILLS:
                continue
            s.skills.append((skill, step, value, maximum))
            i = len(s.skills) - 1
        else:
            s.skills[i] = (skill, step, value, maximum)
        changed.append(i)
        log.info("   competence %s %d/%d", sp.skill_name(s.server.gamedata, skill), value, maximum)
    if changed and s.player.values is not None:
        sp.apply_skills(s.player.values, s.skills)
    return bool(changed)

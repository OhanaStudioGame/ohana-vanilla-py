"""
Sorts, competences, maitrises et barre d'action (etape 8).

Trois choses differentes, que le client range chacune a sa place :

* Les SORTS connus (livre de sorts) : envoyes une fois a la connexion avec SMSG_INITIAL_SPELLS.
  Pour un nouveau personnage ils viennent de `playercreateinfo_spell` (race + classe).

* Les COMPETENCES (Dagues 1/5, Langue : commun 300/300, Cuir 1/1...) : ce ne sont PAS des paquets,
  ce sont des champs du joueur ! 128 emplacements de 3 champs chacun a partir de PLAYER_SKILL_INFO_1_1 :
      champ 0 : identifiant de la competence | (palier << 16)
      champ 1 : valeur actuelle | (valeur max << 16)
      champ 2 : bonus (talents, objets...)
  Elles viennent de `playercreateinfo_skills` ; leur plage de valeurs depend de leur categorie
  dans SkillLine.dbc (langue = 300/300, arme = 1/niveau x 5, armure = 1/1...).
  Le client s'en sert aussi pour les LANGUES : sans « Langue : commun », un humain lit le commun en charabia.

* Les MAITRISES (ce qu'on a le droit d'equiper) : SMSG_SET_PROFICIENCY (classe d'objet, masque des
  sous-classes). Elles viennent des sorts passifs qui ont l'effet 60 « maitrise » : Dagues, Cuir, Tissu...
  Sans elles, le client affiche en rouge toutes les armes et armures chez les marchands.
"""
from __future__ import annotations

import logging
import struct
from typing import TYPE_CHECKING

from ..shared.bytebuf import PacketReader, PacketWriter
from . import update_fields as F
from .opcodes import Opcode

if TYPE_CHECKING:
    from .session import WorldSession

log = logging.getLogger("world")

MAX_ACTION_BUTTONS = 120

# Spell.dbc (client 1.12.1) : quelques colonnes utiles
SPELL_NAME = 120                    # + indice de langue (frFR = 2)
SPELL_EQUIPPED_ITEM_CLASS = 58
SPELL_EQUIPPED_ITEM_SUBCLASS_MASK = 59
SPELL_EFFECT = 61                   # 3 effets : 61, 62, 63
SPELL_EFFECT_PROFICIENCY = 60

ITEM_CLASS_WEAPON = 2
ITEM_CLASS_ARMOR = 4

# Categories de SkillLine.dbc
SKILL_CATEGORY_WEAPON = 6
SKILL_CATEGORY_CLASS = 7
SKILL_CATEGORY_ARMOR = 8
SKILL_CATEGORY_SECONDARY = 9
SKILL_CATEGORY_LANGUAGES = 10
SKILL_CATEGORY_PROFESSION = 11

SKILL_FIST_WEAPONS, SKILL_POISONS, SKILL_LOCKPICKING = 473, 40, 633
# Metiers, metiers secondaires et monte : leur maximum vient d'un « rang » (apprenti, compagnon...)
PROFESSION_OR_RIDING = {164, 165, 171, 182, 186, 197, 202, 333, 393, 129, 185, 356,
                        762, 148, 150, 152, 533, 553, 554, 713}
SKILL_FLAG_MAXIMIZED = 0x10

# Plages de valeurs (comme GetSkillRangeType de CMaNGOS)
RANGE_NONE, RANGE_LANGUAGE, RANGE_LEVEL, RANGE_MONO, RANGE_RANK = range(5)

# Resultat d'un sort refuse (SpellCastResult)
SPELL_FAILED_NOT_READY = 0x3C


def skill_range_type(category: int, skill_id: int, racial: bool = False) -> int:
    if category == SKILL_CATEGORY_LANGUAGES:
        return RANGE_LANGUAGE
    if category == SKILL_CATEGORY_WEAPON:
        return RANGE_MONO if skill_id == SKILL_FIST_WEAPONS else RANGE_LEVEL
    if category in (SKILL_CATEGORY_ARMOR, SKILL_CATEGORY_CLASS):
        return RANGE_LEVEL if skill_id in (SKILL_POISONS, SKILL_LOCKPICKING) else RANGE_MONO
    if category in (SKILL_CATEGORY_SECONDARY, SKILL_CATEGORY_PROFESSION):
        if skill_id in PROFESSION_OR_RIDING:
            return RANGE_RANK
        return RANGE_NONE if racial else RANGE_MONO
    return RANGE_NONE                  # attributs, GENERIC (DND)...


def spell_name(gd, spell_id: int, locale_index: int = 2) -> str:
    if spell_id not in gd.spells:
        return "sort %d" % spell_id
    return gd.spells.string(spell_id, SPELL_NAME + locale_index) or gd.spells.string(spell_id, SPELL_NAME)


def skill_name(gd, skill_id: int, locale_index: int = 2) -> str:
    if skill_id not in gd.skill_lines:
        return "competence %d" % skill_id
    return gd.skill_lines.string(skill_id, 3 + locale_index) or gd.skill_lines.string(skill_id, 3)


# ---------------------------------------------------------------------- donnees de depart
async def initial_spells(s: "WorldSession", race: int, cls: int) -> list[int]:
    rows = await s.server.world_db.query("SELECT Spell FROM playercreateinfo_spell WHERE race = %s AND class = %s",
                                         (race, cls))
    return [r["Spell"] for r in rows]


async def initial_skills(s: "WorldSession", race: int, cls: int, level: int) -> list[tuple[int, int, int, int]]:
    """[(competence, palier, valeur, max)] comme Player::LearnDefaultSkills de CMaNGOS."""
    gd = s.server.gamedata
    race_bit, class_bit = 1 << (race - 1), 1 << (cls - 1)
    rows = await s.server.world_db.query("SELECT raceMask, classMask, skill, step FROM playercreateinfo_skills")
    level_max = level * 5
    out = []
    for r in rows:
        if (r["raceMask"] and not r["raceMask"] & race_bit) or (r["classMask"] and not r["classMask"] & class_bit):
            continue
        skill_id = r["skill"]
        if skill_id not in gd.skill_lines or any(sk[0] == skill_id for sk in out):
            continue
        kind = skill_range_type(gd.skill_lines.int(skill_id, 1), skill_id)
        value = maximum = step = 0
        if kind == RANGE_LANGUAGE:
            value = maximum = 300
        elif kind == RANGE_LEVEL:
            value, maximum = 1, level_max
        elif kind in (RANGE_MONO, RANGE_RANK):
            step = r["step"] or 1
            # SkillRaceClassInfo.dbc : 1 competence, 2 races, 3 classes, 4 drapeaux, 6 paliers (SkillTiers.dbc)
            for info in gd.skill_race_class:
                if info[1] != skill_id or not info[2] & race_bit or not info[3] & class_bit:
                    continue
                if info[6] and info[6] in gd.skill_tiers:
                    value, maximum = 1, gd.skill_tiers.uint(info[6], 17 + step - 1)
                    if info[4] & SKILL_FLAG_MAXIMIZED:
                        value = maximum
                    elif r["step"]:
                        value = max(1, (level - 1) * 5)
                    break
                if info[4] & SKILL_FLAG_MAXIMIZED:
                    value = maximum = level_max
                    break
        if value:
            out.append((skill_id, step, value, maximum))
    return out[:F.PLAYER_MAX_SKILLS]


def proficiencies(gd, spell_ids) -> tuple[int, int]:
    """(masque armes, masque armures) d'apres les sorts passifs qui ont l'effet « maitrise »."""
    weapon = armor = 0
    for sid in spell_ids:
        row = gd.spells.get(sid)
        if row is None or SPELL_EFFECT_PROFICIENCY not in row[SPELL_EFFECT:SPELL_EFFECT + 3]:
            continue
        item_class = gd.spells.int(sid, SPELL_EQUIPPED_ITEM_CLASS)
        mask = row[SPELL_EQUIPPED_ITEM_SUBCLASS_MASK]
        if item_class == ITEM_CLASS_WEAPON:
            weapon |= mask
        elif item_class == ITEM_CLASS_ARMOR:
            armor |= mask
    return weapon, armor


def apply_skills(values, skills) -> None:
    for i, (skill_id, step, value, maximum) in enumerate(skills):
        base = F.PLAYER_SKILL_INFO_1_1 + 3 * i
        values.set_uint32(base, skill_id | (step << 16))
        values.set_uint32(base + 1, value | (maximum << 16))
        values.set_uint32(base + 2, 0)


# ---------------------------------------------------------------------- paquets de connexion
async def send_initial_spells(s: "WorldSession", spells: list[int]):
    w = PacketWriter().uint8(0).uint16(len(spells))
    for sid in spells:
        w.uint16(sid).uint16(0)
    w.uint16(0)                                      # aucun temps de recharge
    await s.send(Opcode.SMSG_INITIAL_SPELLS, w.data())


async def send_action_buttons(s: "WorldSession", char: dict):
    """La barre d'action est sauvegardee par personnage ; la premiere fois on pose celle de playercreateinfo_action."""
    chars, guid = s.server.chars, char["guid"]
    if not char["actions_init"]:
        rows = await s.server.world_db.query("SELECT button, action, type FROM playercreateinfo_action"
                                             " WHERE race = %s AND class = %s", (char["race"], char["class"]))
        for r in rows:
            if r["button"] < MAX_ACTION_BUTTONS:
                await chars.set_action_button(guid, r["button"], r["action"] | (r["type"] << 24))
        await chars.set_actions_init_done(guid)
    saved = await chars.action_buttons(guid)
    buttons = [saved.get(i, 0) for i in range(MAX_ACTION_BUTTONS)]
    await s.send(Opcode.SMSG_ACTION_BUTTONS, struct.pack("<%dI" % MAX_ACTION_BUTTONS, *buttons))


async def send_proficiencies(s: "WorldSession", weapon: int, armor: int):
    await s.send(Opcode.SMSG_SET_PROFICIENCY, struct.pack("<BI", ITEM_CLASS_WEAPON, weapon))
    await s.send(Opcode.SMSG_SET_PROFICIENCY, struct.pack("<BI", ITEM_CLASS_ARMOR, armor))


# ---------------------------------------------------------------------- paquets du client
async def handle_set_action_button(s: "WorldSession", p: PacketReader):
    """Le joueur glisse un sort/objet/macro sur un bouton (ou l'enleve : 0)."""
    button, packed = p.uint8(), p.uint32()
    if s.player and button < MAX_ACTION_BUTTONS:
        await s.server.chars.set_action_button(s.player.guid, button, packed)


async def handle_cast_spell(s: "WorldSession", p: PacketReader):
    """Pas encore de sorts actifs : on dit poliment au client que ce n'est pas possible,
    sinon il resterait a attendre une reponse."""
    spell_id = p.uint32()
    from .creatures import LOCALE_INDEX
    log.info("%s veut lancer %s (%d) : pas encore gere", s.player.name if s.player else "?",
             spell_name(s.server.gamedata, spell_id, LOCALE_INDEX.get(s.locale, 0)), spell_id)
    await s.send(Opcode.SMSG_CAST_RESULT, struct.pack("<IBB", spell_id, 2, SPELL_FAILED_NOT_READY))


async def command_skills(s: "WorldSession"):
    """.competences : la liste des competences du personnage."""
    from . import chat
    from .creatures import LOCALE_INDEX
    gd, loc = s.server.gamedata, LOCALE_INDEX.get(s.locale, 0)
    for skill_id, _step, value, maximum in s.skills:
        await chat.system_message(s, "%s : %d/%d" % (skill_name(gd, skill_id, loc), value, maximum))

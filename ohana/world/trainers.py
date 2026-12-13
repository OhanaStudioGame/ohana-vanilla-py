"""
Les maitres (etape 16) : apprendre des sorts et des rangs contre de l'or.

LES TABLES
  creature_template : drapeau UNIT_NPC_FLAG_TRAINER (0x10), TrainerType (0 classe, 1 montures,
                      2 metiers, 3 familiers), TrainerClass, TrainerRace, TrainerTemplateId
  npc_trainer / npc_trainer_template : spell, spellcost, reqskill, reqskillvalue, reqlevel, condition_id
  trainer_greeting  : « Bonjour, voleur ! Pret pour l'entrainement ? »
  spell_chain       : les rangs (prev_spell = le rang precedent)

ATTENTION : la colonne `spell` n'est PAS le sort appris, c'est un sort « professeur » dont l'effet 36
(LEARN_SPELL) designe le vrai sort dans EffectTriggerSpell (colonne 109 de Spell.dbc).
Ex. 1762 « Attaque pernicieuse » (professeur) -> apprend 1757 « Attaque pernicieuse » rang 2.

LES PAQUETS
  CMSG_TRAINER_LIST (guid)          ou le choix « Entrainez-moi » du dialogue
  SMSG_TRAINER_LIST                 guid, type, nb de sorts, puis par sort : sort professeur, etat
                                    (0 vert = possible, 1 rouge = pas encore, 2 gris = deja connu), prix,
                                    0, 0, niveau requis, competence requise + valeur, rang precedent, ..., puis le titre
  CMSG_TRAINER_BUY_SPELL (guid, sort)  -> SMSG_TRAINER_BUY_SUCCEEDED, puis le sort est appris :
  SMSG_LEARNED_SPELL (nouveau sort)  ou  SMSG_SUPERCEDED_SPELL (ancien rang, nouveau rang) :
                                    le client remplace le rang 1 par le rang 2 dans le grimoire ET les barres.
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

UNIT_NPC_FLAG_TRAINER = 0x10
TRAINER_TYPE_CLASS, TRAINER_TYPE_MOUNTS, TRAINER_TYPE_TRADESKILLS, TRAINER_TYPE_PETS = 0, 1, 2, 3
TRAINER_SPELL_GREEN, TRAINER_SPELL_RED, TRAINER_SPELL_GRAY = 0, 1, 2
SPELL_EFFECT_LEARN_SPELL = 36
S_EFFECT, S_TRIGGER_SPELL, S_SPELL_LEVEL = 61, 109, 29
SKILL_FLAG_NOT_TRAINABLE = 0x100
ABILITY_LEARNED_ON_GET_RACE_OR_CLASS_SKILL = 2
INTERACT_DISTANCE = 10.0


class TrainerData:
    """Donnees communes du serveur : listes des maitres, rangs des sorts, SkillLineAbility."""

    def __init__(self, server):
        self.server = server
        self.lists: dict[tuple[str, int], list[dict]] = {}
        self.prev_rank: dict[int, int] = {}          # sort -> rang precedent
        self.abilities: dict[int, list] = {}         # sort -> lignes de SkillLineAbility.dbc
        self.loaded = False

    async def load(self):
        if self.loaded:
            return
        self.loaded = True
        sla = self.server.gamedata.skill_line_abilities
        for r in sla:
            self.abilities.setdefault(r[2], []).append(r)
            if r[8]:                                   # forward_spellid : le rang suivant
                self.prev_rank.setdefault(r[8], r[2])
        try:
            for r in await self.server.world_db.query("SELECT spell_id, prev_spell FROM spell_chain"):
                if r["prev_spell"]:
                    self.prev_rank[r["spell_id"]] = r["prev_spell"]
        except Exception:
            pass
        log.info("Maitres : %d rangs de sorts connus", len(self.prev_rank))

    async def spells(self, t: dict) -> list[dict]:
        out = []
        for table, key in (("npc_trainer", t["Entry"]), ("npc_trainer_template", t["TrainerTemplateId"])):
            if not key:
                continue
            if (table, key) not in self.lists:
                self.lists[(table, key)] = await self.server.world_db.query(
                    "SELECT * FROM %s WHERE entry = %%s ORDER BY spell" % table, (key,))
            out += self.lists[(table, key)]
        return out


def is_trainer_of(t: dict, s: "WorldSession") -> bool:
    """Creature::IsTrainerOf : un maitre de classe n'entraine que sa classe, un maitre des montures sa race."""
    if not t["NpcFlags"] & UNIT_NPC_FLAG_TRAINER:
        return False
    kind = t["TrainerType"]
    if kind == TRAINER_TYPE_CLASS:
        return not t["TrainerClass"] or t["TrainerClass"] == s.player.cls
    if kind == TRAINER_TYPE_MOUNTS:
        return not t["TrainerRace"] or t["TrainerRace"] == s.player.race
    if kind == TRAINER_TYPE_PETS:
        return s.player.cls == 3
    return True


def learned_spell(s: "WorldSession", teach: int) -> int:
    row = s.server.gamedata.spells.get(teach)
    if row is None:
        return 0
    return row[S_TRIGGER_SPELL] if row[S_EFFECT] == SPELL_EFFECT_LEARN_SPELL else teach


def fits_class_and_race(s: "WorldSession", spell: int) -> tuple[bool, int]:
    """Player::IsSpellFitByClassAndRace : d'apres SkillLineAbility.dbc et SkillRaceClassInfo.dbc."""
    data, pl = s.server.trainers, s.player
    rows = data.abilities.get(spell)
    if not rows:
        return True, 0
    race_bit, class_bit = 1 << (pl.race - 1), 1 << (pl.cls - 1)
    for r in rows:
        if (r[3] and not r[3] & race_bit) or (r[4] and not r[4] & class_bit):
            continue
        for info in s.server.gamedata.skill_race_class:
            if info[1] == r[1] and info[2] & race_bit and info[3] & class_bit:
                if info[4] & SKILL_FLAG_NOT_TRAINABLE:
                    return False, 0
                return True, info[5]
        return True, 0
    return False, 0


def spell_state(s: "WorldSession", ts: dict, learned: int, req_level: int) -> int:
    """Player::GetTrainerSpellState : gris = deja connu, rouge = pas encore possible, vert = possible."""
    if not learned:
        return TRAINER_SPELL_RED
    if learned in s.known_spells:
        return TRAINER_SPELL_GRAY
    if s.player.level < req_level:
        return TRAINER_SPELL_RED
    prev = s.server.trainers.prev_rank.get(learned)
    if prev and prev not in s.known_spells:
        return TRAINER_SPELL_RED
    if ts["reqskill"] and not any(sk[0] == ts["reqskill"] and sk[2] >= ts["reqskillvalue"] for sk in s.skills):
        return TRAINER_SPELL_RED
    for col in ("ReqAbility1", "ReqAbility2", "ReqAbility3"):
        if ts.get(col) and ts[col] not in s.known_spells:
            return TRAINER_SPELL_RED
    return TRAINER_SPELL_GREEN


async def trainer_entries(s: "WorldSession", t: dict) -> list[tuple[dict, int, int, int]]:
    """[(ligne npc_trainer, sort appris, niveau requis, etat)] visibles par ce joueur."""
    data = s.server.trainers
    await data.load()
    out = []
    for ts in await data.spells(t):
        learned = learned_spell(s, ts["spell"])
        ok, skill_level = fits_class_and_race(s, learned)
        if not learned or not ok or not await s.server.conditions.check(ts["condition_id"], s):
            continue
        row = s.server.gamedata.spells.get(learned)
        req = ts["reqlevel"] or max(skill_level, row[S_SPELL_LEVEL] if row else 0)
        out.append((ts, learned, req, spell_state(s, ts, learned, req)))
    return out


def trainer_creature(s: "WorldSession", guid: int):
    c = s.server.world.creatures.by_guid.get(guid)
    if c is None or c.dead or guid not in s.visible_creatures:
        return None, None
    pl = s.player
    if (c.x - pl.x) ** 2 + (c.y - pl.y) ** 2 + (c.z - pl.z) ** 2 > INTERACT_DISTANCE ** 2:
        return None, None
    t = s.server.world.creatures.templates[c.entry]
    if not is_trainer_of(t, s):
        return None, None
    return c, t


async def greeting(s: "WorldSession", entry: int) -> str:
    from .creatures import LOCALE_INDEX
    loc = LOCALE_INDEX.get(s.locale)
    if loc:                                            # traduction, si la table existe dans ta base
        try:
            r = await s.server.world_db.query_one(
                "SELECT Text_loc%d AS t FROM locales_trainer_greeting WHERE Entry = %%s" % loc, (entry,))
            if r and r["t"]:
                return r["t"]
        except Exception:
            pass
    try:
        r = await s.server.world_db.query_one("SELECT Text FROM trainer_greeting WHERE Entry = %s", (entry,))
    except Exception:
        r = None
    if r and r["Text"]:
        return r["Text"]
    return "Bonjour ! Pret pour un entrainement ?" if s.locale == "frFR" else "Hello! Ready for some training?"


async def send_trainer_list(s: "WorldSession", guid: int):
    c, t = trainer_creature(s, guid)
    if c is None:
        return
    entries = await trainer_entries(s, t)
    w = PacketWriter().uint64(guid).uint32(t["TrainerType"]).uint32(len(entries))
    prev_rank = s.server.trainers.prev_rank
    for ts, learned, req, state in entries:
        w.uint32(ts["spell"]).uint8(state).uint32(ts["spellcost"]).uint32(0).uint32(0)
        w.uint8(min(req, 255)).uint32(ts["reqskill"]).uint32(ts["reqskillvalue"])
        w.uint32(prev_rank.get(learned, 0)).uint32(0).uint32(0)
    w.cstring(await greeting(s, c.entry))
    await s.send(Opcode.SMSG_TRAINER_LIST, w.data())
    log.info("%s ouvre la liste du maitre %d (%d sorts)", s.player.name, c.entry, len(entries))


async def handle_trainer_list(s: "WorldSession", p: PacketReader):
    await send_trainer_list(s, p.uint64())


async def handle_buy_spell(s: "WorldSession", p: PacketReader):
    guid, teach = p.uint64(), p.uint32()
    c, t = trainer_creature(s, guid)
    if c is None:
        return
    entry = next((e for e in await trainer_entries(s, t) if e[0]["spell"] == teach), None)
    if entry is None:
        return
    ts, learned, _req, state = entry
    if state != TRAINER_SPELL_GREEN or s.inventory.money < ts["spellcost"]:
        await s.send(Opcode.SMSG_TRAINER_BUY_FAILED, struct.pack("<QII", guid, teach, 1 if state == 0 else 0))
        return
    await s.inventory.modify_money(-ts["spellcost"])
    await s.send(Opcode.SMSG_PLAY_SPELL_VISUAL, struct.pack("<QI", guid, 0xB3))          # le maitre fait un geste
    await s.send(Opcode.SMSG_PLAY_SPELL_IMPACT, struct.pack("<QI", s.player.guid, 0x016A))  # lumiere sur le joueur
    await s.send(Opcode.SMSG_TRAINER_BUY_SUCCEEDED, struct.pack("<QI", guid, teach))
    await learn_spell(s, learned)
    await send_trainer_list(s, guid)                   # la liste se met a jour (le sort passe en gris)


# ---------------------------------------------------------------------- apprendre un sort
async def learn_spell(s: "WorldSession", spell: int, save: bool = True):
    """Player::learnSpell : grimoire, rang superieur, competence associee, maitrise d'arme ou d'armure."""
    from . import spells as sp
    if spell in s.known_spells:
        return
    s.known_spells.add(spell)
    if save:
        await s.server.chars.add_spell(s.player.guid, spell)
    gd = s.server.gamedata
    prev = s.server.trainers.prev_rank.get(spell)
    if prev and prev in s.known_spells:
        await s.send(Opcode.SMSG_SUPERCEDED_SPELL, struct.pack("<HH", prev, spell))     # rang 1 -> rang 2
    else:
        await s.send(Opcode.SMSG_LEARNED_SPELL, struct.pack("<I", spell))
    log.info("%s apprend %s (%d)", s.player.name, sp.spell_name(gd, spell), spell)
    # Une nouvelle competence (ex. Epees a une main -> competence Epees 1/niveau x 5)
    for skill in skills_from_spells(s, [spell]):
        if len(s.skills) >= F.PLAYER_MAX_SKILLS:
            break
        s.skills.append(skill)
        i = len(s.skills) - 1
        sp.apply_skills(s.player.values, s.skills)
        base = F.PLAYER_SKILL_INFO_1_1 + 3 * i
        await s.server.combat.update_player(s, [base, base + 1, base + 2])
        log.info("   nouvelle competence : %s %d/%d", sp.skill_name(gd, skill[0]), skill[2], skill[3])
    # Une competence donnee par l'effet du sort (Monte 33388 -> competence Monte 75/75)
    from .mounts import apply_skill_effects
    if await apply_skill_effects(s, [spell]):
        fields = [F.PLAYER_SKILL_INFO_1_1 + k for k in range(3 * len(s.skills))]
        await s.server.combat.update_player(s, fields)
    # Une maitrise d'arme ou d'armure ?
    new = sp.proficiencies(gd, s.known_spells)
    if new != s.proficiency:
        s.proficiency = new
        await sp.send_proficiencies(s, *new)


def skills_from_spells(s: "WorldSession", spell_ids) -> list[tuple[int, int, int, int]]:
    """Les competences qu'apportent des sorts (SkillLineAbility, learnOnGetSkill = 2), pas encore connues."""
    from . import spells as sp
    gd, out = s.server.gamedata, []
    have = {sk[0] for sk in s.skills}
    for spell in spell_ids:
        for r in s.server.trainers.abilities.get(spell, ()):
            if r[9] != ABILITY_LEARNED_ON_GET_RACE_OR_CLASS_SKILL or r[1] in have or r[1] not in gd.skill_lines:
                continue
            kind = sp.skill_range_type(gd.skill_lines.int(r[1], 1), r[1])
            value, maximum = {sp.RANGE_LANGUAGE: (300, 300), sp.RANGE_LEVEL: (1, s.player.level * 5),
                              sp.RANGE_MONO: (1, 1)}.get(kind, (0, 0))
            if value:
                out.append((r[1], 0, value, maximum))
                have.add(r[1])
    return out


def active_spells(s: "WorldSession") -> list[int]:
    """Pour SMSG_INITIAL_SPELLS : on n'envoie pas un rang remplace par un rang superieur connu."""
    prev_rank = s.server.trainers.prev_rank
    replaced = {prev_rank[x] for x in s.known_spells if x in prev_rank and prev_rank[x] in s.known_spells}
    return [x for x in sorted(s.known_spells) if x not in replaced]

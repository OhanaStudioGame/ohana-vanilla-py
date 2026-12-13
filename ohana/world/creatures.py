"""
Les creatures (PNJ et monstres), lues dans la base du monde de CMaNGOS.

  creature            : les points d'apparition (quoi, ou)  -> ~ des dizaines de milliers de lignes
  creature_template   : le modele de chaque creature (nom, niveau, faction, apparence, drapeaux...)
  creature_addon      : extras par apparition / par modele (monture, animation permanente, arme rangee)
  locales_creature    : noms traduits (name_loc2 = francais)

LA GRILLE SPATIALE
  Pour trouver les creatures proches d'un joueur, on ne parcourt pas toute la table :
  au demarrage, chaque apparition est rangee dans une case de CELL x CELL metres
  (cle = carte, colonne, ligne). On ne regarde ensuite que les cases voisines.
  CMaNGOS fait pareil avec ses "grids" (533 metres) decoupees en "cells" (66 metres).
"""
from __future__ import annotations

import logging
import math
import random
from collections import defaultdict
from dataclasses import dataclass, field

from . import update_fields as F
from .update import UpdateValues

log = logging.getLogger("world")

CELL = 100.0
LOCALE_INDEX = {"koKR": 1, "frFR": 2, "deDE": 3, "zhCN": 4, "zhTW": 5, "esES": 6, "esMX": 7}
POWER_BY_CLASS = {1: F.POWER_RAGE, 2: F.POWER_MANA, 4: F.POWER_ENERGY, 8: F.POWER_MANA}


@dataclass
class Creature:
    spawn_id: int                 # guid de la table creature
    entry: int                    # creature_template.Entry
    map: int
    x: float
    y: float
    z: float
    o: float
    spawntime: int = 300          # secondes avant de reapparaitre apres la mort
    instance: int = 0             # copie de donjon (etape 28) ; 0 = le monde ouvert
    db_guid: int = 0              # guid de la table creature pour une copie de donjon
    values: UpdateValues | None = field(default=None, repr=False)
    # --- etat de combat (etape 10, voir combat.py)
    home: tuple | None = None     # position d'origine (pour revenir apres un combat)
    target: int = 0               # guid du joueur attaque
    swing: float = 0.0            # millisecondes avant le prochain coup
    dead: bool = False
    evading: bool = False         # retourne a sa place (invulnerable)
    tapper: int = 0               # premier joueur a l'avoir frappe : il aura l'experience
    move: tuple | None = None     # deplacement en cours : (debut, x0, y0, z0, x1, y1, z1, duree en s)
    last_dest: tuple | None = None
    loot: object = None           # butin du corps (etape 11, voir loot.py)

    @property
    def guid(self) -> int:
        return (F.HIGHGUID_UNIT << 48) | (self.entry << 24) | self.spawn_id


class CreatureManager:
    def __init__(self, world_db):
        self.db = world_db
        self.grid: dict[tuple, list[Creature]] = defaultdict(list)
        self.by_guid: dict[int, Creature] = {}
        self.templates: dict[int, dict] = {}
        self.template_addons: dict[int, dict] = {}
        self.spawn_addons: dict[int, dict] = {}
        self.model_info: dict[int, dict] = {}
        self.instanced_maps: set[int] = set()          # donjons et raids : une copie par groupe (etape 28)
        self.instance_spawns: dict[int, list[Creature]] = defaultdict(list)

    # ------------------------------------------------------------------ chargement
    async def load(self):
        rows = await self.db.query(
            "SELECT c.guid, c.id, c.map, c.position_x, c.position_y, c.position_z, c.orientation, c.spawntimesecsmin"
            " FROM creature c"
            " LEFT JOIN game_event_creature e ON e.guid = c.guid"
            " LEFT JOIN pool_creature p ON p.guid = c.guid"
            " WHERE e.guid IS NULL AND p.guid IS NULL")
        for r in rows:
            c = Creature(r["guid"], r["id"], r["map"], float(r["position_x"]), float(r["position_y"]),
                         float(r["position_z"]), float(r["orientation"]), int(r["spawntimesecsmin"] or 300))
            if c.map in self.instanced_maps:            # donjon : un modele, copie a chaque nouvelle instance
                self.instance_spawns[c.map].append(c)
                continue
            self.add(c)
        for r in await self.db.query("SELECT entry, mount, sheath_state, emote FROM creature_template_addon"):
            self.template_addons[r["entry"]] = r
        for r in await self.db.query("SELECT guid, mount, sheath_state, emote FROM creature_addon"):
            self.spawn_addons[r["guid"]] = r
        log.info("%d creatures chargees dans %d cases de grille", len(self.by_guid), len(self.grid))

    @staticmethod
    def cell(map_id: int, x: float, y: float, instance: int = 0) -> tuple:
        return map_id, instance, math.floor(x / CELL), math.floor(y / CELL)

    def add(self, c: Creature):
        self.grid[self.cell(c.map, c.x, c.y, c.instance)].append(c)
        self.by_guid[c.guid] = c

    def remove(self, c: Creature):
        cell = self.grid.get(self.cell(c.map, c.x, c.y, c.instance))
        if cell and c in cell:
            cell.remove(c)
        self.by_guid.pop(c.guid, None)

    def relocate(self, c: Creature, x: float, y: float, z: float):
        """Deplace une creature, en changeant de case de grille si besoin."""
        old, new = self.cell(c.map, c.x, c.y, c.instance), self.cell(c.map, x, y, c.instance)
        c.x, c.y, c.z = x, y, z
        if old != new:
            self.grid[old].remove(c)
            self.grid[new].append(c)

    def nearby(self, map_id: int, x: float, y: float, z: float, dist: float, instance: int = 0) -> list[Creature]:
        """Creatures a moins de `dist` metres : on ne fouille que les cases voisines."""
        _, _, cx, cy = self.cell(map_id, x, y, instance)
        r = int(math.ceil(dist / CELL))
        out = []
        for i in range(cx - r, cx + r + 1):
            for j in range(cy - r, cy + r + 1):
                for c in self.grid.get((map_id, instance, i, j), ()):
                    if (c.x - x) ** 2 + (c.y - y) ** 2 + (c.z - z) ** 2 <= dist * dist:
                        out.append(c)
        return out

    async def load_templates(self, entries: set[int]):
        missing = [e for e in entries if e not in self.templates]
        if not missing:
            return
        marks = ", ".join(["%s"] * len(missing))
        rows = await self.db.query(
            "SELECT t.*, l.name_loc1, l.name_loc2, l.name_loc3, l.name_loc4, l.name_loc5, l.name_loc6,"
            " l.name_loc7, l.subname_loc1, l.subname_loc2, l.subname_loc3, l.subname_loc4, l.subname_loc5,"
            " l.subname_loc6, l.subname_loc7"
            " FROM creature_template t LEFT JOIN locales_creature l ON l.entry = t.Entry"
            " WHERE t.Entry IN (%s)" % marks, tuple(missing))
        for r in rows:
            self.templates[r["Entry"]] = r
        displays = {r["DisplayId%d" % i] for r in rows for i in range(1, 5) if r["DisplayId%d" % i]}
        displays -= set(self.model_info)
        if displays:
            marks = ", ".join(["%s"] * len(displays))
            for m in await self.db.query("SELECT modelid, bounding_radius, combat_reach, gender"
                                         " FROM creature_model_info WHERE modelid IN (%s)" % marks, tuple(displays)):
                self.model_info[m["modelid"]] = m

    # ------------------------------------------------------------------ champs de mise a jour
    def build_values(self, c: Creature, gamedata) -> UpdateValues | None:
        t = self.templates.get(c.entry)
        if t is None:
            return None
        v = UpdateValues(F.UNIT_END)
        v.set_uint64(F.OBJECT_FIELD_GUID, c.guid)
        v.set_uint32(F.OBJECT_FIELD_TYPE, F.TYPEMASK_OBJECT | F.TYPEMASK_UNIT)
        v.set_uint32(F.OBJECT_FIELD_ENTRY, c.entry)

        displays = [t["DisplayId%d" % i] for i in range(1, 5) if t["DisplayId%d" % i]]
        display = random.choice(displays) if displays else 0
        model = self.model_info.get(display, {})
        scale = t["Scale"] or gamedata.display_scale(display)
        v.set_float(F.OBJECT_FIELD_SCALE_X, scale or 1.0)

        # Niveau tire au hasard entre MinLevel et MaxLevel, vie interpolee en consequence
        lo, hi = t["MinLevel"], max(t["MinLevel"], t["MaxLevel"])
        level = random.randint(lo, hi) if hi > lo else lo
        frac = (level - lo) / (hi - lo) if hi > lo else 0
        health = max(1, int(t["MinLevelHealth"] + (t["MaxLevelHealth"] - t["MinLevelHealth"]) * frac))
        mana = int(t["MinLevelMana"] + (t["MaxLevelMana"] - t["MinLevelMana"]) * frac)
        power = POWER_BY_CLASS.get(t["UnitClass"], F.POWER_MANA)

        v.set_uint32(F.UNIT_FIELD_HEALTH, health)
        v.set_uint32(F.UNIT_FIELD_MAXHEALTH, health)
        if power == F.POWER_MANA and mana:
            v.set_uint32(F.UNIT_FIELD_POWER1, mana)
            v.set_uint32(F.UNIT_FIELD_MAXPOWER1, mana)
        elif power == F.POWER_RAGE:
            v.set_uint32(F.UNIT_FIELD_MAXPOWER2, 1000)
        elif power == F.POWER_ENERGY:
            v.set_uint32(F.UNIT_FIELD_POWER4, 100)
            v.set_uint32(F.UNIT_FIELD_MAXPOWER4, 100)
        v.set_uint32(F.UNIT_FIELD_LEVEL, level)
        v.set_uint32(F.UNIT_FIELD_FACTIONTEMPLATE, t["Faction"])
        v.set_bytes(F.UNIT_FIELD_BYTES_0, 0, t["UnitClass"], model.get("gender", 2) if model else 2, power)
        v.set_uint32(F.UNIT_FIELD_FLAGS, t["UnitFlags"])
        v.set_uint32(F.UNIT_DYNAMIC_FLAGS, t["DynamicFlags"])
        v.set_uint32(F.UNIT_NPC_FLAGS, t["NpcFlags"])
        attack = t["MeleeBaseAttackTime"] or 2000
        v.set_uint32(F.UNIT_FIELD_BASEATTACKTIME, attack)
        v.set_uint32(F.UNIT_FIELD_OFFHANDATTACKTIME, attack)
        v.set_uint32(F.UNIT_FIELD_RANGEDATTACKTIME, t["RangedBaseAttackTime"] or 2000)
        v.set_float(F.UNIT_FIELD_BOUNDINGRADIUS, model.get("bounding_radius") or 0.5)
        v.set_float(F.UNIT_FIELD_COMBATREACH, model.get("combat_reach") or 1.5)
        v.set_uint32(F.UNIT_FIELD_DISPLAYID, display)
        v.set_uint32(F.UNIT_FIELD_NATIVEDISPLAYID, display)
        v.set_float(F.UNIT_MOD_CAST_SPEED, 1.0)
        v.set_bytes(F.UNIT_FIELD_BYTES_2, 0, F.UNIT_BYTE2_FLAG_AURAS)

        # Extras : l'apparition a priorite sur le modele
        addon = self.spawn_addons.get(c.db_guid or c.spawn_id) or self.template_addons.get(c.entry)
        if addon:
            if addon["mount"]:
                v.set_uint32(F.UNIT_FIELD_MOUNTDISPLAYID, addon["mount"])
            if addon["emote"]:
                v.set_uint32(F.UNIT_NPC_EMOTESTATE, addon["emote"])
            v.set_byte(F.UNIT_FIELD_BYTES_2, 0, addon["sheath_state"])
        return v

    # ------------------------------------------------------------------ CMSG_CREATURE_QUERY
    def localized_names(self, entry: int, locale: str) -> tuple[str, str] | None:
        t = self.templates.get(entry)
        if t is None:
            return None
        name, sub = t["Name"] or "", t["SubName"] or ""
        idx = LOCALE_INDEX.get(locale)
        if idx:
            name = t.get("name_loc%d" % idx) or name
            sub = t.get("subname_loc%d" % idx) or sub
        return name, sub

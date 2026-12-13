"""
Donnees du jeu chargees au demarrage depuis les fichiers DBC extraits du client
(dossier dbc de CMaNGOS) : races, classes, modeles 3D.
"""
from __future__ import annotations

import logging
from pathlib import Path

from ..shared.dbc import DBCFile

log = logging.getLogger("world")


class GameData:
    def __init__(self, dbc_path: str):
        p = Path(dbc_path)
        self.path = p
        self.races = DBCFile(p / "ChrRaces.dbc")
        self.classes = DBCFile(p / "ChrClasses.dbc")
        self.display_info = DBCFile(p / "CreatureDisplayInfo.dbc")
        self.model_data = DBCFile(p / "CreatureModelData.dbc")
        self.start_outfits = list(DBCFile(p / "CharStartOutfit.dbc"))
        # Sorts et competences (etape 8)
        self.spells = DBCFile(p / "Spell.dbc")
        self.skill_lines = DBCFile(p / "SkillLine.dbc")
        self.skill_tiers = DBCFile(p / "SkillTiers.dbc")
        self.skill_race_class = list(DBCFile(p / "SkillRaceClassInfo.dbc"))
        self.skill_line_abilities = list(DBCFile(p / "SkillLineAbility.dbc"))   # sort <-> competence, rangs
        # Talents (etape 17)
        self.talents = DBCFile(p / "Talent.dbc")
        self.talent_tabs = DBCFile(p / "TalentTab.dbc")
        # Prix des emplacements de sacs de banque (etape 27)
        self.bank_slot_prices = {r[0]: r[1] for r in DBCFile(p / "BankBagSlotPrices.dbc")}
        # Cartes et declencheurs de zone (etape 28) : donjons, raids, champs de bataille
        self.maps = DBCFile(p / "Map.dbc")
        self.area_triggers = DBCFile(p / "AreaTrigger.dbc")
        # Zones (etape 29) : ou les duels sont permis (drapeau 0x40), les capitales...
        self.areas = DBCFile(p / "AreaTable.dbc")
        # Points de depart et cimetieres des champs de bataille (etape 30)
        self.safe_locs = DBCFile(p / "WorldSafeLocs.dbc")
        # Factions (etape 12) : qui est hostile a qui
        self.faction_templates = DBCFile(p / "FactionTemplate.dbc")
        # Sorts (etape 15) : portee, temps d'incantation, duree
        self.spell_ranges = DBCFile(p / "SpellRange.dbc")
        self.spell_cast_times = DBCFile(p / "SpellCastTimes.dbc")
        self.spell_durations = DBCFile(p / "SpellDuration.dbc")
        log.info("DBC charges depuis %s (%d races, %d classes, %d modeles, %d sorts)", p, self.races.count,
                 self.classes.count, self.display_info.count, self.spells.count)

    # Map.dbc : 0 = id, 1 = nom interne, 2 = type (0 monde, 1 donjon, 2 raid, 3 champ de bataille), 4+ = noms
    MAP_COMMON, MAP_INSTANCE, MAP_RAID, MAP_BATTLEGROUND = 0, 1, 2, 3

    def map_type(self, map_id: int) -> int:
        return self.maps.uint(map_id, 2) if self.maps.get(map_id) else -1

    def map_name(self, map_id: int, locale_index: int | None = None) -> str:
        if self.maps.get(map_id) is None:
            return "carte %d" % map_id
        return (self.maps.string(map_id, 4 + (locale_index or 0)) or self.maps.string(map_id, 4)
                or self.maps.string(map_id, 6) or self.maps.string(map_id, 1))

    def instanced_maps(self) -> set[int]:
        """Cartes dont les creatures et objets sont des modeles copies a chaque instance :
        donjons, raids (etape 28) et champs de bataille (etape 30)."""
        return {r[0] for r in self.maps if r[2] in (self.MAP_INSTANCE, self.MAP_RAID, self.MAP_BATTLEGROUND)}

    # WorldSafeLocs.dbc : 0 = id, 1 = carte, 2-4 = x y z (points de depart des champs de bataille, cimetieres)
    def safe_loc(self, loc_id: int):
        if self.safe_locs.get(loc_id) is None:
            return None
        f = self.safe_locs.float
        return self.safe_locs.uint(loc_id, 1), f(loc_id, 2), f(loc_id, 3), f(loc_id, 4)

    # AreaTable.dbc : 0 = id, 1 = carte, 2 = zone parente, 3 = bit d'exploration, 4 = drapeaux, 11+ = noms
    def area_flags(self, area_id: int) -> int | None:
        return self.areas.uint(area_id, 4) if self.areas.get(area_id) else None

    # AreaTrigger.dbc : 0 = id, 1 = carte, 2-4 = x y z, 5 = rayon, 6-9 = boite (longueur, largeur, hauteur, orientation)
    def area_trigger(self, trigger_id: int):
        r = self.area_triggers.get(trigger_id)
        if r is None:
            return None
        f = self.area_triggers.float
        return {"map": r[1], "x": f(trigger_id, 2), "y": f(trigger_id, 3), "z": f(trigger_id, 4),
                "radius": f(trigger_id, 5), "box": (f(trigger_id, 6), f(trigger_id, 7), f(trigger_id, 8)),
                "box_o": f(trigger_id, 9)}

    # ChrRaces.dbc : 2 = faction, 4 = modele homme, 5 = modele femme, 16 = cinematique, 17+2 = nom frFR
    def race_faction(self, race: int) -> int:
        return self.races.uint(race, 2)

    def race_display_id(self, race: int, gender: int) -> int:
        return self.races.uint(race, 5 if gender == 1 else 4)

    def race_cinematic(self, race: int) -> int:
        return self.races.uint(race, 16)

    def race_name(self, race: int) -> str:
        return self.races.string(race, 19) or self.races.string(race, 17)

    # ChrClasses.dbc : 3 = type d'energie (0 mana, 1 rage, 3 energie)
    def class_power_type(self, cls: int) -> int:
        return self.classes.uint(cls, 3)

    def class_name(self, cls: int) -> str:
        return self.classes.string(cls, 7) or self.classes.string(cls, 5)

    # FactionTemplate.dbc : 1 faction, 3 groupe, 4 groupes amis, 5 groupes ennemis, 6-9 factions ennemies,
    # 10-13 factions amies (comme FactionTemplateEntry::IsHostileTo de CMaNGOS)
    def is_hostile(self, template_a: int, template_b: int) -> bool:
        a, b = self.faction_templates.get(template_a), self.faction_templates.get(template_b)
        if a is None or b is None:
            return False
        if b[1]:
            if b[1] in a[6:10]:
                return True
            if b[1] in a[10:14]:
                return False
        return bool(a[5] & b[3])

    def is_friendly(self, template_a: int, template_b: int) -> bool:
        a, b = self.faction_templates.get(template_a), self.faction_templates.get(template_b)
        if a is None or b is None:
            return False
        if b[1]:
            if b[1] in a[6:10]:
                return False
            if b[1] in a[10:14]:
                return True
        return bool(a[4] & b[3]) or bool(a[3] & b[4])

    def display_scale(self, display_id: int) -> float:
        """Taille du modele = echelle de CreatureDisplayInfo x echelle de CreatureModelData."""
        if display_id not in self.display_info:
            return 1.0
        model_id = self.display_info.uint(display_id, 1)
        scale = self.display_info.float(display_id, 4) or 1.0
        if model_id in self.model_data:
            scale *= self.model_data.float(model_id, 4) or 1.0
        return scale

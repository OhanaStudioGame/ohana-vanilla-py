"""
Les conditions de CMaNGOS (table `conditions`) : « seulement pour les voleurs », « niveau 10 ou plus »,
« si la quete X est rendue »... Elles sont referencees par une colonne condition_id un peu partout :
gossip_menu (quel texte afficher), gossip_menu_option (quels choix), npc_vendor, npc_trainer, butin...

Une condition = (type, value1, value2, flags). Les types -1, -2, -3 combinent deux autres conditions
(ET, OU, NON) : value1 et value2 sont alors des numeros de condition.
flags & 1 = resultat inverse.

On gere les types les plus courants ; les autres sont consideres comme FAUX (et notes une fois dans la console).
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .session import WorldSession

log = logging.getLogger("world")

CONDITION_NOT, CONDITION_OR, CONDITION_AND = -3, -2, -1
CONDITION_ITEM, CONDITION_TEAM, CONDITION_SKILL = 2, 6, 7
CONDITION_QUESTREWARDED, CONDITION_QUESTTAKEN, CONDITION_RACE_CLASS, CONDITION_LEVEL = 8, 9, 14, 15
CONDITION_SPELL, CONDITION_QUEST_NONE, CONDITION_GENDER = 17, 22, 35
CONDITION_FLAG_REVERSE_RESULT = 0x1
ALLIANCE_RACES = (1, 3, 4, 7)


class ConditionManager:
    def __init__(self, world_db):
        self.db = world_db
        self.rows: dict[int, dict | None] = {}
        self.warned: set[int] = set()

    async def row(self, entry: int) -> dict | None:
        if entry not in self.rows:
            try:
                self.rows[entry] = await self.db.query_one("SELECT * FROM conditions WHERE condition_entry = %s",
                                                           (entry,))
            except Exception:
                self.rows[entry] = None
        return self.rows[entry]

    async def check(self, entry: int, s: "WorldSession", depth: int = 0) -> bool:
        if not entry:
            return True
        r = await self.row(entry)
        if r is None or depth > 10:
            return False
        result = await self.evaluate(r, s, depth)
        return (not result) if r["flags"] & CONDITION_FLAG_REVERSE_RESULT else result

    async def evaluate(self, r: dict, s: "WorldSession", depth: int) -> bool:
        t, v1, v2 = r["type"], r["value1"], r["value2"]
        pl = s.player
        if t == CONDITION_AND:
            return await self.check(v1, s, depth + 1) and await self.check(v2, s, depth + 1)
        if t == CONDITION_OR:
            return await self.check(v1, s, depth + 1) or await self.check(v2, s, depth + 1)
        if t == CONDITION_NOT:
            return not await self.check(v1, s, depth + 1)
        if t == CONDITION_RACE_CLASS:                       # masque de races, masque de classes
            return (not v1 or bool(v1 & (1 << (pl.race - 1)))) and (not v2 or bool(v2 & (1 << (pl.cls - 1))))
        if t == CONDITION_LEVEL:                            # 0 egal, 1 au moins, 2 au plus
            return {0: pl.level == v1, 1: pl.level >= v1, 2: pl.level <= v1}.get(v2, False)
        if t == CONDITION_TEAM:                             # 469 Alliance, 67 Horde
            alliance = pl.race in ALLIANCE_RACES
            return (v1 == 469) == alliance
        if t == CONDITION_GENDER:
            return pl.gender == v1
        if t == CONDITION_QUESTREWARDED:
            return s.quests.rewarded(v1)
        if t == CONDITION_QUESTTAKEN:                       # 0 en cours ou terminee, 1 en cours, 2 terminee
            st = s.quests.status(v1)
            return {0: st in (1, 3), 1: st == 3, 2: st == 1}.get(v2, False)
        if t == CONDITION_QUEST_NONE:
            return s.quests.status(v1) == 0 and not s.quests.rewarded(v1)
        if t == CONDITION_SPELL:                            # 0 connait le sort, 1 ne le connait pas
            return (v1 in s.known_spells) == (v2 == 0)
        if t == CONDITION_SKILL:
            return any(sk[0] == v1 and sk[2] >= v2 for sk in s.skills)
        if t == CONDITION_ITEM:
            return s.quests.item_count(v1) >= max(1, v2)
        if t not in self.warned:
            self.warned.add(t)
            log.info("Condition de type %d pas encore geree (consideree fausse)", t)
        return False

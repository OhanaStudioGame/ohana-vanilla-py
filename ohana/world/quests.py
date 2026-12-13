"""
Les quetes (etape 13).

LES TABLES DE CMANGOS
  quest_template              une ligne par quete : niveaux, prerequis, textes, objectifs, recompenses
  locales_quest               les textes traduits (Title_loc2, Details_loc2... pour le francais)
  creature_questrelation      quel PNJ DONNE quelle quete      (le « ! » jaune)
  creature_involvedrelation   quel PNJ TERMINE quelle quete    (le « ? » jaune)

LE JOURNAL DE QUETES EST DANS LES CHAMPS DU JOUEUR
  20 emplacements de 3 champs a partir de PLAYER_QUEST_LOG_1_1 :
      champ 0 : numero de la quete
      champ 1 : 4 compteurs de 6 bits (monstres tues) + 1 octet d'etat (bit 0 = terminee)
      champ 2 : minuteur
  Le client lit tout le reste (titre, objectifs, textes) avec CMSG_QUEST_QUERY -> SMSG_QUEST_QUERY_RESPONSE.
  Les objets demandes, il les compte lui-meme dans les sacs.

LE PARCOURS D'UNE QUETE
  CMSG_QUESTGIVER_STATUS_QUERY  -> SMSG_QUESTGIVER_STATUS       le « ! » ou le « ? » au-dessus de la tete
  CMSG_QUESTGIVER_HELLO / GOSSIP_HELLO -> liste des quetes (ou directement le detail s'il n'y en a qu'une)
  CMSG_QUESTGIVER_QUERY_QUEST   -> SMSG_QUESTGIVER_QUEST_DETAILS  le texte et le bouton « Accepter »
  CMSG_QUESTGIVER_ACCEPT_QUEST  -> la quete entre dans le journal
  (on tue)                      -> SMSG_QUESTUPDATE_ADD_KILL      « Kobold vermine tue : 3/10 »
  (objectifs remplis)           -> SMSG_QUESTUPDATE_COMPLETE      « Nettoyage du camp kobold (Terminee) »
  CMSG_QUESTGIVER_COMPLETE_QUEST -> SMSG_QUESTGIVER_REQUEST_ITEMS  « Avez-vous les 8 viandes ? »
  CMSG_QUESTGIVER_REQUEST_REWARD -> SMSG_QUESTGIVER_OFFER_REWARD  le texte de fin et les recompenses a choisir
  CMSG_QUESTGIVER_CHOOSE_REWARD -> SMSG_QUESTGIVER_QUEST_COMPLETE  experience, argent, objets
  CMSG_QUESTLOG_REMOVE_QUEST    -> abandonner

Simplifications : (depuis l'etape 20, les gameobjects donnent et terminent des quetes) pas d'exploration,
pas de reputation, pas de quetes a duree limitee ni de partage en groupe, pas de sorts en recompense.
"""
from __future__ import annotations

import logging
import math
import struct
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..shared.bytebuf import PacketReader, PacketWriter
from . import update_fields as F
from .creatures import LOCALE_INDEX
from .opcodes import Opcode
from .update import values_update_packet

if TYPE_CHECKING:
    from .session import WorldSession

log = logging.getLogger("world")

MAX_QUEST_LOG_SIZE = 20
QUEST_OBJECTIVES = 4
QUEST_REWARD_CHOICES = 6
QUEST_REWARDS = 4

# Etat d'une quete pour un joueur (QuestStatus)
QUEST_STATUS_NONE, QUEST_STATUS_COMPLETE, QUEST_STATUS_INCOMPLETE = 0, 1, 3
QUEST_FLAGS_RAID = 0x40                     # quete faisable en raid
# Ce qu'on affiche au-dessus du PNJ (DialogStatus)
DIALOG_STATUS_NONE, DIALOG_STATUS_UNAVAILABLE, DIALOG_STATUS_CHAT, DIALOG_STATUS_INCOMPLETE = 0, 1, 2, 3
DIALOG_STATUS_REWARD_REP, DIALOG_STATUS_AVAILABLE, DIALOG_STATUS_REWARD2 = 4, 5, 7
QUEST_STATE_COMPLETE = 0x01
QUEST_SPECIAL_FLAG_REPEATABLE = 0x01
QUEST_FLAGS_HIDDEN_REWARDS = 0x200
QUEST_LOW_LEVEL_HIDE_DIFF = 4      # au-dela de 4 niveaux d'ecart, la quete est « grise » (pas de « ! »)
QUEST_HIGH_LEVEL_HIDE_DIFF = 7     # un « ! » gris pour une quete jusqu'a 7 niveaux trop haute
UNIT_NPC_FLAG_GOSSIP, UNIT_NPC_FLAG_QUESTGIVER = 0x01, 0x02
INTERACT_DISTANCE = 10.0

LOCALIZED = ("Title", "Details", "Objectives", "OfferRewardText", "RequestItemsText", "EndText",
             "ObjectiveText1", "ObjectiveText2", "ObjectiveText3", "ObjectiveText4")


@dataclass
class QuestState:
    quest: int
    status: int = QUEST_STATUS_NONE
    rewarded: bool = False
    slot: int = -1                                   # emplacement dans le journal (-1 = pas dans le journal)
    counts: list[int] = field(default_factory=lambda: [0] * QUEST_OBJECTIVES)


# ---------------------------------------------------------------------- donnees du serveur
class QuestManager:
    def __init__(self, world_db):
        self.db = world_db
        self.templates: dict[int, dict] = {}
        self.starters: dict[int, list[int]] = {}     # PNJ -> quetes qu'il donne
        self.enders: dict[int, list[int]] = {}       # PNJ -> quetes qu'il termine
        self.prev_quests: dict[int, list[int]] = {}  # quete -> quetes prealables (signe = rendue / en cours)
        self.locales: dict[tuple[int, int], dict] = {}

    async def load(self):
        for r in await self.db.query("SELECT * FROM quest_template"):
            self.templates[r["entry"]] = r
        for table, target in (("creature_questrelation", self.starters), ("creature_involvedrelation", self.enders)):
            for r in await self.db.query("SELECT id, quest FROM %s" % table):
                if r["quest"] in self.templates:
                    target.setdefault(r["id"], []).append(r["quest"])
        # Les gameobjects (avis de recherche, livres...) : cle NEGATIVE, comme ReqCreatureOrGOId
        for table, target in (("gameobject_questrelation", self.starters), ("gameobject_involvedrelation", self.enders)):
            for r in await self.db.query("SELECT id, quest FROM %s" % table):
                if r["quest"] in self.templates:
                    target.setdefault(-r["id"], []).append(r["quest"])
        # Prerequis, comme ObjectMgr::LoadQuests : PrevQuestId, et les quetes qui nous designent comme NextQuestId
        for q in self.templates.values():
            if q["PrevQuestId"] and abs(q["PrevQuestId"]) in self.templates:
                self.prev_quests.setdefault(q["entry"], []).append(q["PrevQuestId"])
            if q["NextQuestId"] and abs(q["NextQuestId"]) in self.templates:
                sign = 1 if q["NextQuestId"] > 0 else -1
                self.prev_quests.setdefault(abs(q["NextQuestId"]), []).append(sign * q["entry"])
        log.info("%d quetes, %d donneurs, %d receveurs", len(self.templates), len(self.starters), len(self.enders))

    async def text(self, quest: int, locale: str, name: str) -> str:
        """Texte traduit si on l'a (locales_quest), sinon l'anglais."""
        base = self.templates[quest][name] or ""
        loc = LOCALE_INDEX.get(locale)
        if not loc:
            return base
        key = (quest, loc)
        if key not in self.locales:
            cols = ", ".join("%s_loc%d AS %s" % (n, loc, n) for n in LOCALIZED)
            try:
                self.locales[key] = await self.db.query_one(
                    "SELECT %s FROM locales_quest WHERE entry = %%s" % cols, (quest,)) or {}
            except Exception:
                self.locales[key] = {}
        return self.locales[key].get(name) or base


def objectives(q: dict):
    kills = [(i, q["ReqCreatureOrGOId%d" % (i + 1)], q["ReqCreatureOrGOCount%d" % (i + 1)])
             for i in range(QUEST_OBJECTIVES) if q["ReqCreatureOrGOId%d" % (i + 1)] != 0]     # < 0 : un gameobject
    items = [(i, q["ReqItemId%d" % (i + 1)], q["ReqItemCount%d" % (i + 1)])
             for i in range(QUEST_OBJECTIVES) if q["ReqItemId%d" % (i + 1)]]
    return kills, items


def reward_items(q: dict) -> list[tuple[int, int]]:
    return [(q["RewItemId%d" % i], q["RewItemCount%d" % i]) for i in range(1, QUEST_REWARDS + 1) if q["RewItemId%d" % i]]


def reward_choices(q: dict) -> list[tuple[int, int]]:
    return [(q["RewChoiceItemId%d" % i], q["RewChoiceItemCount%d" % i])
            for i in range(1, QUEST_REWARD_CHOICES + 1) if q["RewChoiceItemId%d" % i]]


def xp_value(q: dict, player_level: int) -> int:
    """Quest::XPValue : l'experience vient de RewMoneyMaxLevel, reduite si le joueur a trop d'avance."""
    money_max = q["RewMoneyMaxLevel"]
    level = q["QuestLevel"]
    if money_max <= 0 or level <= 0:
        return 0
    full = money_max / 0.6
    diff = player_level - level
    factor = 1.0 if diff <= 5 else {6: 0.8, 7: 0.6, 8: 0.4, 9: 0.2}.get(diff, 0.1)
    return int(math.ceil(full * factor))


# ---------------------------------------------------------------------- le journal d'un joueur
class QuestLog:
    def __init__(self, session: "WorldSession"):
        self.s = session
        self.states: dict[int, QuestState] = {}

    @property
    def mgr(self) -> QuestManager:
        return self.s.server.quests

    @property
    def player(self):
        return self.s.player

    def state(self, quest: int) -> QuestState:
        return self.states.get(quest) or QuestState(quest)

    def status(self, quest: int) -> int:
        return self.state(quest).status

    def rewarded(self, quest: int) -> bool:
        return self.state(quest).rewarded

    def item_count(self, entry: int) -> int:
        inv = self.s.inventory                         # comme CMaNGOS : ce qui est a la banque ne compte pas
        return sum(it.count for it in inv.items.values() if it.entry == entry and not inv.is_bank_any(it.slot))

    # --------------------------------------------------------------- chargement / sauvegarde
    async def load(self, values):
        self.states.clear()
        for r in await self.s.server.chars.quest_states(self.player.guid):
            if r["quest"] not in self.mgr.templates:
                continue
            st = QuestState(r["quest"], r["status"], bool(r["rewarded"]), r["slot"],
                            [r["c0"], r["c1"], r["c2"], r["c3"]])
            self.states[st.quest] = st
            if 0 <= st.slot < MAX_QUEST_LOG_SIZE:
                self.write_slot(values, st)

    async def save(self, st: QuestState):
        await self.s.server.chars.save_quest_state(self.player.guid, st.quest, st.status, int(st.rewarded),
                                                   st.slot, st.counts)

    def write_slot(self, values, st: QuestState) -> list[int]:
        base = F.PLAYER_QUEST_LOG_1_1 + 3 * st.slot
        packed = 0
        for i, n in enumerate(st.counts):
            packed |= (min(n, 63) & 0x3F) << (i * 6)
        if st.status == QUEST_STATUS_COMPLETE:
            packed |= QUEST_STATE_COMPLETE << 24
        values.set_uint32(base, st.quest)
        values.set_uint32(base + 1, packed)
        values.set_uint32(base + 2, 0)
        return [base, base + 1, base + 2]

    async def send_slot(self, st: QuestState):
        pl = self.player
        fields = self.write_slot(pl.values, st)
        await self.s.send(Opcode.SMSG_UPDATE_OBJECT, values_update_packet(pl.guid, pl.values, fields))

    async def clear_slot(self, slot: int):
        pl = self.player
        base = F.PLAYER_QUEST_LOG_1_1 + 3 * slot
        for i in range(3):
            pl.values.set_uint32(base + i, 0)
        await self.s.send(Opcode.SMSG_UPDATE_OBJECT, values_update_packet(pl.guid, pl.values, [base, base + 1, base + 2]))

    # --------------------------------------------------------------- peut-on la prendre ?
    def satisfy_previous(self, quest: int) -> bool:
        prev = self.mgr.prev_quests.get(quest)
        if not prev:
            return True
        for p in prev:                                  # CMaNGOS : UN prerequis rempli suffit
            st = self.state(abs(p))
            if p > 0 and st.rewarded:
                return True
            if p < 0 and st.status in (QUEST_STATUS_INCOMPLETE, QUEST_STATUS_COMPLETE) and not st.rewarded:
                return True
        return False

    def satisfy_exclusive(self, q: dict) -> bool:
        group = q["ExclusiveGroup"]
        if group <= 0:
            return True
        for other in self.mgr.templates.values():       # une seule quete du groupe
            if other["ExclusiveGroup"] == group and other["entry"] != q["entry"]:
                st = self.state(other["entry"])
                if st.rewarded or st.status != QUEST_STATUS_NONE:
                    return False
        return True

    def can_see_start(self, q: dict) -> bool:
        pl = self.player
        if q["RequiredRaces"] and not q["RequiredRaces"] & (1 << (pl.race - 1)):
            return False
        if q["RequiredClasses"] and not q["RequiredClasses"] & (1 << (pl.cls - 1)):
            return False
        if q["MaxLevel"] and pl.level > q["MaxLevel"]:
            return False
        if q["NextQuestInChain"] and self.state(q["NextQuestInChain"]).status != QUEST_STATUS_NONE:
            return False
        if q["NextQuestInChain"] and self.state(q["NextQuestInChain"]).rewarded:
            return False
        return self.satisfy_previous(q["entry"]) and self.satisfy_exclusive(q) \
            and pl.level + QUEST_HIGH_LEVEL_HIDE_DIFF >= q["MinLevel"]

    def can_take(self, q: dict) -> bool:
        st = self.state(q["entry"])
        if st.status != QUEST_STATUS_NONE:
            return False
        if st.rewarded and not q["SpecialFlags"] & QUEST_SPECIAL_FLAG_REPEATABLE:
            return False
        return self.can_see_start(q) and self.player.level >= q["MinLevel"]

    def can_complete(self, q: dict) -> bool:
        st = self.state(q["entry"])
        kills, items = objectives(q)
        if any(st.counts[i] < need for i, _e, need in kills):
            return False
        return all(self.item_count(e) >= need for _i, e, need in items)

    # --------------------------------------------------------------- PNJ
    def dialog_status(self, entry: int) -> int:
        """getDialogStatus : le meilleur symbole parmi les quetes que le PNJ termine et celles qu'il donne."""
        best = DIALOG_STATUS_NONE
        for quest in self.mgr.enders.get(entry, ()):
            q, st = self.mgr.templates[quest], self.state(quest)
            new = DIALOG_STATUS_NONE
            if st.status == QUEST_STATUS_COMPLETE and not st.rewarded:
                new = DIALOG_STATUS_REWARD2                                  # « ? » jaune
            elif q["Method"] == 0 and self.can_take(q):
                new = DIALOG_STATUS_AVAILABLE
            elif st.status == QUEST_STATUS_INCOMPLETE:
                new = DIALOG_STATUS_INCOMPLETE                               # « ? » gris
            best = max(best, new)
        for quest in self.mgr.starters.get(entry, ()):
            q, st = self.mgr.templates[quest], self.state(quest)
            new = DIALOG_STATUS_NONE
            if st.status == QUEST_STATUS_NONE and not (st.rewarded and not q["SpecialFlags"] & 1) \
                    and self.can_see_start(q):
                if self.player.level >= q["MinLevel"]:
                    if q["Method"] == 0:
                        new = DIALOG_STATUS_REWARD_REP
                    elif self.player.level <= (q["QuestLevel"] or self.player.level) + QUEST_LOW_LEVEL_HIDE_DIFF:
                        new = DIALOG_STATUS_AVAILABLE                        # « ! » jaune
                    else:
                        new = DIALOG_STATUS_CHAT                             # quete grise : pas de symbole
                else:
                    new = DIALOG_STATUS_UNAVAILABLE                          # « ! » gris : bientot
            best = max(best, new)
        return best

    def menu(self, entry: int) -> list[tuple[int, int]]:
        """PrepareQuestMenu : [(quete, icone)] proposees par ce PNJ."""
        out = []
        for quest in self.mgr.enders.get(entry, ()):
            st = self.state(quest)
            if st.status == QUEST_STATUS_COMPLETE and not st.rewarded:
                out.append((quest, DIALOG_STATUS_REWARD_REP))
            elif st.status == QUEST_STATUS_INCOMPLETE:
                out.append((quest, DIALOG_STATUS_INCOMPLETE))
        for quest in self.mgr.starters.get(entry, ()):
            q = self.mgr.templates[quest]
            if q["Method"] == 0 and self.can_take(q):
                out.append((quest, DIALOG_STATUS_REWARD_REP))
            elif self.can_take(q):
                out.append((quest, DIALOG_STATUS_AVAILABLE))
        return out

    async def refresh_givers(self):
        """Apres un changement, on renvoie les symboles de tous les donneurs de quetes visibles."""
        creatures = self.s.server.world.creatures
        for guid in list(self.s.visible_creatures):
            c = creatures.by_guid.get(guid)
            if c and c.values and c.values.get(F.UNIT_NPC_FLAGS) & UNIT_NPC_FLAG_QUESTGIVER:
                await self.s.send(Opcode.SMSG_QUESTGIVER_STATUS, struct.pack("<QI", guid, self.dialog_status(c.entry)))
        await self.s.server.gameobjects.refresh_quest_flags(self.s)      # coffres et objets de quete

    # --------------------------------------------------------------- accepter / progresser / rendre
    async def accept(self, q: dict) -> bool:
        used = {st.slot for st in self.states.values() if st.slot >= 0}
        free = [i for i in range(MAX_QUEST_LOG_SIZE) if i not in used]
        if not free:
            await self.s.send(Opcode.SMSG_QUESTLOG_FULL)
            return False
        quest = q["entry"]
        st = self.states.get(quest) or QuestState(quest)
        st.status, st.slot, st.counts = QUEST_STATUS_INCOMPLETE, free[0], [0] * QUEST_OBJECTIVES
        self.states[quest] = st
        if q["SrcItemId"] and self.item_count(q["SrcItemId"]) < max(1, q["SrcItemCount"]):
            # La lettre, le colis... qu'on nous confie a l'acceptation
            it = await self.s.inventory.add(q["SrcItemId"], max(1, q["SrcItemCount"]))
            if it:
                await self.s.inventory.push_result(it, max(1, q["SrcItemCount"]), from_npc=True)
        await self.send_slot(st)
        await self.save(st)
        log.info("%s accepte la quete %d « %s »", self.player.name, quest, q["Title"])
        await self.check_complete(q)
        await self.refresh_givers()
        return True

    async def check_complete(self, q: dict):
        """Passe la quete a « terminee » (ou la remet « en cours » si on a perdu un objet)."""
        st = self.state(q["entry"])
        if st.status not in (QUEST_STATUS_INCOMPLETE, QUEST_STATUS_COMPLETE) or st.slot < 0:
            return
        done = self.can_complete(q)
        if done and st.status == QUEST_STATUS_INCOMPLETE:
            st.status = QUEST_STATUS_COMPLETE
            await self.s.send(Opcode.SMSG_QUESTUPDATE_COMPLETE, struct.pack("<I", q["entry"]))
        elif not done and st.status == QUEST_STATUS_COMPLETE:
            st.status = QUEST_STATUS_INCOMPLETE
        else:
            return
        await self.send_slot(st)
        await self.save(st)
        await self.refresh_givers()

    async def on_kill(self, entry: int, guid: int):
        in_raid = self.s.server.groups.in_raid(self.s)
        for st in list(self.states.values()):
            if st.status != QUEST_STATUS_INCOMPLETE:
                continue
            q = self.mgr.templates[st.quest]
            if in_raid and not q["QuestFlags"] & QUEST_FLAGS_RAID:
                continue                                   # en raid, seules les quetes « de raid » avancent
            for i, need_entry, need in objectives(q)[0]:
                if need_entry == entry and st.counts[i] < need:
                    st.counts[i] += 1
                    wire = entry if entry > 0 else (-entry) | 0x80000000      # gameobject : bit de poids fort
                    await self.s.send(Opcode.SMSG_QUESTUPDATE_ADD_KILL,
                                      struct.pack("<IIIIQ", st.quest, wire, st.counts[i], need, guid))
                    await self.send_slot(st)
                    await self.save(st)
                    await self.check_complete(q)

    def needs_item(self, entry: int) -> bool:
        """Pour le butin : un objet de quete ne tombe que si on en a encore besoin."""
        in_raid = self.s.server.groups.in_raid(self.s)
        for st in self.states.values():
            if st.status == QUEST_STATUS_INCOMPLETE:
                if in_raid and not self.mgr.templates[st.quest]["QuestFlags"] & QUEST_FLAGS_RAID:
                    continue                               # en raid : pas d'objet de quete (sauf quete de raid)
                for _i, e, need in objectives(self.mgr.templates[st.quest])[1]:
                    if e == entry and self.item_count(entry) < need:
                        return True
        return False

    async def on_items_changed(self, entry: int = 0, added: int = 0):
        for st in list(self.states.values()):
            if st.status not in (QUEST_STATUS_INCOMPLETE, QUEST_STATUS_COMPLETE):
                continue
            q = self.mgr.templates[st.quest]
            if entry and added and any(e == entry for _i, e, _n in objectives(q)[1]):
                await self.s.send(Opcode.SMSG_QUESTUPDATE_ADD_ITEM, struct.pack("<II", entry, added))
            await self.check_complete(q)

    async def take_items(self, entry: int, count: int):
        inv = self.s.inventory
        for it in sorted([it for it in inv.items.values() if it.entry == entry], key=lambda i: i.slot):
            if count <= 0:
                break
            n = min(count, it.count)
            await inv.remove(it, n if n < it.count else None)
            count -= n

    async def reward(self, q: dict, choice: int, giver: int) -> bool:
        quest, st = q["entry"], self.state(q["entry"])
        auto = q["Method"] == 0 and self.can_take(q)
        if not auto and (st.status != QUEST_STATUS_COMPLETE or st.rewarded):
            return False
        choices, items = reward_choices(q), reward_items(q)
        to_give = items + ([choices[choice]] if choices and choice < len(choices) else [])
        inv = self.s.inventory
        if len(to_give) > len(inv.free_slots()) or not all(inv.can_store(e, n) for e, n in to_give):
            from .equipment import EQUIP_ERR_INVENTORY_FULL, send_error
            await send_error(self.s, EQUIP_ERR_INVENTORY_FULL)
            return False
        money = q["RewOrReqMoney"]
        if money < 0 and inv.money < -money:
            return False
        # Les objets demandes (et l'objet de depart) sont repris
        for _i, e, need in objectives(q)[1]:
            await self.take_items(e, need)
        if q["SrcItemId"] and self.item_count(q["SrcItemId"]):
            await self.take_items(q["SrcItemId"], self.item_count(q["SrcItemId"]))
        for e, n in to_give:
            it = await inv.add(e, n)
            if it:
                await inv.push_result(it, n, from_npc=True)
        if money:
            await inv.modify_money(money)
        xp = xp_value(q, self.player.level)
        if st.slot >= 0:
            await self.clear_slot(st.slot)
        st.status, st.rewarded, st.slot = QUEST_STATUS_NONE, True, -1
        self.states[quest] = st
        await self.save(st)
        data = struct.pack("<IIIII", quest, 3, xp, max(0, money), len(items))
        for e, n in items:
            data += struct.pack("<II", e, n)
        await self.s.send(Opcode.SMSG_QUESTGIVER_QUEST_COMPLETE, data)
        await self.s.server.combat.give_xp(self.s, xp)
        log.info("%s termine la quete %d « %s » (+%d XP, %d pc)", self.player.name, quest, q["Title"], xp, money)
        await self.refresh_givers()
        return True

    async def abandon(self, slot: int):
        st = next((x for x in self.states.values() if x.slot == slot), None)
        if st is None:
            return
        q = self.mgr.templates[st.quest]
        if q["SrcItemId"] and self.item_count(q["SrcItemId"]):
            await self.take_items(q["SrcItemId"], self.item_count(q["SrcItemId"]))
        await self.clear_slot(slot)
        st.status, st.slot, st.counts = QUEST_STATUS_NONE, -1, [0] * QUEST_OBJECTIVES
        await self.save(st)
        log.info("%s abandonne la quete %d", self.player.name, st.quest)
        await self.refresh_givers()


# ---------------------------------------------------------------------- paquets
def qkey(c) -> int:
    """La cle des tables de donneurs : l'entree d'une creature, ou MOINS l'entree d'un gameobject."""
    from .gameobjects import GameObject
    return -c.entry if isinstance(c, GameObject) else c.entry


def giver(s: "WorldSession", guid: int):
    """Le PNJ (ou l'objet) doit etre visible, vivant et a portee."""
    from .gameobjects import is_go_guid
    if is_go_guid(guid):
        return s.server.gameobjects.usable(s, guid)
    c = s.server.world.creatures.by_guid.get(guid)
    if c is None or c.dead or guid not in s.visible_creatures:
        return None
    pl = s.player
    if (c.x - pl.x) ** 2 + (c.y - pl.y) ** 2 + (c.z - pl.z) ** 2 > INTERACT_DISTANCE ** 2:
        return None
    return c


def display_id(s: "WorldSession", entry: int) -> int:
    t = s.server.items.templates.get(entry)
    return t["displayid"] if t else 0


async def load_reward_templates(s: "WorldSession", q: dict):
    _k, items = objectives(q)
    await s.server.items.load_templates([e for e, _n in reward_items(q) + reward_choices(q)] + [e for _i, e, _n in items])


async def quest_menu_entries(s: "WorldSession", entry: int) -> list[tuple[int, int, int, str]]:
    """[(quete, icone, niveau, titre traduit)] pour les menus."""
    out = []
    for quest, icon in s.quests.menu(entry):
        q = s.server.quests.templates[quest]
        out.append((quest, icon, q["QuestLevel"], await s.server.quests.text(quest, s.locale, "Title")))
    return out


async def handle_status_query(s: "WorldSession", p: PacketReader):
    guid = p.uint64()
    c = s.server.world.creatures.by_guid.get(guid)
    if c is None or guid not in s.visible_creatures:
        return
    status = DIALOG_STATUS_NONE if c.dead else s.quests.dialog_status(c.entry)
    await s.send(Opcode.SMSG_QUESTGIVER_STATUS, struct.pack("<QI", guid, status))


async def send_details(s: "WorldSession", q: dict, guid: int):
    mgr, loc = s.server.quests, s.locale
    await load_reward_templates(s, q)
    w = PacketWriter().uint64(guid).uint32(q["entry"])
    for name in ("Title", "Details", "Objectives"):
        w.cstring(await mgr.text(q["entry"], loc, name))
    w.uint32(1)
    if q["QuestFlags"] & QUEST_FLAGS_HIDDEN_REWARDS:
        w.uint32(0).uint32(0).uint32(0)
    else:
        for lst in (reward_choices(q), reward_items(q)):
            w.uint32(len(lst))
            for e, n in lst:
                w.uint32(e).uint32(n).uint32(display_id(s, e))
        w.uint32(max(0, q["RewOrReqMoney"]))
    w.uint32(q["RewSpell"])
    emotes = [(q["DetailsEmote%d" % i], q["DetailsEmoteDelay%d" % i]) for i in range(1, 5) if q["DetailsEmote%d" % i]]
    w.uint32(len(emotes))
    for e, d in emotes:
        w.uint32(e).uint32(d)
    await s.send(Opcode.SMSG_QUESTGIVER_QUEST_DETAILS, w.data())


async def send_offer_reward(s: "WorldSession", q: dict, guid: int):
    mgr, loc = s.server.quests, s.locale
    await load_reward_templates(s, q)
    w = PacketWriter().uint64(guid).uint32(q["entry"])
    w.cstring(await mgr.text(q["entry"], loc, "Title")).cstring(await mgr.text(q["entry"], loc, "OfferRewardText"))
    w.uint32(1)
    emotes = [(q["OfferRewardEmoteDelay%d" % i], q["OfferRewardEmote%d" % i]) for i in range(1, 5)
              if q["OfferRewardEmote%d" % i]]
    w.uint32(len(emotes))
    for d, e in emotes:
        w.uint32(d).uint32(e)
    for lst in (reward_choices(q), reward_items(q)):
        w.uint32(len(lst))
        for e, n in lst:
            w.uint32(e).uint32(n).uint32(display_id(s, e))
    w.uint32(max(0, q["RewOrReqMoney"])).uint32(q["RewSpell"]).uint32(q["RewSpellCast"])
    await s.send(Opcode.SMSG_QUESTGIVER_OFFER_REWARD, w.data())


async def send_request_items(s: "WorldSession", q: dict, guid: int, completable: bool, close_on_cancel: bool):
    mgr, loc = s.server.quests, s.locale
    text = await mgr.text(q["entry"], loc, "RequestItemsText")
    _k, items = objectives(q)
    if not text or (not items and completable):
        await send_offer_reward(s, q, guid)              # rien a demander : on passe a la recompense
        return
    await load_reward_templates(s, q)
    w = PacketWriter().uint64(guid).uint32(q["entry"])
    w.cstring(await mgr.text(q["entry"], loc, "Title")).cstring(text)
    if completable:
        w.uint32(q["CompleteEmoteDelay"] & 0xFFFFFFFF).uint32(q["CompleteEmote"])
    else:
        w.uint32(q["IncompleteEmoteDelay"] & 0xFFFFFFFF).uint32(q["IncompleteEmote"])
    w.uint32(1 if close_on_cancel else 0)
    w.uint32(-q["RewOrReqMoney"] if q["RewOrReqMoney"] < 0 else 0)
    w.uint32(len(items))
    for _i, e, n in items:
        w.uint32(e).uint32(n).uint32(display_id(s, e))
    w.uint32(0x02).uint32(0x03 if completable else 0).uint32(0x04).uint32(0x08)
    await s.send(Opcode.SMSG_QUESTGIVER_REQUEST_ITEMS, w.data())


async def send_prepared_quest(s: "WorldSession", guid: int, entry: int):
    """SendPreparedQuest : une seule quete -> directement son detail ; plusieurs -> la liste."""
    entries = await quest_menu_entries(s, entry)
    if not entries:
        return False
    if len(entries) == 1:
        quest, icon, _lvl, _t = entries[0]
        q = s.server.quests.templates[quest]
        if icon == DIALOG_STATUS_REWARD_REP:
            await send_request_items(s, q, guid, s.quests.can_complete(q) or q["Method"] == 0, True)
        elif icon == DIALOG_STATUS_INCOMPLETE:
            await send_request_items(s, q, guid, False, True)
        else:
            await send_details(s, q, guid)
        return True
    w = PacketWriter().uint64(guid).cstring("").uint32(0).uint32(0).uint8(len(entries))
    for quest, icon, level, title in entries:
        w.uint32(quest).uint32(icon).uint32(level & 0xFFFFFFFF).cstring(title)
    await s.send(Opcode.SMSG_QUESTGIVER_QUEST_LIST, w.data())
    return True


async def handle_questgiver_hello(s: "WorldSession", p: PacketReader):
    guid = p.uint64()
    c = giver(s, guid)
    if c is None:
        return
    t = s.server.world.creatures.templates.get(c.entry) if qkey(c) > 0 else None
    if t is not None and t["NpcFlags"] & UNIT_NPC_FLAG_GOSSIP:
        from .gossip import send_menu
        await send_menu(s, guid, t["GossipMenuId"], top_level=True)
    elif not await send_prepared_quest(s, guid, qkey(c)):
        await s.send(Opcode.SMSG_GOSSIP_COMPLETE)


async def handle_query_quest(s: "WorldSession", p: PacketReader):
    guid, quest = p.uint64(), p.uint32()
    c = giver(s, guid)
    q = s.server.quests.templates.get(quest)
    if c is None or q is None or (quest not in s.server.quests.starters.get(qkey(c), ())
                                  and quest not in s.server.quests.enders.get(qkey(c), ())):
        await s.send(Opcode.SMSG_GOSSIP_COMPLETE)
        return
    await send_details(s, q, guid)


async def handle_accept_quest(s: "WorldSession", p: PacketReader):
    guid, quest = p.uint64(), p.uint32()
    c = giver(s, guid)
    q = s.server.quests.templates.get(quest)
    if c and q and quest in s.server.quests.starters.get(qkey(c), ()) and s.quests.can_take(q):
        await s.quests.accept(q)
    await s.send(Opcode.SMSG_GOSSIP_COMPLETE)


async def handle_complete_quest(s: "WorldSession", p: PacketReader):
    guid, quest = p.uint64(), p.uint32()
    c = giver(s, guid)
    q = s.server.quests.templates.get(quest)
    if c is None or q is None:
        return
    completable = s.quests.status(quest) == QUEST_STATUS_COMPLETE or (q["Method"] == 0 and s.quests.can_take(q))
    await send_request_items(s, q, guid, completable, False)


async def handle_request_reward(s: "WorldSession", p: PacketReader):
    guid, quest = p.uint64(), p.uint32()
    c = giver(s, guid)
    q = s.server.quests.templates.get(quest)
    if c is None or q is None or quest not in s.server.quests.enders.get(qkey(c), ()):
        return
    if s.quests.status(quest) == QUEST_STATUS_COMPLETE or (q["Method"] == 0 and s.quests.can_take(q)):
        await send_offer_reward(s, q, guid)


async def handle_choose_reward(s: "WorldSession", p: PacketReader):
    guid, quest, choice = p.uint64(), p.uint32(), p.uint32()
    c = giver(s, guid)
    q = s.server.quests.templates.get(quest)
    if c is None or q is None or choice >= QUEST_REWARD_CHOICES or quest not in s.server.quests.enders.get(qkey(c), ()):
        return
    if not await s.quests.reward(q, choice, guid):
        await send_offer_reward(s, q, guid)
        return
    # La suite de la chaine, si ce PNJ la donne et qu'on peut la prendre
    nxt = s.server.quests.templates.get(q["NextQuestInChain"])
    if nxt and nxt["entry"] in s.server.quests.starters.get(qkey(c), ()) and s.quests.can_take(nxt):
        await send_details(s, nxt, guid)
    else:
        await s.send(Opcode.SMSG_GOSSIP_COMPLETE)


async def handle_cancel(s: "WorldSession", p: PacketReader):
    await s.send(Opcode.SMSG_GOSSIP_COMPLETE)


async def handle_remove_quest(s: "WorldSession", p: PacketReader):
    slot = p.uint8()
    if slot < MAX_QUEST_LOG_SIZE:
        await s.quests.abandon(slot)


async def handle_quest_query(s: "WorldSession", p: PacketReader):
    quest = p.uint32()
    mgr = s.server.quests
    q = mgr.templates.get(quest)
    if q is None:
        return
    loc = s.locale
    hidden = q["QuestFlags"] & QUEST_FLAGS_HIDDEN_REWARDS
    w = PacketWriter().uint32(quest).uint32(q["Method"]).uint32(q["QuestLevel"] & 0xFFFFFFFF)
    w.uint32(q["ZoneOrSort"] & 0xFFFFFFFF)
    w.uint32(q["Type"]).uint32(q["RepObjectiveFaction"]).uint32(q["RepObjectiveValue"]).uint32(0).uint32(0)
    w.uint32(q["NextQuestInChain"]).uint32(0 if hidden else max(0, q["RewOrReqMoney"])).uint32(q["RewMoneyMaxLevel"])
    w.uint32(q["RewSpell"]).uint32(q["SrcItemId"]).uint32(q["QuestFlags"])
    for i in range(1, QUEST_REWARDS + 1):
        w.uint32(0 if hidden else q["RewItemId%d" % i]).uint32(0 if hidden else q["RewItemCount%d" % i])
    for i in range(1, QUEST_REWARD_CHOICES + 1):
        w.uint32(0 if hidden else q["RewChoiceItemId%d" % i]).uint32(0 if hidden else q["RewChoiceItemCount%d" % i])
    w.uint32(q["PointMapId"]).float(q["PointX"]).float(q["PointY"]).uint32(q["PointOpt"])
    for name in ("Title", "Objectives", "Details", "EndText"):
        w.cstring(await mgr.text(quest, loc, name))
    for i in range(1, QUEST_OBJECTIVES + 1):
        target = q["ReqCreatureOrGOId%d" % i]
        w.uint32(((-target) | 0x80000000) if target < 0 else target).uint32(q["ReqCreatureOrGOCount%d" % i])
        w.uint32(q["ReqItemId%d" % i]).uint32(q["ReqItemCount%d" % i])
    for i in range(1, QUEST_OBJECTIVES + 1):
        w.cstring(await mgr.text(quest, loc, "ObjectiveText%d" % i))
    await s.send(Opcode.SMSG_QUEST_QUERY_RESPONSE, w.data())
